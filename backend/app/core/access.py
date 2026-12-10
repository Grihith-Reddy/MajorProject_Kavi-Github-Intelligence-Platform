import re
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session


# Access is granted when a repository is synced. Re-check it against GitHub at most this often, so
# someone removed from a private repository loses KAVI access too (and their MCP/Guardian tokens).
ACCESS_RECHECK_AFTER = timedelta(hours=24)

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def is_uuid(value: str | None) -> bool:
    """IDs reach SQL as uuid casts; reject anything else up front so it is a 404, not a 500."""
    return bool(value) and bool(_UUID_RE.fullmatch(value))


def require_user_id(db: Session, auth0_sub: str) -> str:
    result = db.execute(
        text("SELECT id FROM users WHERE auth0_sub = :auth0_sub"),
        {"auth0_sub": auth0_sub},
    ).fetchone()
    if not result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return str(result[0])


def require_github_account(db: Session, user_id: str) -> dict:
    result = db.execute(
        text(
            """
            SELECT id, username, access_token_encrypted, token_scopes, authorization_type, updated_at
            FROM github_accounts
            WHERE user_id = :user_id
            """
        ),
        {"user_id": user_id},
    ).mappings().first()
    if not result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="GitHub account not connected")
    if result["authorization_type"] != "github_app":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reconnect GitHub to continue using KAVI with read-only permissions.",
        )
    return dict(result)


def assert_repo_access(db: Session, repo_id: str, auth0_sub: str) -> dict:
    if not is_uuid(repo_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found")
    repo = db.execute(
        text(
            """
            SELECT DISTINCT
                r.id,
                r.github_repo_id,
                r.full_name,
                r.owner,
                r.name,
                r.is_private,
                r.default_branch,
                r.synced_at,
                r.created_at,
                r.updated_at,
                ra.id AS access_id,
                ra.updated_at AS access_checked_at,
                ga.access_token_encrypted
            FROM repositories r
            JOIN repository_access ra ON ra.repository_id = r.id
            JOIN github_accounts ga ON ga.id = ra.github_account_id
            JOIN users u ON u.id = ga.user_id
            WHERE r.id = :repo_id
              AND u.auth0_sub = :auth0_sub
            """
        ),
        {"repo_id": repo_id, "auth0_sub": auth0_sub},
    ).mappings().first()
    if not repo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found")
    repo = dict(repo)
    access_id = repo.pop("access_id", None)
    checked_at = repo.pop("access_checked_at", None)
    token_encrypted = repo.pop("access_token_encrypted", None)
    if checked_at and checked_at < datetime.now(timezone.utc) - ACCESS_RECHECK_AFTER:
        _recheck_access_on_github(db, access_id, repo["full_name"], token_encrypted)
    return repo


def _recheck_access_on_github(db: Session, access_id: str, full_name: str, token_encrypted: str) -> None:
    # Imported here: the GitHub client and token helpers import settings that import this module's callers.
    from app.core.security import decrypt_token
    from app.services.github_service import GitHubService

    try:
        GitHubService(decrypt_token(token_encrypted)).get_repository(full_name)
    except HTTPException as exc:
        if exc.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND):
            db.execute(text("DELETE FROM repository_access WHERE id = :id"), {"id": access_id})
            db.commit()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found") from exc
        return  # GitHub unavailable or the token needs reconnecting: keep access and check next time
    db.execute(text("UPDATE repository_access SET updated_at = NOW() WHERE id = :id"), {"id": access_id})
    db.commit()


def revoke_repository_access(db: Session, repo_full_name: str, github_account_id: str) -> None:
    """GitHub no longer shows this repository to the account: remove its KAVI access."""
    db.execute(
        text(
            """
            DELETE FROM repository_access ra
            USING repositories r
            WHERE ra.repository_id = r.id AND r.full_name = :full_name AND ra.github_account_id = :account_id
            """
        ),
        {"full_name": repo_full_name, "account_id": github_account_id},
    )
    db.commit()


def assert_entry_access(db: Session, entry_id: str, auth0_sub: str) -> dict:
    if not is_uuid(entry_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge entry not found")
    entry = db.execute(
        text(
            """
            SELECT DISTINCT
                k.id,
                k.repo_id,
                r.full_name
            FROM knowledge_entries k
            JOIN repositories r ON r.id = k.repo_id
            JOIN repository_access ra ON ra.repository_id = r.id
            JOIN github_accounts ga ON ga.id = ra.github_account_id
            JOIN users u ON u.id = ga.user_id
            WHERE k.id = :entry_id
              AND u.auth0_sub = :auth0_sub
            """
        ),
        {"entry_id": entry_id, "auth0_sub": auth0_sub},
    ).mappings().first()
    if not entry:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge entry not found")
    return dict(entry)


def grant_repository_access(db: Session, repository_id: str, github_account_id: str, permission: str = "read") -> None:
    db.execute(
        text(
            """
            INSERT INTO repository_access (
                id, repository_id, github_account_id, permission
            )
            VALUES (
                gen_random_uuid(), :repository_id, :github_account_id, :permission
            )
            ON CONFLICT (repository_id, github_account_id)
            DO UPDATE SET
                permission = EXCLUDED.permission,
                updated_at = NOW()
            """
        ),
        {
            "repository_id": repository_id,
            "github_account_id": github_account_id,
            "permission": permission,
        },
    )
