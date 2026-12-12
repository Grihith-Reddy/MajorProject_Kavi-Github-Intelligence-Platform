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


    def test_revoked_github_token_asks_to_reconnect_instead_of_signing_out(self):
        response = requests.Response()
        response.status_code = 401
        response._content = b'{"message": "Bad credentials"}'
        with patch("app.services.github_service.requests.request", return_value=response):
            with self.assertRaises(HTTPException) as ctx:
                GitHubService("token").get_repository("org/shop")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("Reconnect GitHub", ctx.exception.detail)

    def test_undecryptable_stored_token_is_409(self):
        from app.core.security import decrypt_token

        with self.assertRaises(HTTPException) as ctx:
            decrypt_token("not-a-fernet-token")
        self.assertEqual(ctx.exception.status_code, 409)

if __name__ == "__main__":
    unittest.main()
