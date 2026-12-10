import unittest
from unittest.mock import patch

import requests
from fastapi import HTTPException

from app.core.resilience import github_circuit_breaker
from app.services.github_service import GitHubService


class GitHubRetryTests(unittest.TestCase):
    def tearDown(self):
        github_circuit_breaker.record_success()  # leave the shared breaker closed for other tests

    def test_exhausted_retries_become_a_clear_503(self):
        service = GitHubService("token")
        with patch("app.services.github_service.requests.request", side_effect=requests.ConnectionError("down")), patch.object(
            GitHubService._request.retry, "sleep", lambda *_: None
        ):
            with self.assertRaises(HTTPException) as ctx:
                service.get_repository("org/shop")
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("GitHub is not responding", ctx.exception.detail)


if __name__ == "__main__":
    unittest.main()
