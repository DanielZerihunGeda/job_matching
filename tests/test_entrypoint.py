"""Tests for direct package-directory execution."""

import unittest
from unittest.mock import patch

from job_matching.__main__ import app, main


class EntrypointTests(unittest.TestCase):
    @patch("job_matching.__main__.uvicorn.run")
    def test_main_runs_the_application_on_localhost(self, run_server: object) -> None:
        main()

        run_server.assert_called_once_with(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    unittest.main()
