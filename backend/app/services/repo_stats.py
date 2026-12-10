"""Repository activity queries shared by the Evolution page, chat retrieval and chat memory."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


def pr_stats(db: Session, repo_id: str) -> dict[str, Any]:
    row = db.execute(
        text(
            """
            SELECT
                COUNT(*) AS total_prs,
                COUNT(*) FILTER (WHERE merged_at IS NOT NULL) AS merged_prs,
                COUNT(DISTINCT author_login) FILTER (WHERE author_login IS NOT NULL) AS contributors,
                MIN(created_at) AS first_pr_at,
                MAX(COALESCE(merged_at, updated_at, created_at)) AS last_pr_at
            FROM pull_requests
            WHERE repo_id = :repo_id
            """
        ),
        {"repo_id": repo_id},
    ).mappings().first()
    return dict(row) if row else {}


def monthly_activity(db: Session, repo_id: str) -> list[Any]:
    return db.execute(
        text(
            """
            SELECT
                TO_CHAR(DATE_TRUNC('month', COALESCE(merged_at, created_at)), 'YYYY-MM') AS month,
                COUNT(*) AS pr_count,
                COUNT(*) FILTER (WHERE merged_at IS NOT NULL) AS merged_count
            FROM pull_requests
            WHERE repo_id = :repo_id
            GROUP BY month
            ORDER BY month
            """
        ),
        {"repo_id": repo_id},
    ).mappings().all()


def top_files(db: Session, repo_id: str, limit: int) -> list[Any]:
    return db.execute(
        text(
            """
            SELECT file_path, COUNT(*) AS change_count
            FROM file_mappings
            WHERE repo_id = :repo_id
            GROUP BY file_path
            ORDER BY change_count DESC
            LIMIT :limit
            """
        ),
        {"repo_id": repo_id, "limit": limit},
    ).mappings().all()


def top_contributors(db: Session, repo_id: str, limit: int) -> list[Any]:
    return db.execute(
        text(
            """
            SELECT author_login, COUNT(*) AS pr_count
            FROM pull_requests
            WHERE repo_id = :repo_id AND author_login IS NOT NULL
            GROUP BY author_login
            ORDER BY pr_count DESC
            LIMIT :limit
            """
        ),
        {"repo_id": repo_id, "limit": limit},
    ).mappings().all()


def recent_prs(db: Session, repo_id: str, limit: int = 12) -> list[Any]:
    return db.execute(
        text(
            """
            SELECT github_pr_number, title, state, author_login, merged_at, created_at, updated_at
            FROM pull_requests
            WHERE repo_id = :repo_id
            ORDER BY COALESCE(merged_at, updated_at, created_at) DESC
            LIMIT :limit
            """
        ),
        {"repo_id": repo_id, "limit": limit},
    ).mappings().all()
