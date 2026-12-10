import logging
from collections import Counter
from typing import Any
import json
import queue
import threading
import re

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.access import assert_repo_access, is_uuid, require_github_account, require_user_id
from app.core.audit import audit_log
from app.core.database import get_db
from app.core.security import UserContext, decrypt_token, get_current_user
from app.services.ai_service import AIService
from app.core.database import SessionLocal
from app.services.agent_service import AgentUnavailable, RepoAgentTools, history_from_memory, run_agent
from app.services.embedding_service import reciprocal_rank_fusion, semantic_search
from app.services.github_service import GitHubService
from app.services.memory_service import (
    append_chat_message,
    build_memory_context,
    delete_repository_conversations,
    ensure_chat_conversation,
    extract_turn_memory_items,
    get_conversation_with_messages,
    list_conversations,
    upsert_memory_items,
)

router = APIRouter(prefix="/chat", tags=["chat"])
logger = logging.getLogger(__name__)

_QUERY_TOKEN_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_./\\-]{1,}")
_QUERY_STOP_WORDS = {
    "a",
    "about",
    "an",
    "and",
    "are",
    "can",
    "code",
    "did",
    "do",
    "does",
    "explain",
    "file",
    "files",
    "for",
    "from",
    "function",
    "how",
    "i",
    "in",
    "is",
    "line",
    "lines",
    "me",
    "method",
    "module",
    "of",
    "or",
    "please",
    "project",
    "repo",
    "repository",
    "show",
    "tell",
    "that",
    "the",
    "this",
    "to",
    "was",
    "what",
    "where",
    "which",
    "who",
    "why",
    "with",
}
_TEXT_FILE_EXTENSIONS = {
    ".c",
    ".cc",
    ".cfg",
    ".conf",
    ".cpp",
    ".cs",
    ".css",
    ".csv",
    ".env",
    ".go",
    ".graphql",
    ".h",
    ".hpp",
    ".html",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".jsx",
    ".kt",
    ".md",
    ".php",
    ".properties",
    ".py",
    ".rb",
    ".rs",
    ".scss",
    ".sh",
    ".sql",
    ".swift",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}


class ChatQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    repo_id: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=4000)
    limit: int = Field(default=5, ge=1, le=15)
    mode: str | None = Field(default=None, max_length=32)
    conversation_id: str | None = Field(default=None, max_length=64)
    # Time-Travel: answer as the repository was at the end of this day (YYYY-MM-DD).
    as_of: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


def _ensure_user_id(db: Session, current_user: UserContext) -> str:
    result = db.execute(
        text(
            """
            INSERT INTO users (id, auth0_sub, email, name)
            VALUES (gen_random_uuid(), :auth0_sub, :email, :name)
            ON CONFLICT (auth0_sub)
            DO UPDATE SET
                email = EXCLUDED.email,
                name = EXCLUDED.name,
                updated_at = NOW()
            RETURNING id
            """
        ),
        {
            "auth0_sub": current_user.sub,
            "email": current_user.email,
            "name": current_user.name,
        },
    ).fetchone()
    return str(result[0])


def _resolve_mode(query: str, mode: str | None) -> str:
    if mode and mode.strip().lower() in {"default", "repo_overview"}:
        return mode.strip().lower()

    normalized_query = query.strip().lower()
    overview_phrases = {
        "explain entire repo",
        "explain the entire repo",
        "repo overview",
        "project overview",
        "full repo overview",
        "explain repository",
    }
    if any(phrase in normalized_query for phrase in overview_phrases):
        return "repo_overview"
    if "entire repo" in normalized_query or "whole repo" in normalized_query:
        return "repo_overview"
    return "default"


def _extract_search_terms(query: str, limit: int = 10) -> list[str]:
    seen: set[str] = set()
    terms: list[str] = []
    text_value = str(query or "")

    for raw_token in _QUERY_TOKEN_RE.findall(text_value):
        token = raw_token.strip("`'\"()[]{}<>,:;!?").replace("\\", "/").strip("/")
        if not token:
            continue

        lowered_token = token.lower()
        token_parts = [lowered_token]
        token_parts.extend(part for part in re.split(r"[._/-]+", token) if part)
        # Split CamelCase/PascalCase tokens so class/function names are searchable.
        token_parts.extend(part.lower() for part in re.findall(r"[A-Z]+(?=[A-Z][a-z]|[0-9]|$)|[A-Z]?[a-z]+|[0-9]+", raw_token))
        if "/" in token:
            token_parts.append(token.split("/")[-1].lower())
        if "." in token:
            token_parts.append(token.split(".")[0].lower())

        for part in token_parts:
            normalized = str(part).strip().strip("-_").lower()
            if len(normalized) < 3:
                continue
            if normalized in _QUERY_STOP_WORDS:
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            terms.append(normalized)
            if len(terms) >= limit:
                return terms

    return terms


def _extract_symbol_hints(query: str, limit: int = 8) -> list[str]:
    text_value = str(query or "")
    hints: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        normalized = str(value or "").strip().strip("`'\"").strip("_-").lower()
        if len(normalized) < 3:
            return
        if normalized in _QUERY_STOP_WORDS:
            return
        if normalized in seen:
            return
        seen.add(normalized)
        hints.append(normalized)

    for match in re.finditer(r"`([^`]{2,120})`", text_value):
        candidate = match.group(1)
        for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", candidate):
            _add(token)

    # Capture symbols near "class/method/function" mentions.
    for match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\s+(?:class|method|function)\b", text_value, re.IGNORECASE):
        _add(match.group(1))

    # Capture CamelCase / PascalCase identifiers directly.
    for token in re.findall(r"\b[A-Z][A-Za-z0-9_]{2,}\b", text_value):
        _add(token)

    return hints[:limit]


def _has_file_path_signal(query: str) -> bool:
    text_value = str(query or "")
    if "/" in text_value or "\\" in text_value:
        return True
    return bool(re.search(r"\b[a-zA-Z0-9_.-]+\.[a-zA-Z0-9]{1,8}\b", text_value))


def _extract_requested_file_path(query: str) -> str | None:
    lowered = str(query or "").lower()
    asks_for_contents = bool(re.search(r"\b(code|contents?|source)\b", lowered))
    asks_to_open_file = bool(re.search(r"\b(show|give|read|print|display|open)\b", lowered)) and bool(
        re.search(r"\bfile\b", lowered)
    )
    if not asks_for_contents and not asks_to_open_file:
        return None

    extensions = "|".join(
        re.escape(extension[1:])
        for extension in sorted(_TEXT_FILE_EXTENSIONS, key=len, reverse=True)
    )
    file_pattern = re.compile(
        rf"(?<![A-Za-z0-9_])([A-Za-z0-9_.-]+(?:[/\\][A-Za-z0-9_.-]+)*\.(?:{extensions}))(?![A-Za-z0-9_])",
        re.IGNORECASE,
    )
    match = file_pattern.search(str(query or ""))
    if not match:
        return None

    return match.group(1).replace("\\", "/").strip("/")


def _match_requested_file_paths(requested_path: str, tree_paths: list[str]) -> list[str]:
    normalized_request = str(requested_path or "").replace("\\", "/").strip("/").lower()
    if not normalized_request:
        return []

    normalized_paths = [
        str(path or "").replace("\\", "/").strip("/")
        for path in tree_paths
        if str(path or "").strip()
    ]
    exact_matches = [path for path in normalized_paths if path.lower() == normalized_request]
    if exact_matches or "/" in normalized_request:
        return exact_matches

    return [
        path
        for path in normalized_paths
        if path.rsplit("/", 1)[-1].lower() == normalized_request
    ]


