"""Tests for the application-scoped async Neo4j connector."""

from __future__ import annotations

import unittest
from typing import Any, cast

from fastapi import FastAPI
from neo4j import READ_ACCESS, AsyncDriver, Query, RoutingControl
from pydantic import ValidationError
from starlette.requests import Request

from job_matching.api.dependencies import get_neo4j
from job_matching.core.config import Neo4jSettings, Settings
from job_matching.core.lifespan import lifespan
from job_matching.db import Neo4jConnector
from job_matching.main import create_app


class FakeDriver:
    def __init__(self, *, connectivity_error: Exception | None = None) -> None:
        self.connectivity_error = connectivity_error
        self.verify_calls = 0
        self.close_calls = 0
        self.execute_calls: list[tuple[Query, dict[str, Any]]] = []
        self.session_config: dict[str, Any] | None = None
        self.result = object()

    async def verify_connectivity(self) -> None:
        self.verify_calls += 1
        if self.connectivity_error is not None:
            raise self.connectivity_error

    async def close(self) -> None:
        self.close_calls += 1

    async def execute_query(self, query: Query, **config: Any) -> object:
        self.execute_calls.append((query, config))
        return self.result

    def session(self, **config: Any) -> object:
        self.session_config = config
        return self.result


class FakeConnector:
    def __init__(self) -> None:
        self.start_calls = 0
        self.close_calls = 0

    async def start(self) -> None:
        self.start_calls += 1

    async def close(self) -> None:
        self.close_calls += 1


class FakeRuntime:
    def __init__(self) -> None:
        self.postgres = object()
        self.neo4j = object()
        self.clamav = object()
        self.ingestion_repository = object()
        self.start_calls = 0
        self.close_calls = 0

    async def start(self) -> None:
        self.start_calls += 1

    async def close(self) -> None:
        self.close_calls += 1


def connector_settings(**overrides: Any) -> Neo4jSettings:
    values: dict[str, Any] = {
        "uri": "neo4j+s://graph.example.com:7687",
        "username": "app_user",
        "password": "secret",
        "database": "jobs",
    }
    values.update(overrides)
    return Neo4jSettings(_env_file=None, **values)


class Neo4jSettingsTests(unittest.TestCase):
    def test_credentials_in_uri_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            connector_settings(uri="neo4j+s://user:password@graph.example.com")

    def test_password_is_redacted(self) -> None:
        settings = Neo4jSettings(
            _env_file=None,
            uri="bolt://localhost:7687",
            username="app_user",
            password="secret/password",  # noqa: S106 - synthetic redaction sentinel
        )

        self.assertEqual(settings.username, "app_user")
        self.assertEqual(settings.password.get_secret_value(), "secret/password")
        self.assertNotIn("secret/password", repr(settings))

    def test_production_requires_verified_tls(self) -> None:
        with self.assertRaisesRegex(ValueError, "certificate-verified"):
            connector_settings(
                uri="neo4j+ssc://graph.example.com"
            ).validate_for_environment("production")


class Neo4jConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_configures_one_pool_and_close_is_idempotent(self) -> None:
        fake_driver = FakeDriver()
        factory_calls: list[tuple[str, dict[str, Any]]] = []

        def factory(uri: str, **config: Any) -> AsyncDriver:
            factory_calls.append((uri, config))
            return cast(AsyncDriver, fake_driver)

        connector = Neo4jConnector(
            connector_settings(max_connection_pool_size=23),
            environment="production",
            driver_factory=factory,
        )

        await connector.start()
        await connector.start()

        self.assertTrue(connector.is_started)
        self.assertEqual(fake_driver.verify_calls, 1)
        self.assertEqual(len(factory_calls), 1)
        self.assertEqual(factory_calls[0][0], "neo4j+s://graph.example.com:7687")
        self.assertEqual(factory_calls[0][1]["auth"], ("app_user", "secret"))
        self.assertEqual(factory_calls[0][1]["max_connection_pool_size"], 23)

        await connector.close()
        await connector.close()

        self.assertFalse(connector.is_started)
        self.assertEqual(fake_driver.close_calls, 1)

    async def test_failed_connectivity_closes_partial_driver(self) -> None:
        fake_driver = FakeDriver(connectivity_error=OSError("unreachable"))
        connector = Neo4jConnector(
            connector_settings(),
            environment="production",
            driver_factory=lambda *_args, **_kwargs: cast(AsyncDriver, fake_driver),
        )

        with self.assertRaisesRegex(OSError, "unreachable"):
            await connector.start()

        self.assertFalse(connector.is_started)
        self.assertEqual(fake_driver.close_calls, 1)

    async def test_reads_are_parameterized_routed_and_database_scoped(self) -> None:
        fake_driver = FakeDriver()
        settings = connector_settings(query_timeout_seconds=2.5)
        connector = Neo4jConnector(
            settings,
            environment="production",
            driver_factory=lambda *_args, **_kwargs: cast(AsyncDriver, fake_driver),
        )
        await connector.start()

        result = await connector.execute_read(
            "MATCH (c:Candidate {user_id: $user_id}) RETURN c.user_id AS user_id",
            {"user_id": 42},
        )

        query, config = fake_driver.execute_calls[0]
        self.assertIs(result, fake_driver.result)
        self.assertEqual(query.timeout, 2.5)
        self.assertEqual(config["parameters_"], {"user_id": 42})
        self.assertEqual(config["routing_"], RoutingControl.READ)
        self.assertEqual(config["database_"], "jobs")

    async def test_session_uses_database_read_mode_and_fetch_size(self) -> None:
        fake_driver = FakeDriver()
        connector = Neo4jConnector(
            connector_settings(fetch_size=250),
            environment="production",
            driver_factory=lambda *_args, **_kwargs: cast(AsyncDriver, fake_driver),
        )
        await connector.start()

        session = connector.session(access_mode="READ")

        self.assertIs(session, fake_driver.result)
        self.assertEqual(
            fake_driver.session_config,
            {
                "database": "jobs",
                "default_access_mode": READ_ACCESS,
                "fetch_size": 250,
            },
        )


class FastAPIInjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_owns_injected_runtime(self) -> None:
        runtime = FakeRuntime()
        application = create_app(
            Settings(environment="testing"),
            runtime=cast(Any, runtime),
        )

        async with lifespan(application):
            self.assertEqual(runtime.start_calls, 1)
            self.assertEqual(runtime.close_calls, 0)
            self.assertIs(
                application.state.ingestion_repository,
                runtime.ingestion_repository,
            )

        self.assertEqual(runtime.close_calls, 1)

    async def test_dependency_returns_connector_from_application_state(self) -> None:
        connector = FakeConnector()
        application = FastAPI()
        application.state.neo4j = connector
        request = Request({"type": "http", "app": application})

        self.assertIs(await get_neo4j(request), connector)


if __name__ == "__main__":
    unittest.main()
