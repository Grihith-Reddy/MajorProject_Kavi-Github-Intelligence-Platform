"""Stale sync jobs are recycled, and a job that used up its attempts fails instead of blocking the repo.

Runs only when TEST_DATABASE_URL points at a *_test database; everything is rolled back.
"""

import unittest

from sqlalchemy import text

from app.services.sync_jobs import enqueue_sync_job, recycle_stale_jobs
from tests import test_guardian_integration as base  # module import: keeps pytest from collecting its tests twice


class SyncJobRecycleTests(unittest.TestCase):
    setUpClass = classmethod(base.GuardianIntegrationTests.setUpClass.__func__)
    setUp = base.GuardianIntegrationTests.setUp
    tearDown = base.GuardianIntegrationTests.tearDown
    _seed = base.GuardianIntegrationTests._seed

    def _running_job(self, *, attempts: int, idle: str) -> tuple[str, str]:
        account_id = self.session.execute(text("SELECT id FROM github_accounts WHERE user_id = :u"), {"u": self.user_id}).scalar()
        job_id = self.session.execute(
            text(
                f"""
                INSERT INTO sync_jobs (user_id, github_account_id, repo_full_name, status, attempt_count, max_attempts,
                                       started_at, updated_at)
                VALUES (:u, :a, 'org/shop', 'running', :n, 3, NOW() - INTERVAL '{idle}', NOW() - INTERVAL '{idle}')
                RETURNING id
                """
            ),
            {"u": self.user_id, "a": account_id, "n": attempts},
        ).scalar()
        self.session.commit()
        return str(job_id), str(account_id)

    def _status(self, job_id: str) -> str:
        return self.session.execute(text("SELECT status FROM sync_jobs WHERE id = :j"), {"j": job_id}).scalar()

    def test_busy_job_is_left_alone(self):
        job_id, _ = self._running_job(attempts=1, idle="1 minute")
        self.assertEqual(recycle_stale_jobs(self.session), 0)
        self.assertEqual(self._status(job_id), "running")

    def test_stale_job_is_requeued_and_reused(self):
        job_id, account_id = self._running_job(attempts=1, idle="2 hours")
        job = enqueue_sync_job(self.session, user_id=str(self.user_id), github_account_id=account_id, repo_full_name="org/shop")
        self.assertEqual(str(job["id"]), job_id)
        self.assertEqual(self._status(job_id), "queued")

    def test_stale_job_out_of_attempts_fails_and_a_new_job_starts(self):
        job_id, account_id = self._running_job(attempts=3, idle="2 hours")
        job = enqueue_sync_job(self.session, user_id=str(self.user_id), github_account_id=account_id, repo_full_name="org/shop")
        self.assertNotEqual(str(job["id"]), job_id)
        self.assertEqual(self._status(job_id), "failed")
        self.assertEqual(job["status"], "queued")


if __name__ == "__main__":
    unittest.main()
