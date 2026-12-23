"""Tests for the foundational FastAPI application."""

import unittest

from fastapi.routing import APIRoute

from job_matching.core.config import Settings
from job_matching.main import create_app


class ApplicationTests(unittest.TestCase):
    def test_factory_applies_settings(self) -> None:
        settings = Settings(
            name="Test API",
            environment="testing",
            debug=True,
            docs_enabled=False,
        )

        application = create_app(settings)

        self.assertEqual(application.title, "Test API")
        self.assertTrue(application.debug)
        self.assertIs(application.state.settings, settings)
        self.assertIsNone(application.docs_url)
        self.assertIsNone(application.openapi_url)

    def test_swagger_uses_bearer_auth_for_protected_operations(self) -> None:
        schema = create_app(Settings(environment="testing")).openapi()
        bearer = schema["components"]["securitySchemes"]["HTTPBearer"]
        self.assertEqual((bearer["type"], bearer["scheme"]), ("http", "bearer"))
        for path, methods in schema["paths"].items():
            for operation in methods.values():
                if path == "/api/v1/health/live":
                    self.assertNotIn("security", operation)
                    continue
                self.assertEqual(operation["security"], [{"HTTPBearer": []}])
                for parameter in operation.get("parameters", []):
                    self.assertNotEqual(parameter["name"].lower(), "authorization")

    def test_swagger_upload_form_uses_the_wire_field_names(self) -> None:
        schema = create_app(Settings(environment="testing")).openapi()
        upload = schema["paths"]["/api/v1/candidate-ingestions"]["post"]
        form = upload["requestBody"]["content"]["multipart/form-data"]["schema"]
        body = schema["components"]["schemas"][form["$ref"].split("/")[-1]]
        self.assertEqual(
            set(body["required"]), {"document", "telegramId", "sourceMessageId"}
        )
        self.assertEqual(body["properties"]["document"]["format"], "binary")

    def test_application_composes_ingestion_and_health_contracts(self) -> None:
        application = create_app(Settings(environment="testing"))

        path_operations = [
            route for route in application.routes if isinstance(route, APIRoute)
        ]

        self.assertEqual(
            {(route.path, next(iter(route.methods))) for route in path_operations},
            {
                ("/api/v1/candidate-ingestions", "POST"),
                ("/api/v1/candidate-ingestions/{job_id}", "GET"),
                ("/api/v1/health/live", "GET"),
                ("/api/v1/health/ready", "GET"),
                ("/api/v1/health/metrics", "GET"),
                ("/api/v1/candidate-matches", "POST"),
            },
        )


if __name__ == "__main__":
    unittest.main()
