"""Repository access is re-checked against GitHub once a day and removed when GitHub hides the repo.

Runs only when TEST_DATABASE_URL points at a *_test database; everything is rolled back.
"""

import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import text

from app.core.security import UserContext, get_current_user
from app.main import app
from tests import test_guardian_integration as base  # module import: keeps pytest from collecting its tests twice


class AccessRecheckTests(unittest.TestCase):
    setUpClass = classmethod(base.GuardianIntegrationTests.setUpClass.__func__)
    setUp = base.GuardianIntegrationTests.setUp
    tearDown = base.GuardianIntegrationTests.tearDown
    _seed = base.GuardianIntegrationTests._seed

    def _age_access(self):
        self.session.execute(text("UPDATE repository_access SET updated_at = NOW() - INTERVAL '2 days' WHERE repository_id = :r"), {"r": self.repo_id})
        self.session.commit()
        app.dependency_overrides[get_current_user] = lambda: UserContext(sub="uid-1", email="a@example.com")

    def _access_rows(self) -> int:
        return self.session.execute(text("SELECT COUNT(*) FROM repository_access WHERE repository_id = :r"), {"r": self.repo_id}).scalar()

    def test_access_is_removed_when_github_no_longer_shows_the_repo(self):
        self._age_access()
        with patch("app.core.security.decrypt_token", return_value="t"), patch(
            "app.services.github_service.GitHubService.get_repository", side_effect=HTTPException(status_code=404, detail="GitHub resource not found")
        ):
            response = self.client.get(f"/api/knowledge/repositories/{self.repo_id}/git-explorer")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._access_rows(), 0)

    def test_a_github_403_keeps_access(self):
        self._age_access()
        with patch("app.core.security.decrypt_token", return_value="t"), patch(
            "app.services.github_service.GitHubService.get_repository", side_effect=HTTPException(status_code=403, detail="secondary rate limit")
        ):
            response = self.client.get(f"/api/knowledge/repositories/{self.repo_id}/git-explorer")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._access_rows(), 1)
        retry_soon = self.session.execute(
            text("SELECT updated_at BETWEEN NOW() - INTERVAL '24 hours' AND NOW() - INTERVAL '22 hours' FROM repository_access WHERE repository_id = :r"),
            {"r": self.repo_id},
        ).scalar()
        self.assertTrue(retry_soon)  # next re-check in about an hour, not on every request

    def test_access_is_kept_and_refreshed_when_github_still_shows_it(self):
        self._age_access()
        with patch("app.core.security.decrypt_token", return_value="t"), patch(
            "app.services.github_service.GitHubService.get_repository", return_value={"full_name": "org/shop"}
        ):
            response = self.client.get(f"/api/knowledge/repositories/{self.repo_id}/git-explorer")
        self.assertEqual(response.status_code, 200, response.text)
        fresh = self.session.execute(
            text("SELECT updated_at > NOW() - INTERVAL '1 hour' FROM repository_access WHERE repository_id = :r"), {"r": self.repo_id}
        ).scalar()
        self.assertTrue(fresh)


if __name__ == "__main__":
    unittest.main()