def _resolve_requested_file(
    db: Session,
    requested_path: str,
    current_user: UserContext,
    repo_meta: dict[str, Any],
) -> dict[str, Any]:
    user_id = require_user_id(db, current_user.sub)
    gh_account = require_github_account(db, user_id)
    github = GitHubService(decrypt_token(gh_account["access_token_encrypted"]))
    repo_full_name = str(repo_meta.get("full_name") or "").strip()
    if not repo_full_name:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Repository metadata is missing its GitHub name.",
        )

    branch = str(repo_meta.get("default_branch") or "").strip()
    try:
        live_repo = github.get_repository(repo_full_name)
        branch = str(live_repo.get("default_branch") or branch).strip()
    except HTTPException as exc:
        if exc.status_code != status.HTTP_404_NOT_FOUND:
            raise
        logger.warning("Unable to refresh GitHub repository metadata for requested file")

    branch = branch or "main"
    tree_rows = github.list_repository_tree(repo_full_name, branch=branch, max_entries=10000)
    tree_paths = [
        str(item.get("path") or "").strip()
        for item in tree_rows
        if isinstance(item, dict) and item.get("path")
    ]
    matches = _match_requested_file_paths(requested_path, tree_paths)
    if not matches and "/" not in requested_path:
        matches = github.search_code_paths(repo_full_name, requested_path, per_page=30)
        matches = _match_requested_file_paths(requested_path, matches)

    if not matches:
        if "/" in requested_path:
            try:
                content = github.get_file_content(
                    repo_full_name,
                    requested_path,
                    ref=branch,
                    max_chars=60000,
                )
            except HTTPException as exc:
                if exc.status_code != status.HTTP_404_NOT_FOUND:
                    raise
                content = ""
            if content:
                return {
                    "status": "found",
                    "branch": branch,
                    "repo_full_name": repo_full_name,
                    "file_path": requested_path,
                    "content": content,
                    "truncated": len(content) >= 60000,
                }
        return {"status": "not_found", "branch": branch, "repo_full_name": repo_full_name}
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "branch": branch,
            "repo_full_name": repo_full_name,
            "matches": matches[:10],
        }

    file_path = matches[0]
    content = github.get_file_content(
        repo_full_name,
        file_path,
        ref=branch,
        max_chars=60000,
    )
    if not content:
        return {
            "status": "unavailable",
            "branch": branch,
            "repo_full_name": repo_full_name,
            "file_path": file_path,
        }

    return {
        "status": "found",
        "branch": branch,
        "repo_full_name": repo_full_name,
        "file_path": file_path,
        "content": content,
        "truncated": len(content) >= 60000,
    }


def _build_requested_file_answer(requested_path: str, resolution: dict[str, Any]) -> dict[str, Any]:
    status_value = str(resolution.get("status") or "")
    repo_full_name = str(resolution.get("repo_full_name") or "the selected repository")
    branch = str(resolution.get("branch") or "the default branch")
    ai_service = AIService()
    structured: dict[str, Any] = {
        "title": f"File: {requested_path}",
        "summary": "",
        "sections": [],
        "code_references": [],
        "code_snippets": [],
        "timeline_highlights": [],
        "limitations": [],
    }
    sources: list[dict[str, Any]] = []

    if status_value == "found":
        file_path = str(resolution["file_path"])
        content = str(resolution["content"])
        line_count = content.count("\n") + (1 if content else 0)
        structured["summary"] = f"Current contents of `{file_path}` in `{repo_full_name}` on branch `{branch}`."
        structured["code_snippets"] = [
            {
                "title": file_path.rsplit("/", 1)[-1],
                "description": "Exact file contents fetched from the connected GitHub repository.",
                "language": ai_service._infer_language_from_path(file_path),
                "code": content,
                "file_path": file_path,
                "start_line": 1,
                "end_line": line_count,
                "source": "repository",
            }
        ]
        if resolution.get("truncated"):
            structured["limitations"].append(
                "The file exceeds the 60,000-character response limit; only the beginning is shown."
            )
        sources = [
            {
                "entry_id": f"live-file::{file_path}",
                "pr_number": None,
                "pr_title": f"Current file: {file_path}",
                "pr_url": None,
                "summary": f"File read directly from branch {branch}.",
                "intent": "Exact file content was fetched from GitHub.",
                "files": [{"file_path": file_path, "start_line": 1, "end_line": line_count}],
                "rank": 1000.0,
            }
        ]
    elif status_value == "ambiguous":
        matches = [str(path) for path in resolution.get("matches", [])]
        structured["summary"] = (
            f"Found multiple files named `{requested_path}` in `{repo_full_name}` on branch `{branch}`. "
            "No file contents were selected."
        )
        if matches:
            structured["sections"] = [
                {"heading": "Matching paths", "bullets": matches}
            ]
        structured["limitations"] = ["Ask again using the complete repository-relative path."]
    elif status_value == "not_found":
        structured["summary"] = (
            f"I could not find an exact match for `{requested_path}` in `{repo_full_name}` "
            f"on branch `{branch}`. I have not guessed or generated file contents."
        )
        structured["limitations"] = [
            "Check the filename or branch, or sync the repository if the file was recently added."
        ]
    else:
        structured["summary"] = (
            f"I found `{requested_path}` in `{repo_full_name}`, but could not read its contents from GitHub."
        )
        structured["limitations"] = [
            "Check the connected GitHub account's repository permissions and try again."
        ]

    return {
        "answer": ai_service._format_structured_answer(structured),
        "structured": structured,
        "sources": sources,
    }


def _has_code_preview_signal(query: str) -> bool:
    lowered = str(query or "").lower()
    signals = (
        "show code",
        "code snippet",
        "implementation",
        "function",
        "method",
        "class",
        "generate code",
        "write code",
        "new function",
        "new file",
    )
    return any(signal in lowered for signal in signals)


def _is_text_file_path(file_path: str) -> bool:
    normalized = str(file_path or "").strip().replace("\\", "/")
    if not normalized:
        return False

    filename = normalized.split("/")[-1].lower()
    if filename in {"dockerfile", "makefile", "jenkinsfile", "procfile"}:
        return True
    if "." not in filename:
        return False
    extension = "." + filename.split(".")[-1]
    return extension in _TEXT_FILE_EXTENSIONS


def _find_candidate_file_paths(
    db: Session,
    repo_id: str,
    query_terms: list[str],
    symbol_hints: list[str] | None = None,
    limit: int = 4,
) -> list[str]:
    if not query_terms:
        return []

    predicates: list[str] = []
    params: dict[str, Any] = {"repo_id": repo_id, "limit": max(12, limit * 4)}
    for idx, term in enumerate(query_terms[:10]):
        key = f"path_term_{idx}"
        predicates.append(f"LOWER(fm.file_path) LIKE :{key}")
        params[key] = f"%{term.lower()}%"

    if not predicates:
        return []

    rows = db.execute(
        text(
            f"""
            SELECT fm.file_path, COUNT(*) AS reference_count
            FROM file_mappings fm
            WHERE fm.repo_id = :repo_id
              AND ({' OR '.join(predicates)})
            GROUP BY fm.file_path
            ORDER BY reference_count DESC
            LIMIT :limit
            """
        ),
        params,
    ).mappings().all()

    symbol_hints = [str(item or "").lower() for item in (symbol_hints or []) if str(item or "").strip()]
    scored: list[tuple[int, int, str]] = []
    lowered_terms = [term.lower() for term in query_terms]
    for row in rows:
        file_path = str(row.get("file_path") or "").strip()
        if not file_path or not _is_text_file_path(file_path):
            continue
        lowered_path = file_path.lower()
        base_name = lowered_path.split("/")[-1]
        base_stem = base_name.rsplit(".", 1)[0] if "." in base_name else base_name
        score = 0
        for symbol in symbol_hints:
            if symbol == base_stem:
                score += 220
            elif symbol == base_name:
                score += 200
            elif symbol in base_stem:
                score += 145
            elif symbol in lowered_path:
                score += 90
            elif base_stem in symbol and len(base_stem) > 5:
                score += 60
        for term in lowered_terms:
            if term == lowered_path or term == base_name:
                score += 16
            elif term == base_stem:
                score += 14
            elif base_name.startswith(term) or base_name.endswith(term):
                score += 10
            elif term in base_name:
                score += 8
            elif term in lowered_path:
                score += 4
        if any("test" in hint for hint in symbol_hints + lowered_terms):
            if "/test/" in lowered_path or "test" in base_name:
                score += 24
        score += min(int(row.get("reference_count") or 0), 12)
        scored.append((score, int(row.get("reference_count") or 0), file_path))

    ranked = sorted(scored, key=lambda item: (item[0], item[1]), reverse=True)
    return [path for _, _, path in ranked[:limit]]


