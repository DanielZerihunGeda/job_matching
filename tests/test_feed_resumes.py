"""Drive the feeder against the real upload route with storage and scanning faked."""

from collections import defaultdict
from datetime import UTC, datetime

import httpx

from job_matching.core.config import Settings, UploadSettings
from job_matching.main import create_app
from job_matching.schemas import IngestionStatus
from scripts.feed_resumes import feed, telegram_id
from scripts.ingestion_eval.__main__ import write_documents
from scripts.ingestion_eval.resumes import RESUMES
from tests.test_upload_api import FakeRepository, FakeScanner


class Progressing(FakeRepository):
    """Each job is seen once while parsing, then ends."""

    def __init__(self):
        super().__init__()
        self.reads = defaultdict(int)

    async def status(self, caller_id, job_id):
        self.reads[job_id] += 1
        done = self.reads[job_id] > 1
        now = datetime.now(UTC)
        return IngestionStatus(
            jobId=job_id,
            state="SUCCEEDED" if done else "PARSING",
            stage="COMPLETE" if done else "PARSING",
            acceptedAt=now,
            updatedAt=now,
            attemptCount=1,
            retryable=False,
        )


async def test_every_cv_is_accepted_once_in_batches(tmp_path):
    repository = Progressing()
    settings = Settings(
        environment="testing",
        service_credential="test-secret",
        upload=UploadSettings(temp_directory=tmp_path / "uploads"),
    )
    app = create_app(
        settings, ingestion_repository=repository, clamav_client=FakeScanner()
    )
    paths = write_documents(tmp_path / "cvs")
    accepted = []

    async def after_batch(more):
        accepted.append((len(repository.commands), more))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": "Bearer test-secret"},
    ) as client:
        for _ in range(2):
            outcome = await feed(client, paths, "1", 10, 5, 0, after_batch)
            assert outcome == {"SUCCEEDED": len(RESUMES)}
    # The second pass replays accepted uploads and creates no new job.
    assert accepted == [(10, True), (20, True), (26, False)] + [
        (26, True),
        (26, True),
        (26, False),
    ]
    assert [c.telegram_id for c in repository.commands] == [
        telegram_id(resume) for resume in RESUMES
    ]


def test_only_cvs_of_one_person_share_a_negative_id():
    ids = {resume.id: telegram_id(resume) for resume in RESUMES}
    assert max(ids.values()) < 0
    assert ids["01-baseline"] == ids["02-same-person-newer-cv"]
    assert len(set(ids.values())) == len(RESUMES) - 1
