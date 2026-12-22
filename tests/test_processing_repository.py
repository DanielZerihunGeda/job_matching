"""Processing-repository regressions found through deployed API testing."""

import inspect
from uuid import uuid4

from job_matching.repositories.processing import PostgresProcessingRepository
from job_matching.schemas import ParsedProfile, ProfileFacts
from tests.test_profile_schema import minimal_payload


class JsonStringPool:
    def __init__(self, envelope: str) -> None:
        self.envelope = envelope

    async def fetchval(self, query: str, snapshot_id: object) -> str:
        del query, snapshot_id
        return self.envelope


async def test_load_snapshot_decodes_asyncpg_jsonb_string() -> None:
    expected = ParsedProfile.from_facts(
        ProfileFacts.model_validate(minimal_payload()),
        candidate_id=uuid4(),
        telegram_id=42,
        document_id=uuid4(),
    )
    repository = PostgresProcessingRepository(  # type: ignore[arg-type]
        JsonStringPool(expected.model_dump_json())
    )

    loaded = await repository.load_snapshot(uuid4())

    assert loaded == expected


def test_terminal_failed_outbox_rows_are_not_claimable() -> None:
    source = inspect.getsource(PostgresProcessingRepository.claim_outbox)
    assert "state='FAILED' AND retryable=true" in source