def _rank_tree_paths_for_query(
    tree_paths: list[str],
    query_terms: list[str],
    symbol_hints: list[str] | None = None,
    limit: int = 8,
) -> list[str]:
    if not tree_paths:
        return []

    lowered_terms = [str(term or "").lower() for term in query_terms if str(term or "").strip()]
    symbol_hints = [str(item or "").lower() for item in (symbol_hints or []) if str(item or "").strip()]
    if not lowered_terms and not symbol_hints:
        return []

    scored: list[tuple[int, int, str]] = []
    for path in tree_paths:
        normalized = str(path or "").strip()
        if not normalized or not _is_text_file_path(normalized):
            continue
        lowered_path = normalized.lower()
        base_name = lowered_path.split("/")[-1]
        stem = base_name.rsplit(".", 1)[0] if "." in base_name else base_name

        score = 0
        for symbol in symbol_hints:
            if symbol == stem:
                score += 260
            elif symbol == base_name:
                score += 220
            elif symbol in stem:
                score += 175
            elif symbol in lowered_path:
                score += 105
            elif stem in symbol and len(stem) > 5:
                score += 70
        for term in lowered_terms:
            if term == lowered_path:
                score += 40
            if term == base_name or term == stem:
                score += 28
            if base_name.startswith(term) or base_name.endswith(term):
                score += 16
            if term in stem:
                score += 14
            elif term in base_name:
                score += 10
            elif term in lowered_path:
                score += 5
        if any("test" in hint for hint in symbol_hints + lowered_terms):
            if "/test/" in lowered_path or "test" in base_name:
                score += 28

        if score <= 0:
            continue
        scored.append((score, len(normalized), normalized))

    ranked = sorted(scored, key=lambda item: (item[0], -item[1]), reverse=True)
    return [path for _, _, path in ranked[:limit]]


