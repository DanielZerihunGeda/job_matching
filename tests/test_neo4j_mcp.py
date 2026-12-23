import pytest
from pydantic import SecretStr

from job_matching.core.config import Neo4jSettings
from job_matching.db.neo4j_mcp import Neo4jMCP
from job_matching.domain import ErrorCode, IngestionError


async def test_unavailable_mcp_is_retryable_and_does_not_log_credentials(caplog):
    graph = Neo4jMCP(
        Neo4jSettings(mcp_url="http://127.0.0.1:1", password=SecretStr("private-test")),
        1,
    )
    with pytest.raises(IngestionError) as failure:
        async with graph.session():
            raise AssertionError("unexpectedly connected")
    assert failure.value.code == ErrorCode.NEO4J_UNAVAILABLE
    assert failure.value.retryable
    assert "private-test" not in caplog.text + str(failure.value)
