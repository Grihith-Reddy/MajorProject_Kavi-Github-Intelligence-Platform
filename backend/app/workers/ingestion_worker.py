import argparse
import logging
import threading
import time

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.audit import audit_log
from app.core.database import SessionLocal
from app.core.security import decrypt_token
from app.core.settings import settings
from app.services.ingestion_service import sync_repository
from app.services.sync_jobs import (
    claim_next_sync_job,
    mark_sync_job_failed,
    mark_sync_job_succeeded,
    recycle_stale_jobs,
    update_sync_job_progress,
)


logger = logging.getLogger(__name__)


def _get_github_token(db, github_account_id: str) -> str:
    account = db.execute(
        text(
            """
            SELECT access_token_encrypted, authorization_type
            FROM github_accounts
            WHERE id = :github_account_id
            """
        ),
        {"github_account_id": github_account_id},
    ).mappings().first()
    if not account:
        raise RuntimeError("GitHub account not found for sync job")
    if account["authorization_type"] != "github_app":
        raise RuntimeError("GitHub account must be reconnected using the read-only GitHub App")
    return decrypt_token(account["access_token_encrypted"])


def _progress_writer(job_id: str):
    """Persist progress through a separate session so it never commits partial ingestion state."""

    def _write(progress: dict) -> None:
        progress_db = SessionLocal()
        try:
            update_sync_job_progress(progress_db, job_id=job_id, progress=progress)
        finally:
            progress_db.close()

    return _write


def execute_job(db, job: dict) -> None:
    try:
        token = _get_github_token(db, job["github_account_id"])
        result = sync_repository(
            db,
            job["repo_full_name"],
            token,
            job["github_account_id"],
            full_resync=bool(job.get("full_resync")),
            progress_callback=_progress_writer(str(job["id"])),
        )
        mark_sync_job_succeeded(db, job_id=job["id"], repo_id=result["repo_id"], result_summary=result)
        _progress_writer(str(job["id"]))(
            {"phase": "completed", "processed": result.get("synced_prs", 0), "total": result.get("synced_prs", 0)}
        )
        audit_log(
            "sync.job.completed",
            job_id=job["id"],
            repo_full_name=job["repo_full_name"],
            repo_id=result["repo_id"],
            synced_prs=result.get("synced_prs", 0),
            error_count=len(result.get("errors", [])),
        )
    except Exception as exc:
        logger.exception("Sync worker job failed")
        db.rollback()
        mark_sync_job_failed(db, job_id=job["id"], error_message=_safe_error(exc))
        audit_log(
            "sync.job.failed",
            job_id=job["id"],
            repo_full_name=job["repo_full_name"],
            error=str(exc),
        )


def _safe_error(exc: Exception) -> str:
    """The message stored on the job, which the UI shows: never raw SQL from a database error."""
    if isinstance(exc, SQLAlchemyError):
        return "A database error interrupted the sync. Try again in a minute."
    return str(exc)[:300] or type(exc).__name__


def process_one_job() -> bool:
    db = SessionLocal()
    try:
        recycle_stale_jobs(db)
        job = claim_next_sync_job(db)
        if not job:
            return False
        execute_job(db, job)
        return True
    except Exception:
        logger.exception("Sync worker loop failed")
        return False  # back off: a failing database must not be polled in a tight loop
    finally:
        db.close()


# Inline syncs run on the API's worker threads and each holds a DB connection for minutes, so only
# a few may run at once. A job that finds no free permit stays 'queued'; whoever holds a permit
# keeps pulling queued jobs before letting go, so it still runs, just later.
_inline_permits = threading.BoundedSemaphore(settings.INLINE_SYNC_MAX_CONCURRENT)


def _due_job_waiting() -> bool:
    db = SessionLocal()
    try:
        return db.execute(
            text(
                "SELECT 1 FROM sync_jobs WHERE status = 'queued' AND available_at <= NOW() "
                "AND attempt_count < max_attempts LIMIT 1"
            )
        ).first() is not None
    except Exception:
        logger.exception("Could not check for waiting sync jobs")
        return False
    finally:
        db.close()


def process_job_by_id(job_id: str) -> bool:
    """Run a queued job in-process (called right after the API enqueues it), within the inline cap.

    With a free permit: run this job, then any other due queued jobs. Without one: return and
    leave the job queued for the permit holder. After letting go, check once more so a job queued
    in that gap is not left waiting.
    """
    ran = False
    while _inline_permits.acquire(blocking=False):
        try:
            ran = _process_claimed_job(job_id) or ran
            while process_one_job():
                pass
        finally:
            _inline_permits.release()
        if not _due_job_waiting():
            break
    return ran


def _process_claimed_job(job_id: str) -> bool:
    """Claim and run one specific job. FOR UPDATE SKIP LOCKED makes this a no-op if someone else has it."""
    db = SessionLocal()
    try:
        job = claim_next_sync_job(db, job_id=job_id)
        if not job:
            return False
        execute_job(db, job)
        return True
    except Exception:
        logger.exception("Inline sync job failed")
        return False
    finally:
        db.close()


def run_forever() -> None:
    while True:
        processed = process_one_job()
        if not processed:
            time.sleep(settings.SYNC_WORKER_POLL_SECONDS)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Process KAVI repository ingestion jobs.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process at most one queued job and exit.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=settings.LOG_LEVEL)
    if args.once:
        process_one_job()
    else:
        run_forever()


if __name__ == "__main__":
    main()