def _merge_sources(
    primary: list[dict[str, Any]],
    secondary: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()

    for group in (primary, secondary):
        for source in group:
            files = source.get("files") if isinstance(source.get("files"), list) else []
            primary_path = ""
            if files and isinstance(files[0], dict):
                primary_path = str(files[0].get("file_path") or "").strip()
            key = str(source.get("entry_id") or "").strip() or f"path::{primary_path}"
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(source)
            if len(merged) >= limit:
                return merged

    return merged


def _build_lexical_term_fragments(terms: list[str]) -> tuple[str, str, dict[str, str]]:
    if not terms:
        return "FALSE", "0", {}

    predicates: list[str] = []
    rank_signals: list[str] = []
    params: dict[str, str] = {}

    for idx, term in enumerate(terms):
        key = f"term_{idx}"
        params[key] = f"%{term}%"
        predicates.extend(
            [
                f"k.summary ILIKE :{key}",
                f"k.intent ILIKE :{key}",
                f"coalesce(pr.title, '') ILIKE :{key}",
                f"coalesce(pr.body, '') ILIKE :{key}",
                f"coalesce(fm.file_path, '') ILIKE :{key}",
            ]
        )
        rank_signals.append(f"CASE WHEN coalesce(fm.file_path, '') ILIKE :{key} THEN 4 ELSE 0 END")
        rank_signals.append(
            "CASE WHEN ("
            f"k.summary ILIKE :{key} OR "
            f"k.intent ILIKE :{key} OR "
            f"coalesce(pr.title, '') ILIKE :{key} OR "
            f"coalesce(pr.body, '') ILIKE :{key}"
            ") THEN 1 ELSE 0 END"
        )

    return " OR ".join(predicates), " + ".join(rank_signals), params


def _merge_entry_rows(
    primary: list[dict[str, Any]],
    secondary: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()

    for group in (primary, secondary):
        for row in group:
            row_id = row.get("id")
            if row_id is None:
                continue
            key = str(row_id)
            if key in seen:
                continue
            seen.add(key)
            merged.append(dict(row))
            if len(merged) >= limit:
                return merged

    return merged


def _fetch_full_text_entries(db: Session, payload: ChatQuery, limit: int) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    try:
        entries = db.execute(
            text(
                """
                SELECT
                    k.id,
                    k.summary,
                    k.intent,
                    k.tags,
                    pr.github_pr_number,
                    pr.title AS pr_title,
                    pr.url AS pr_url,
                    MAX(pr.created_at) AS pr_created_at,
                    MAX(pr.updated_at) AS pr_updated_at,
                    MAX(pr.merged_at) AS pr_merged_at,
                    MAX(ts_rank(
                        k.search_document,
                        websearch_to_tsquery('english', :query)
                    )) AS rank,
                    MAX(COALESCE(pr.updated_at, k.updated_at)) AS sort_ts
                FROM knowledge_entries k
                LEFT JOIN pull_requests pr ON pr.id = k.pr_id
                LEFT JOIN file_mappings fm ON fm.knowledge_entry_id = k.id
                WHERE k.repo_id = :repo_id
                  AND (CAST(:as_of AS timestamptz) IS NULL
                       OR COALESCE(pr.merged_at, pr.created_at, k.created_at) <= CAST(:as_of AS timestamptz))
                  AND (
                    k.search_document @@ websearch_to_tsquery('english', :query)
                    OR to_tsvector(
                        'english',
                        coalesce(pr.title, '') || ' ' || coalesce(pr.body, '')
                    ) @@ websearch_to_tsquery('english', :query)
                    OR coalesce(fm.file_path, '') ILIKE :query_file_hint
                  )
                GROUP BY
                    k.id,
                    k.summary,
                    k.intent,
                    k.tags,
                    pr.github_pr_number,
                    pr.title,
                    pr.url
                ORDER BY rank DESC, sort_ts DESC
                LIMIT :limit
                """
            ),
            {
                "repo_id": payload.repo_id, "as_of": as_of_bound(payload.as_of),
                "query": payload.query.strip(),
                "query_file_hint": f"%{payload.query.strip()}%",
                "limit": limit,
            },
        ).mappings().all()
    except Exception:
        db.rollback()
        logger.exception("Full-text retrieval failed; falling back to lexical retrieval")

    return [dict(row) for row in entries]


def _fetch_lexical_entries(
    db: Session,
    payload: ChatQuery,
    query_terms: list[str],
    limit: int,
) -> list[dict[str, Any]]:
    term_predicates, rank_formula, term_params = _build_lexical_term_fragments(query_terms)
    ilike_query = f"%{payload.query.strip()}%"
    entries: list[dict[str, Any]] = []

    try:
        entries = db.execute(
            text(
                f"""
                SELECT
                    k.id,
                    k.summary,
                    k.intent,
                    k.tags,
                    pr.github_pr_number,
                    pr.title AS pr_title,
                    pr.url AS pr_url,
                    MAX(pr.created_at) AS pr_created_at,
                    MAX(pr.updated_at) AS pr_updated_at,
                    MAX(pr.merged_at) AS pr_merged_at,
                    MAX({rank_formula}) AS rank,
                    MAX(COALESCE(pr.updated_at, k.updated_at)) AS sort_ts
                FROM knowledge_entries k
                LEFT JOIN pull_requests pr ON pr.id = k.pr_id
                LEFT JOIN file_mappings fm ON fm.knowledge_entry_id = k.id
                WHERE k.repo_id = :repo_id
                  AND (CAST(:as_of AS timestamptz) IS NULL
                       OR COALESCE(pr.merged_at, pr.created_at, k.created_at) <= CAST(:as_of AS timestamptz))
                  AND (
                    k.summary ILIKE :ilike_query
                    OR k.intent ILIKE :ilike_query
                    OR coalesce(pr.title, '') ILIKE :ilike_query
                    OR coalesce(pr.body, '') ILIKE :ilike_query
                    OR coalesce(fm.file_path, '') ILIKE :ilike_query
                    OR ({term_predicates})
                  )
                GROUP BY
                    k.id,
                    k.summary,
                    k.intent,
                    k.tags,
                    pr.github_pr_number,
                    pr.title,
                    pr.url
                ORDER BY rank DESC, sort_ts DESC
                LIMIT :limit
                """
            ),
            {"repo_id": payload.repo_id, "as_of": as_of_bound(payload.as_of), "ilike_query": ilike_query, "limit": limit, **term_params},
        ).mappings().all()
    except Exception:
        db.rollback()
        logger.exception("Lexical retrieval failed; falling back to recency retrieval")

    return [dict(row) for row in entries]


def _fetch_recency_entries(db: Session, payload: ChatQuery, limit: int) -> list[dict[str, Any]]:
    try:
        rows = db.execute(
            text(
                """
                SELECT
                    k.id,
                    k.summary,
                    k.intent,
                    k.tags,
                    pr.github_pr_number,
                    pr.title AS pr_title,
                    pr.url AS pr_url,
                    pr.created_at AS pr_created_at,
                    pr.updated_at AS pr_updated_at,
                    pr.merged_at AS pr_merged_at,
                    0 AS rank
                FROM knowledge_entries k
                LEFT JOIN pull_requests pr ON pr.id = k.pr_id
                WHERE k.repo_id = :repo_id
                  AND (CAST(:as_of AS timestamptz) IS NULL
                       OR COALESCE(pr.merged_at, pr.created_at, k.created_at) <= CAST(:as_of AS timestamptz))
                ORDER BY COALESCE(pr.merged_at, pr.created_at, k.created_at) DESC
                LIMIT :limit
                """
            ),
            {"repo_id": payload.repo_id, "as_of": as_of_bound(payload.as_of), "limit": limit},
        ).mappings().all()
        return [dict(row) for row in rows]
    except Exception:
        db.rollback()
        logger.exception("Recency retrieval failed")
        return []


def _fetch_entries_by_ids(db: Session, repo_id: str, entry_ids: list[str], as_of: str | None = None) -> list[dict[str, Any]]:
    if not entry_ids:
        return []
    rows = db.execute(
        text(
            """
            SELECT
                k.id,
                k.summary,
                k.intent,
                k.tags,
                pr.github_pr_number,
                pr.title AS pr_title,
                pr.url AS pr_url,
                pr.created_at AS pr_created_at,
                pr.updated_at AS pr_updated_at,
                pr.merged_at AS pr_merged_at,
                0 AS rank
            FROM knowledge_entries k
            LEFT JOIN pull_requests pr ON pr.id = k.pr_id
            WHERE k.repo_id = :repo_id
              AND k.id = ANY(CAST(:entry_ids AS uuid[]))
              AND (CAST(:as_of AS timestamptz) IS NULL
                       OR COALESCE(pr.merged_at, pr.created_at, k.created_at) <= CAST(:as_of AS timestamptz))
            """
        ),
        {"repo_id": repo_id, "entry_ids": entry_ids, "as_of": as_of_bound(as_of)},
    ).mappings().all()
    return [dict(row) for row in rows]


def as_of_bound(as_of: str | None) -> str | None:
    """End of the given day in UTC, as an ISO timestamp (None when not time-travelling)."""
    return f"{as_of}T23:59:59+00:00" if as_of else None


def _fetch_candidate_entries(db: Session, payload: ChatQuery, strategy: str = "hybrid") -> list[dict]:
    """Retrieve knowledge entries for a query.

    ``hybrid`` fuses full-text, lexical and semantic (embedding) rankings with
    Reciprocal Rank Fusion, then tops up with recent entries. The single-signal
    strategies exist for the evaluation harness.
    """
    target_limit = max(payload.limit, 8)
    query_terms = _extract_search_terms(payload.query, limit=10)
    prefer_lexical_first = _has_file_path_signal(payload.query)

    fulltext_entries = (
        _fetch_full_text_entries(db, payload, limit=target_limit * 2)
        if strategy in {"fulltext", "hybrid"}
        else []
    )
    lexical_entries = (
        _fetch_lexical_entries(db, payload, query_terms, limit=target_limit * 2)
        if strategy in {"lexical", "hybrid"}
        else []
    )
    semantic_hits = (
        semantic_search(db, payload.repo_id, payload.query, limit=target_limit * 2)
        if strategy in {"semantic", "hybrid"}
        else []
    )
    # Drop weak semantic matches so unrelated entries do not crowd out real evidence.
    semantic_ids = [entry_id for entry_id, score in semantic_hits if score >= 0.35 or strategy == "semantic"]

    if strategy == "fulltext":
        return [dict(row) for row in fulltext_entries[:target_limit]]
    if strategy == "lexical":
        return [dict(row) for row in lexical_entries[:target_limit]]

    rows_by_id: dict[str, dict[str, Any]] = {}
    for row in [*fulltext_entries, *lexical_entries]:
        rows_by_id.setdefault(str(row["id"]), dict(row))
    missing = [entry_id for entry_id in semantic_ids if entry_id not in rows_by_id]
    for row in _fetch_entries_by_ids(db, payload.repo_id, missing, payload.as_of):
        rows_by_id[str(row["id"])] = row
    if payload.as_of:
        semantic_ids = [entry_id for entry_id in semantic_ids if entry_id in rows_by_id]
    semantic_scores = dict(semantic_hits)

    if strategy == "semantic":
        ordered = [rows_by_id[entry_id] for entry_id in semantic_ids if entry_id in rows_by_id]
        for row in ordered:
            row["rank"] = round(float(semantic_scores.get(str(row["id"]), 0.0)), 4)
        return ordered[:target_limit]

    lexical_ranking = [str(row["id"]) for row in lexical_entries]
    fulltext_ranking = [str(row["id"]) for row in fulltext_entries]
    rankings = [lexical_ranking, fulltext_ranking] if prefer_lexical_first else [fulltext_ranking, lexical_ranking]
    if prefer_lexical_first:
        # Explicit file-path questions trust exact matches more than meaning.
        rankings.append(lexical_ranking)
    rankings.append(semantic_ids)
    fused = reciprocal_rank_fusion(rankings)

    merged: list[dict[str, Any]] = []
    for entry_id, fused_score in fused:
        row = rows_by_id.get(entry_id)
        if not row:
            continue
        row = dict(row)
        row["rank"] = round(fused_score * 100, 4)
        if entry_id in semantic_scores:
            row["semantic_score"] = round(float(semantic_scores[entry_id]), 4)
        merged.append(row)
        if len(merged) >= target_limit:
            return merged

    recency_entries = _fetch_recency_entries(db, payload, limit=target_limit)
    return _merge_entry_rows(merged, recency_entries, limit=target_limit)


def _fetch_repo_overview_entries(db: Session, repo_id: str, limit: int = 20, as_of: str | None = None) -> list[dict]:
    try:
        return db.execute(
            text(
                """
                SELECT
                    k.id,
                    k.summary,
                    k.intent,
                    k.tags,
                    pr.github_pr_number,
                    pr.title AS pr_title,
                    pr.url AS pr_url,
                    pr.created_at AS pr_created_at,
                    pr.updated_at AS pr_updated_at,
                    pr.merged_at AS pr_merged_at,
                    0 AS rank
                FROM knowledge_entries k
                LEFT JOIN pull_requests pr ON pr.id = k.pr_id
                WHERE k.repo_id = :repo_id
                  AND (CAST(:as_of AS timestamptz) IS NULL
                       OR COALESCE(pr.merged_at, pr.created_at, k.created_at) <= CAST(:as_of AS timestamptz))
                ORDER BY COALESCE(pr.merged_at, pr.updated_at, k.updated_at) DESC
                LIMIT :limit
                """
            ),
            {"repo_id": repo_id, "limit": max(limit, 12), "as_of": as_of_bound(as_of)},
        ).mappings().all()
    except Exception:
        db.rollback()  # an aborted transaction would make every later query in this request fail
        logger.exception("Repo overview retrieval failed")
        return []


def _build_sources_from_pr_metadata(
    db: Session,
    repo_id: str,
    query: str,
    limit: int,
) -> list[dict[str, Any]]:
    query_text = str(query or "").strip()
    ilike_query = f"%{query_text}%"
    try:
        rows = db.execute(
            text(
                """
                SELECT
                    id,
                    github_pr_number,
                    title,
                    body,
                    url,
                    author_login,
                    state,
                    created_at,
                    updated_at,
                    merged_at,
                    CASE
                        WHEN :query_text <> ''
                             AND (
                                 COALESCE(title, '') ILIKE :ilike_query
                                 OR COALESCE(body, '') ILIKE :ilike_query
                             )
                        THEN 1
                        ELSE 0
                    END AS match_score
                FROM pull_requests
                WHERE repo_id = :repo_id
                ORDER BY match_score DESC, COALESCE(merged_at, updated_at, created_at) DESC
                LIMIT :limit
                """
            ),
            {
                "repo_id": repo_id,
                "query_text": query_text,
                "ilike_query": ilike_query,
                "limit": max(limit, 8),
            },
        ).mappings().all()
    except Exception:
        db.rollback()  # an aborted transaction would make every later query in this request fail
        logger.exception("PR metadata fallback retrieval failed")
        return []

    fallback_sources: list[dict[str, Any]] = []
    for row in rows:
        commit_rows = db.execute(
            text(
                """
                SELECT message
                FROM commits
                WHERE pr_id = :pr_id
                ORDER BY committed_at DESC NULLS LAST
                LIMIT 3
                """
            ),
            {"pr_id": row.get("id")},
        ).mappings().all()
        commit_messages = [
            str(item.get("message") or "").strip()
            for item in commit_rows
            if str(item.get("message") or "").strip()
        ]

        title = str(row.get("title") or "Untitled pull request").strip()
        body = str(row.get("body") or "").strip()
        pr_number = row.get("github_pr_number")
        summary = body[:700] if body else ""
        if not summary and commit_messages:
            summary = "Commit highlights: " + " | ".join(commit_messages[:2])[:680]
        if not summary:
            summary = f"PR #{pr_number or '?'} ({title}) is available with limited discussion text."

        intent = body[:420] if body else ""
        if not intent and commit_messages:
            intent = f"Intent inferred from commits: {commit_messages[0][:360]}"
        if not intent:
            intent = f"PR #{pr_number or '?'} focuses on {title.lower()}."

        fallback_sources.append(
            {
                "entry_id": f"pr-metadata-{pr_number or row.get('id')}",
                "pr_number": pr_number,
                "pr_title": title,
                "pr_url": row.get("url"),
                "pr_created_at": row.get("created_at"),
                "pr_updated_at": row.get("updated_at"),
                "pr_merged_at": row.get("merged_at"),
                "summary": summary,
                "intent": intent,
                "files": [],
                "rank": float(row.get("match_score") or 0),
            }
        )

    return fallback_sources


def _build_live_file_sources(
    db: Session,
    repo_id: str,
    query: str,
    current_user: UserContext,
    repo_meta: dict[str, Any],
    max_files: int = 2,
    existing_sources: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    query_terms = _extract_search_terms(query, limit=10)
    symbol_hints = _extract_symbol_hints(query, limit=8)
    preview_signal = _has_file_path_signal(query) or _has_code_preview_signal(query)
    if not preview_signal:
        return []
    existing_sources = existing_sources if isinstance(existing_sources, list) else []

    candidate_paths = (
        _find_candidate_file_paths(
            db,
            repo_id,
            query_terms,
            symbol_hints=symbol_hints,
            limit=max_files * 3,
        )
        if query_terms
        else []
    )
    for source in existing_sources[:8]:
        files = source.get("files") if isinstance(source.get("files"), list) else []
        for file_info in files[:4]:
            if not isinstance(file_info, dict):
                continue
            file_path = str(file_info.get("file_path") or "").strip()
            if file_path:
                candidate_paths.append(file_path)

    try:
        user_id = require_user_id(db, current_user.sub)
        gh_account = require_github_account(db, user_id)
        token = decrypt_token(gh_account["access_token_encrypted"])
        github = GitHubService(token)
    except Exception:
        logger.warning("Unable to initialize GitHub client for live file context", exc_info=True)
        return []

    repo_full_name = str(repo_meta.get("full_name") or "").strip()
    default_branch = str(repo_meta.get("default_branch") or "").strip()
    if not repo_full_name:
        return []

    branch_candidates: list[str] = []
    if default_branch:
        branch_candidates.append(default_branch)
    try:
        live_repo = github.get_repository(repo_full_name)
        live_default_branch = str(live_repo.get("default_branch") or "").strip()
        if live_default_branch:
            branch_candidates.append(live_default_branch)
    except Exception:
        logger.warning("Unable to resolve live default branch for repo %s", repo_full_name, exc_info=True)
    branch_candidates.extend(["main", "master"])
    branch_candidates = [branch for branch in dict.fromkeys(branch_candidates) if branch]
    active_branch = branch_candidates[0] if branch_candidates else "main"

    try:
        tree_paths: list[str] = []
        for branch_name in branch_candidates:
            try:
                tree_rows = github.list_repository_tree(repo_full_name, branch=branch_name, max_entries=10000)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
            if not tree_rows:
                continue
            active_branch = branch_name
            tree_paths = [str(item.get("path") or "").strip() for item in tree_rows if isinstance(item, dict)]
            if tree_paths:
                break
        tree_ranked = _rank_tree_paths_for_query(
            tree_paths,
            query_terms,
            symbol_hints=symbol_hints,
            limit=max(max_files * 6, 12),
        )
        if tree_ranked:
            candidate_paths.extend(tree_ranked)
    except Exception:
        logger.warning("Unable to rank branch tree paths for live file context", exc_info=True)

    if symbol_hints:
        symbol_queries = sorted(
            {hint for hint in symbol_hints if len(hint) >= 5},
            key=len,
            reverse=True,
        )[:2]
        for symbol_query in symbol_queries:
            try:
                candidate_paths.extend(github.search_code_paths(repo_full_name, symbol_query, per_page=12))
            except Exception:
                logger.warning("Unable to search repository paths for symbol %s", symbol_query, exc_info=True)

    # Re-rank globally so symbol matches dominate generic directory matches.
    unique_paths = [path for path in dict.fromkeys(candidate_paths) if _is_text_file_path(path)]
    reranked: list[tuple[int, int, str]] = []
    lowered_terms = [term.lower() for term in query_terms]
    for path in unique_paths:
        lowered_path = path.lower()
        base_name = lowered_path.split("/")[-1]
        stem = base_name.rsplit(".", 1)[0] if "." in base_name else base_name
        score = 0
        for symbol in symbol_hints:
            if symbol == stem:
                score += 320
            elif symbol == base_name:
                score += 260
            elif symbol in stem:
                score += 205
            elif symbol in lowered_path:
                score += 120
        for term in lowered_terms:
            if term == stem:
                score += 30
            elif term in base_name:
                score += 12
            elif term in lowered_path:
                score += 5
        if any("test" in hint for hint in symbol_hints + lowered_terms):
            if "/test/" in lowered_path or "test" in base_name:
                score += 30
        reranked.append((score, -len(path), path))
    candidate_paths = [item[2] for item in sorted(reranked, key=lambda row: (row[0], row[1]), reverse=True)]

    if not candidate_paths:
        try:
            tree_rows = []
            for branch_name in branch_candidates:
                try:
                    tree_rows = github.list_repository_tree(repo_full_name, branch=branch_name, max_entries=10000)
                except HTTPException as exc:
                    if exc.status_code == 404:
                        continue
                    raise
                if tree_rows:
                    active_branch = branch_name
                    break
            candidate_paths = [
                str(item.get("path") or "").strip()
                for item in tree_rows
                if isinstance(item, dict) and _is_text_file_path(str(item.get("path") or ""))
            ][: max(max_files * 4, 8)]
        except Exception:
            logger.warning("Unable to fetch generic branch tree fallback for live file context", exc_info=True)
            candidate_paths = []

    if not candidate_paths:
        return []

    live_sources: list[dict[str, Any]] = []
    for file_path in candidate_paths:
        content = ""
        content_branch = active_branch
        for branch_name in dict.fromkeys([active_branch, *branch_candidates]):
            try:
                branch_content = github.get_file_content(repo_full_name, file_path, ref=branch_name, max_chars=14000)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                logger.warning("Unable to fetch live file content for %s from %s", file_path, branch_name, exc_info=True)
                continue
            except Exception:
                logger.warning("Unable to fetch live file content for %s from %s", file_path, branch_name, exc_info=True)
                continue
            if str(branch_content or "").strip():
                content = branch_content
                content_branch = branch_name
                break

        normalized_content = str(content or "").strip()
        if not normalized_content:
            continue

        # Keep the excerpt bounded; AI service will compact again before prompt assembly.
        excerpt = normalized_content[:4200]
        excerpt_lines = excerpt.count("\n") + 1
        live_sources.append(
            {
                "entry_id": f"live-file::{file_path}",
                "pr_number": None,
                "pr_title": f"Live file snapshot: {file_path}",
                "pr_url": None,
                "summary": f"Current code excerpt from {file_path}:\n{excerpt}",
                "intent": (
                    f"Live code snapshot from {file_path} on branch {content_branch}. "
                    "Prefer this for code-level answers about this file."
                ),
                "file_excerpt": excerpt,
                "files": [
                    {
                        "knowledge_entry_id": None,
                        "file_path": file_path,
                        "start_line": 1,
                        "end_line": excerpt_lines,
                        "confidence": 1.0,
                    }
                ],
                "rank": 1000.0 - float(len(live_sources)),
            }
        )
        if len(live_sources) >= max_files:
            break

    return live_sources


def _infer_technologies(file_paths: list[str]) -> list[dict[str, Any]]:
    extension_map = {
        ".py": "Python",
        ".ts": "TypeScript",
        ".tsx": "TypeScript React",
        ".js": "JavaScript",
        ".jsx": "JavaScript React",
        ".java": "Java",
        ".kt": "Kotlin",
        ".go": "Go",
        ".rs": "Rust",
        ".cs": "C#",
        ".sql": "SQL",
        ".yml": "YAML",
        ".yaml": "YAML",
        ".json": "JSON",
        ".md": "Markdown",
        ".css": "CSS",
        ".scss": "SCSS",
        ".html": "HTML",
        ".sh": "Shell",
        ".dockerfile": "Docker",
    }
    counts: Counter[str] = Counter()
    for path in file_paths:
        lowered = path.lower()
        extension = ""
        if "." in lowered:
            extension = "." + lowered.split(".")[-1]
        if lowered.endswith("dockerfile"):
            extension = ".dockerfile"
        tech = extension_map.get(extension)
        if tech:
            counts[tech] += 1

    return [{"technology": tech, "file_count": count} for tech, count in counts.most_common(12)]


def _top_directories(file_paths: list[str]) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    for path in file_paths:
        normalized = path.replace("\\", "/").strip("/")
        if not normalized:
            continue
        root = normalized.split("/")[0]
        counts[root] += 1
    return [{"directory": directory, "file_count": count} for directory, count in counts.most_common(12)]


def _extract_tags(raw_tags: Any) -> list[str]:
    if raw_tags is None:
        return []

    if isinstance(raw_tags, (list, tuple, set)):
        return [str(item).strip() for item in raw_tags if str(item).strip()]

    if isinstance(raw_tags, dict):
        if "tags" in raw_tags:
            return _extract_tags(raw_tags.get("tags"))
        values: list[str] = []
        for value in raw_tags.values():
            values.extend(_extract_tags(value))
        return values

    if isinstance(raw_tags, str):
        text_value = raw_tags.strip()
        if not text_value:
            return []

        # JSON encoded array/object from legacy rows.
        if text_value.startswith("[") or text_value.startswith("{"):
            try:
                parsed = json.loads(text_value)
                return _extract_tags(parsed)
            except Exception:
                pass

        # PostgreSQL text[] literal format: {"tag-a","tag-b"}
        if text_value.startswith("{") and text_value.endswith("}"):
            inner = text_value[1:-1].strip()
            if not inner:
                return []
            return [segment.strip().strip('"') for segment in inner.split(",") if segment.strip()]

        return [text_value]

    text_value = str(raw_tags).strip()
    return [text_value] if text_value else []


def _contains_no_file_claim(text_value: str | None) -> bool:
    lowered = str(text_value or "").lower()
    phrases = (
        "no files were changed",
        "no files changed",
        "no file changes",
        "no file changes were listed",
        "no code changes",
    )
    return any(phrase in lowered for phrase in phrases)


def _code_intent_from_files(pr_title: str | None, pr_number: Any, files: list[dict[str, Any]]) -> str:
    paths = [
        str(item.get("file_path") or "").strip()
        for item in files
        if isinstance(item, dict) and str(item.get("file_path") or "").strip()
    ]
    if not paths:
        return ""
    return (
        f"PR #{pr_number or '?'} ({str(pr_title or 'Untitled PR').strip()}) touches {len(paths)} indexed files. "
        f"Representative files: {', '.join(paths[:3])}."
    )


def _build_repo_overview_context(
    db: Session,
    repo_id: str,
    current_user: UserContext,
    repo_meta: dict[str, Any],
    include_live_inventory: bool = True,
) -> dict[str, Any]:
    stats = db.execute(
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
    ).mappings().first() or {}

    recent_prs = db.execute(
        text(
            """
            SELECT github_pr_number, title, state, author_login, merged_at, created_at, updated_at
            FROM pull_requests
            WHERE repo_id = :repo_id
            ORDER BY COALESCE(merged_at, updated_at, created_at) DESC
            LIMIT 12
            """
        ),
        {"repo_id": repo_id},
    ).mappings().all()

    top_files = db.execute(
        text(
            """
            SELECT file_path, COUNT(*) AS change_count
            FROM file_mappings
            WHERE repo_id = :repo_id
            GROUP BY file_path
            ORDER BY change_count DESC
            LIMIT 120
            """
        ),
        {"repo_id": repo_id},
    ).mappings().all()

    tag_rows = db.execute(
        text(
            """
            SELECT tags
            FROM knowledge_entries
            WHERE repo_id = :repo_id
              AND tags IS NOT NULL
            ORDER BY updated_at DESC
            LIMIT 1200
            """
        ),
        {"repo_id": repo_id},
    ).mappings().all()
    tag_counts: Counter[str] = Counter()
    for row in tag_rows:
        for tag in _extract_tags(row.get("tags")):
            normalized_tag = " ".join(str(tag).split()).strip()
            if normalized_tag:
                tag_counts[normalized_tag] += 1
    top_tags = [
        {"tag": tag, "tag_count": count}
        for tag, count in tag_counts.most_common(20)
    ]

    monthly_activity = db.execute(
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

    contributors = db.execute(
        text(
            """
            SELECT author_login, COUNT(*) AS pr_count
            FROM pull_requests
            WHERE repo_id = :repo_id AND author_login IS NOT NULL
            GROUP BY author_login
            ORDER BY pr_count DESC
            LIMIT 12
            """
        ),
        {"repo_id": repo_id},
    ).mappings().all()

    file_paths = [str(row.get("file_path") or "") for row in top_files if row.get("file_path")]
    technologies = _infer_technologies(file_paths)

    context: dict[str, Any] = {
        "repository": {
            "id": repo_meta.get("id"),
            "full_name": repo_meta.get("full_name"),
            "default_branch": repo_meta.get("default_branch"),
            "is_private": repo_meta.get("is_private"),
            "synced_at": repo_meta.get("synced_at"),
        },
        "stats": {
            "total_prs": int(stats.get("total_prs") or 0),
            "merged_prs": int(stats.get("merged_prs") or 0),
            "contributors": int(stats.get("contributors") or 0),
            "first_pr_at": stats.get("first_pr_at"),
            "last_pr_at": stats.get("last_pr_at"),
        },
        "recent_prs": [dict(row) for row in recent_prs],
        "top_files": [dict(row) for row in top_files[:80]],
        "top_directories": _top_directories(file_paths),
        "top_tags": top_tags,
        "monthly_activity": [dict(row) for row in monthly_activity],
        "contributors": [dict(row) for row in contributors],
        "technologies": technologies,
    }

    if include_live_inventory:
        try:
            user_id = require_user_id(db, current_user.sub)
            gh_account = require_github_account(db, user_id)
            token = decrypt_token(gh_account["access_token_encrypted"])
            github = GitHubService(token)
            inventory = github.list_repository_tree(
                str(repo_meta.get("full_name")),
                branch=str(repo_meta.get("default_branch") or "main"),
                max_entries=2500,
            )
            inventory_paths = [str(item.get("path") or "") for item in inventory if item.get("path")]
            context["live_inventory"] = {
                "file_count": len(inventory_paths),
                "sample_files": inventory_paths[:300],
                "top_directories": _top_directories(inventory_paths),
                "technologies": _infer_technologies(inventory_paths),
            }
        except Exception:
            logger.warning("Unable to fetch live GitHub tree for repo overview", exc_info=True)
            context["live_inventory"] = None
    else:
        context["live_inventory"] = None

    return context


@router.get("/conversations")
def list_chat_conversations(
    repo_id: str = Query(...),
    limit: int = Query(20, ge=1, le=100),
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    assert_repo_access(db, repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    db.commit()
    conversations = list_conversations(db, user_id=user_id, repo_id=repo_id, limit=limit)
    audit_log(
        "chat.conversations.listed",
        auth0_sub=current_user.sub,
        repo_id=repo_id,
        count=len(conversations),
    )
    return {"conversations": conversations}


@router.delete("/conversations")
def clear_chat_conversations(
    repo_id: str = Query(...),
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Clear all of the signed-in user's chats in one repository."""
    assert_repo_access(db, repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    deleted = delete_repository_conversations(db, user_id=user_id, repo_id=repo_id)
    db.commit()
    audit_log("chat.conversations.cleared", auth0_sub=current_user.sub, repo_id=repo_id, count=deleted)
    return {"deleted": deleted}


@router.get("/conversations/{conversation_id}")
def chat_conversation_detail(
    conversation_id: str,
    limit: int = Query(200, ge=1, le=800),
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not is_uuid(conversation_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    user_id = _ensure_user_id(db, current_user)
    db.commit()
    payload = get_conversation_with_messages(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        limit=limit,
    )
    if not payload:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    repo_id = str((payload.get("conversation") or {}).get("repo_id") or "")
    if not repo_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation repository not found")
    assert_repo_access(db, repo_id, current_user.sub)

    audit_log(
        "chat.conversation.detail",
        auth0_sub=current_user.sub,
        repo_id=repo_id,
        conversation_id=conversation_id,
        message_count=len(payload.get("messages") or []),
    )
    return payload


@router.post("/query")
def chat_query(
    payload: ChatQuery,
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query_text = payload.query.strip()
    if not query_text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Query cannot be empty")

    mode = _resolve_mode(query_text, payload.mode)
    repo_meta = assert_repo_access(db, payload.repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    db.commit()

    conversation: dict[str, Any] | None = None
    user_message_id: str | None = None
    memory_context: dict[str, Any] | None = None
    try:
        conversation = ensure_chat_conversation(
            db,
            user_id=user_id,
            repo_id=payload.repo_id,
            conversation_id=payload.conversation_id,
            seed_query=query_text,
        )
        user_message = append_chat_message(
            db,
            conversation_id=str(conversation.get("id") or ""),
            user_id=user_id,
            repo_id=payload.repo_id,
            role="user",
            content=query_text,
            mode=mode,
        )
        user_message_id = str(user_message.get("id") or "")
        db.commit()
        memory_context = build_memory_context(
            db,
            user_id=user_id,
            repo_id=payload.repo_id,
            conversation=conversation,
            query=query_text,
            exclude_message_ids=[user_message_id] if user_message_id else None,
            recent_limit=12,
            relevant_limit=8,
            memory_limit=16,
        )
    except Exception:
        db.rollback()
        logger.warning("Chat memory context unavailable; continuing without persisted memory", exc_info=True)
        conversation = conversation or {
            # Never the client-supplied id: ownership was not verified, so nothing may be written to it.
            "id": None,
            "repo_id": payload.repo_id,
            "title": None,
            "status": "active",
            "message_count": 0,
            "last_message_at": None,
        }
        memory_context = None

    entries = (
        _fetch_repo_overview_entries(db, payload.repo_id, limit=max(payload.limit, 18), as_of=payload.as_of)
        if mode == "repo_overview"
        else _fetch_candidate_entries(db, payload)
    )

    repo_overview_context = None
    metadata_sources: list[dict[str, Any]] = []
    if mode == "repo_overview":
        repo_overview_context = _build_repo_overview_context(db, payload.repo_id, current_user, repo_meta)
    elif not entries:
        # If knowledge enrichment rows are absent, still provide repository metadata
        # so chat can answer from PR-level context instead of returning empty.
        repo_overview_context = _build_repo_overview_context(
            db,
            payload.repo_id,
            current_user,
            repo_meta,
            include_live_inventory=False,
        )
        metadata_sources = _build_sources_from_pr_metadata(db, payload.repo_id, query_text, payload.limit)

    entry_ids = [row["id"] for row in entries]
    files = []
    if entry_ids:
        files = db.execute(
            text(
                """
                SELECT knowledge_entry_id, file_path, start_line, end_line, confidence
                FROM (
                    SELECT
                        knowledge_entry_id,
                        file_path,
                        start_line,
                        end_line,
                        confidence,
                        ROW_NUMBER() OVER (
                            PARTITION BY knowledge_entry_id
                            ORDER BY confidence DESC, file_path ASC
                        ) AS row_no
                    FROM file_mappings
                    WHERE knowledge_entry_id = ANY(:entry_ids)
                ) ranked
                WHERE row_no <= 8
                ORDER BY knowledge_entry_id, row_no
                """
            ),
            {"entry_ids": entry_ids},
        ).mappings().all()

    files_by_entry: dict[str, list[dict]] = {}
    for file_mapping in files:
        key = str(file_mapping["knowledge_entry_id"])
        files_by_entry.setdefault(key, []).append(
            {k: str(v) if hasattr(v, "hex") else v for k, v in dict(file_mapping).items()}
        )

    sources = []
    for entry in entries:
        entry_id = str(entry["id"])
        entry_files = files_by_entry.get(entry_id, [])
        summary_text = str(entry["summary"] or "")
        intent_text = str(entry["intent"] or "")
        derived_code_intent = _code_intent_from_files(entry.get("pr_title"), entry.get("github_pr_number"), entry_files)
        if derived_code_intent:
            if _contains_no_file_claim(summary_text):
                summary_text = derived_code_intent
            if _contains_no_file_claim(intent_text) or not intent_text.strip():
                intent_text = derived_code_intent

        sources.append(
            {
                "entry_id": entry_id,
                "pr_number": entry["github_pr_number"],
                "pr_title": entry["pr_title"],
                "pr_url": entry["pr_url"],
                "pr_created_at": entry.get("pr_created_at"),
                "pr_updated_at": entry.get("pr_updated_at"),
                "pr_merged_at": entry.get("pr_merged_at"),
                "summary": summary_text,
                "intent": intent_text,
                "files": entry_files,
                "rank": float(entry["rank"] or 0),
            }
        )

    if not sources and metadata_sources:
        sources = metadata_sources

    requested_file_path = _extract_requested_file_path(query_text)
    if requested_file_path:
        resolution = _resolve_requested_file(
            db,
            requested_file_path,
            current_user,
            repo_meta,
        )
        file_answer = _build_requested_file_answer(requested_file_path, resolution)
        sources = file_answer["sources"]
        ai_payload = {
            "answer": file_answer["answer"],
            "structured": file_answer["structured"],
        }
    else:
        live_file_sources = _build_live_file_sources(
            db,
            payload.repo_id,
            query_text,
            current_user,
            repo_meta,
            max_files=2,
            existing_sources=sources,
        )
        if live_file_sources:
            sources = _merge_sources(
                live_file_sources,
                sources,
                limit=max(12, max(payload.limit, 8) + len(live_file_sources)),
            )

        if not sources and not repo_overview_context:
            audit_log("chat.query.empty_context", auth0_sub=current_user.sub, repo_id=payload.repo_id, mode=mode)

        ai_service = AIService()
        ai_payload = ai_service.generate_chat_payload(query_text, sources, repo_overview_context, memory_context=memory_context)
    answer = str(ai_payload.get("answer") or "")
    answer_structured = ai_payload.get("structured")

    assistant_message_id: str | None = None
    if conversation and str(conversation.get("id") or "").strip():
        try:
            assistant_message = append_chat_message(
                db,
                conversation_id=str(conversation.get("id")),
                user_id=user_id,
                repo_id=payload.repo_id,
                role="assistant",
                content=answer,
                mode=mode,
                answer_structured=answer_structured if isinstance(answer_structured, dict) else None,
                sources=sources,
            )
            assistant_message_id = str(assistant_message.get("id") or "")

            memory_items = extract_turn_memory_items(
                query=query_text,
                answer=answer,
                structured=answer_structured if isinstance(answer_structured, dict) else None,
                sources=sources,
                repo_meta=repo_meta,
            )
            upsert_memory_items(
                db,
                user_id=user_id,
                repo_id=payload.repo_id,
                conversation_id=str(conversation.get("id")),
                source_message_id=assistant_message_id or user_message_id,
                memory_items=memory_items,
            )
            db.commit()
            refreshed_conversation = ensure_chat_conversation(
                db,
                user_id=user_id,
                repo_id=payload.repo_id,
                conversation_id=str(conversation.get("id")),
            )
            if refreshed_conversation:
                conversation = refreshed_conversation
        except Exception:
            db.rollback()
            logger.warning("Unable to persist assistant memory payload", exc_info=True)

    audit_log(
        "chat.query.completed",
        auth0_sub=current_user.sub,
        repo_id=payload.repo_id,
        source_count=len(sources),
        mode=mode,
        conversation_id=str((conversation or {}).get("id") or ""),
        memory_applied=bool(memory_context),
    )

    conversation_payload = None
    if conversation and str(conversation.get("id") or "").strip():
        conversation_payload = {
            "id": str(conversation.get("id")),
            "repo_id": str(conversation.get("repo_id") or payload.repo_id),
            "title": str(conversation.get("title") or "").strip() or "Conversation",
            "status": str(conversation.get("status") or "active"),
            "message_count": int(conversation.get("message_count") or 0),
            "last_message_at": conversation.get("last_message_at"),
        }

    return {
        "answer": answer,
        "answer_structured": answer_structured,
        "sources": sources,
        "context": sources,
        "mode": mode,
        "conversation_id": (conversation_payload or {}).get("id"),
        "conversation": conversation_payload,
        "memory_applied": bool(memory_context),
        "assistant_message_id": assistant_message_id,
    }


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _conversation_payload(conversation: dict[str, Any] | None, repo_id: str) -> dict[str, Any] | None:
    if not conversation or not str(conversation.get("id") or "").strip():
        return None
    return {
        "id": str(conversation.get("id")),
        "repo_id": str(conversation.get("repo_id") or repo_id),
        "title": str(conversation.get("title") or "").strip() or "Conversation",
        "status": str(conversation.get("status") or "active"),
        "message_count": int(conversation.get("message_count") or 0),
        "last_message_at": conversation.get("last_message_at"),
    }


class _StreamCancelled(Exception):
    """Raised inside the agent thread when the browser has gone away."""


def _cancellable_emit(outbox: "queue.Queue[tuple[str, dict[str, Any]] | None]", cancelled: threading.Event):
    """emit() for run_agent: stops the agent at its next event once the stream is cancelled."""

    def emit(name: str, data: dict[str, Any]) -> None:
        if cancelled.is_set():
            raise _StreamCancelled()
        outbox.put((name, data))

    return emit


@router.post("/stream")
def chat_stream(
    payload: ChatQuery,
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Agentic, streaming chat (Server-Sent Events).

    Events: ``meta`` (conversation), ``step`` (tool calls), ``note`` (working notes),
    ``token`` (answer text), ``legacy`` (full non-streamed answer when the agent is
    unavailable), ``done`` (sources + persisted ids), ``error``.
    """
    query_text = payload.query.strip()
    if not query_text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Query cannot be empty")
    repo_meta = assert_repo_access(db, payload.repo_id, current_user.sub)
    user_id = _ensure_user_id(db, current_user)
    db.commit()
    mode = _resolve_mode(query_text, payload.mode)

    def generate():
        session = SessionLocal()
        cancelled = threading.Event()
        thread: threading.Thread | None = None
        try:
            if not AIService()._can_use_gemini():
                legacy = chat_query(payload, current_user, session)
                yield _sse("legacy", legacy)
                yield _sse("done", {"conversation": legacy.get("conversation"), "sources": legacy.get("sources", [])})
                return

            conversation: dict[str, Any] | None = None
            memory_context: dict[str, Any] | None = None
            try:
                conversation = ensure_chat_conversation(
                    session,
                    user_id=user_id,
                    repo_id=payload.repo_id,
                    conversation_id=payload.conversation_id,
                    seed_query=query_text,
                )
                session.commit()
                memory_context = build_memory_context(
                    session,
                    user_id=user_id,
                    repo_id=payload.repo_id,
                    conversation=conversation,
                    query=query_text,
                    recent_limit=10,
                    relevant_limit=4,
                    memory_limit=12,
                )
            except Exception:
                session.rollback()
                logger.warning("Chat memory unavailable for streaming chat", exc_info=True)

            yield _sse("meta", {"conversation": _conversation_payload(conversation, payload.repo_id), "mode": mode, "as_of": payload.as_of})

            tools = RepoAgentTools(session, repo_meta, current_user, as_of=payload.as_of)
            history, memory_note = history_from_memory(memory_context)

            # The agent emits events synchronously from a worker thread; the generator
            # drains them as they arrive so tokens reach the browser immediately.
            outbox: "queue.Queue[tuple[str, dict[str, Any]] | None]" = queue.Queue()
            outcome: dict[str, Any] = {}

            def _worker() -> None:
                try:
                    outcome["result"] = run_agent(
                        query_text,
                        tools=tools,
                        history=history,
                        memory_note=memory_note,
                        emit=_cancellable_emit(outbox, cancelled),
                    )
                except AgentUnavailable as exc:
                    outcome["unavailable"] = str(exc)
                except _StreamCancelled:
                    outcome["cancelled"] = True
                except Exception as exc:  # pragma: no cover - defensive
                    logger.exception("Agent crashed")
                    outcome["crashed"] = str(exc)
                finally:
                    outbox.put(None)

            thread = threading.Thread(target=_worker, daemon=True)
            thread.start()
            while True:
                item = outbox.get()
                if item is None:
                    break
                yield _sse(item[0], item[1])
            thread.join(timeout=1)

            if "unavailable" in outcome or "crashed" in outcome:
                # Nothing was produced: answer with the original pipeline instead.
                fallback_payload = payload.model_copy(
                    update={"conversation_id": str((conversation or {}).get("id") or "") or payload.conversation_id}
                )
                legacy = chat_query(fallback_payload, current_user, session)
                yield _sse("legacy", legacy)
                yield _sse("done", {"conversation": legacy.get("conversation"), "sources": legacy.get("sources", [])})
                return

            result = outcome.get("result") or {"answer": "", "trace": []}
            answer = result["answer"] or "I couldn't find enough evidence to answer that."
            sources = sorted(tools.sources.values(), key=lambda item: float(item.get("rank") or 0), reverse=True)[:16]
            structured = {"format": "markdown", "summary": answer[:400], "trace": result["trace"], "as_of": payload.as_of}

            assistant_message_id = None
            if conversation and str(conversation.get("id") or "").strip():
                try:
                    append_chat_message(
                        session,
                        conversation_id=str(conversation["id"]),
                        user_id=user_id,
                        repo_id=payload.repo_id,
                        role="user",
                        content=query_text,
                        mode=mode,
                    )
                    assistant = append_chat_message(
                        session,
                        conversation_id=str(conversation["id"]),
                        user_id=user_id,
                        repo_id=payload.repo_id,
                        role="assistant",
                        content=answer,
                        mode=mode,
                        answer_structured=structured,
                        sources=sources,
                    )
                    assistant_message_id = str(assistant.get("id") or "")
                    upsert_memory_items(
                        session,
                        user_id=user_id,
                        repo_id=payload.repo_id,
                        conversation_id=str(conversation["id"]),
                        source_message_id=assistant_message_id,
                        memory_items=extract_turn_memory_items(
                            query=query_text, answer=answer, structured=None, sources=sources, repo_meta=repo_meta
                        ),
                    )
                    session.commit()
                    conversation = ensure_chat_conversation(
                        session, user_id=user_id, repo_id=payload.repo_id, conversation_id=str(conversation["id"])
                    ) or conversation
                except Exception:
                    session.rollback()
                    logger.warning("Unable to persist streamed chat turn", exc_info=True)

            audit_log(
                "chat.stream.completed",
                auth0_sub=current_user.sub,
                repo_id=payload.repo_id,
                tool_calls=len(result["trace"]),
                source_count=len(sources),
            )
            yield _sse(
                "done",
                {
                    "conversation": _conversation_payload(conversation, payload.repo_id),
                    "sources": sources,
                    "trace": result["trace"],
                    "answer": answer,
                    "assistant_message_id": assistant_message_id,
                },
            )
        except Exception:
            logger.exception("Streaming chat failed")
            yield _sse("error", {"message": "Something went wrong while answering. Please try again."})
        finally:
            # The browser may have disconnected mid-answer: stop the agent (no more Gemini calls)
            # and let it finish with the session before the session is closed under it.
            cancelled.set()
            if thread is not None and thread.is_alive():
                thread.join(timeout=30)
            session.close()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )



class FeedbackRequest(BaseModel):
    rating: int = Field(ge=-1, le=1)
    reason: str | None = Field(default=None, max_length=500)


@router.post("/messages/{message_id}/feedback")
def chat_message_feedback(
    message_id: str,
    payload: FeedbackRequest,
    current_user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Rate an assistant answer (1 helpful, -1 not helpful, 0 clears the rating)."""
    if not is_uuid(message_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    user_id = _ensure_user_id(db, current_user)
    message = db.execute(
        text(
            """
            SELECT id, repo_id FROM chat_messages
            WHERE id = CAST(:id AS uuid) AND user_id = :user_id AND role = 'assistant'
            """
        ),
        {"id": message_id, "user_id": user_id},
    ).mappings().first()
    if not message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    if payload.rating == 0:
        db.execute(
            text("DELETE FROM chat_feedback WHERE message_id = CAST(:id AS uuid) AND user_id = :user_id"),
            {"id": message_id, "user_id": user_id},
        )
    else:
        db.execute(
            text(
                """
                INSERT INTO chat_feedback (message_id, user_id, repo_id, rating, reason)
                VALUES (CAST(:id AS uuid), :user_id, :repo_id, :rating, :reason)
                ON CONFLICT (message_id, user_id)
                DO UPDATE SET rating = EXCLUDED.rating, reason = EXCLUDED.reason, updated_at = NOW()
                """
            ),
            {"id": message_id, "user_id": user_id, "repo_id": str(message["repo_id"]), "rating": payload.rating, "reason": payload.reason},
        )
    db.commit()
    audit_log("chat.feedback", auth0_sub=current_user.sub, message_id=message_id, rating=payload.rating)
    return {"status": "ok", "rating": payload.rating}
