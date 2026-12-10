import base64
import logging
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import requests
from fastapi import HTTPException, status
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.resilience import github_circuit_breaker
from app.core.settings import settings


logger = logging.getLogger(__name__)


class RetryableGitHubError(Exception):
    pass


def parse_github_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _response_excerpt(response: requests.Response, max_chars: int = 400) -> str:
    try:
        raw = str(response.text or "").strip()
    except Exception:
        return ""
    return " ".join(raw.split())[:max_chars]


GITHUB_RECONNECT_DETAIL = "Your GitHub connection has expired or was revoked. Reconnect GitHub in Settings."


def _upstream_status(code: int) -> int:
    """GitHub's 401 means our GitHub token is bad, not the user's KAVI session. Answer 409 so the app
    asks to reconnect GitHub instead of signing the user out (the client treats 401 as a lost session)."""
    return status.HTTP_409_CONFLICT if code == 401 else code


def _github_unavailable(retry_state: Any) -> None:
    """After the last retry, answer 503 with a plain message instead of tenacity's bare RetryError."""
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="GitHub is not responding. Try again in a minute.",
    ) from retry_state.outcome.exception()


class GitHubService:
    def __init__(self, token: str):
        self.token = token

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _handle_rate_limit(self, response: requests.Response, allow_wait: bool) -> bool:
        remaining = response.headers.get("X-RateLimit-Remaining")
        reset = response.headers.get("X-RateLimit-Reset")
        if response.status_code == 403 and remaining == "0" and reset:
            reset_at = int(reset)
            sleep_for = max(reset_at - int(time.time()), settings.RATE_LIMIT_SLEEP_SECONDS)
            if allow_wait:
                time.sleep(min(sleep_for, 60))
                return True
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="GitHub rate limit exceeded. Try again later.",
            )
        return False

    @retry(
        retry=retry_if_exception_type((requests.RequestException, RetryableGitHubError)),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        stop=stop_after_attempt(settings.OUTBOUND_RETRY_ATTEMPTS),
        retry_error_callback=_github_unavailable,
    )
    def _request(self, method: str, url: str, allow_wait: bool = False, **kwargs: Any) -> Any:
        github_circuit_breaker.before_request()
        try:
            response = requests.request(
                method,
                url,
                headers={**self._headers(), **kwargs.pop("headers", {})},
                timeout=settings.REQUEST_TIMEOUT_SECONDS,
                **kwargs,
            )
        except requests.RequestException:
            github_circuit_breaker.record_failure()
            raise

        if self._handle_rate_limit(response, allow_wait=allow_wait):
            raise RetryableGitHubError("Retrying after GitHub rate limit sleep")

        if response.status_code in {429, 500, 502, 503, 504}:
            github_circuit_breaker.record_failure()
            raise RetryableGitHubError(f"Retryable GitHub API error: {response.status_code}")

        if response.status_code >= 400:
            logger.warning(
                "GitHub API request failed",
                extra={
                    "status_code": response.status_code,
                    "url": url,
                    "response_excerpt": _response_excerpt(response),
                },
            )
            if response.status_code == 401:
                detail = GITHUB_RECONNECT_DETAIL
            elif response.status_code == 403:
                detail = "GitHub request forbidden"
            elif response.status_code == 404:
                detail = "GitHub resource not found"
            else:
                detail = "GitHub API request failed"
            raise HTTPException(
                status_code=_upstream_status(response.status_code),
                detail=detail,
            )

        github_circuit_breaker.record_success()
        return response.json()

    def _request_list_paginated(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        allow_wait: bool = True,
        per_page: int = 100,
        max_pages: int = 20,
    ) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        base_params = dict(params or {})

        for page in range(1, max_pages + 1):
            page_params = {**base_params, "page": page, "per_page": per_page}
            payload = self._request("GET", url, params=page_params, allow_wait=allow_wait)
            if not isinstance(payload, list):
                break
            rows = [item for item in payload if isinstance(item, dict)]
            merged.extend(rows)
            if len(payload) < per_page:
                break

        return merged

    def list_repositories(self, page: int = 1, per_page: int = 50) -> list[dict[str, Any]]:
        url = f"{settings.GITHUB_API_BASE}/user/repos"
        return self._request(
            "GET",
            url,
            params={
                "page": page,
                "per_page": per_page,
                "affiliation": "owner,collaborator,organization_member",
                "visibility": "all",
            },
        )

    def get_repository(self, full_name: str) -> dict[str, Any]:
        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}"
        return self._request("GET", url)

    def list_pull_requests_updated_since(
        self,
        full_name: str,
        since: datetime | None = None,
        *,
        per_page: int = 100,
        max_pages: int = 30,
    ) -> list[dict[str, Any]]:
        """List PRs newest-updated first, stopping once PRs are older than ``since``.

        This turns a full re-listing into an incremental one: a resync of an
        unchanged repository costs a single request.
        """
        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/pulls"
        collected: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            payload = self._request(
                "GET",
                url,
                params={
                    "state": "all",
                    "sort": "updated",
                    "direction": "desc",
                    "page": page,
                    "per_page": per_page,
                },
                allow_wait=True,
            )
            if not isinstance(payload, list):
                break
            reached_cursor = False
            for item in payload:
                if not isinstance(item, dict):
                    continue
                updated_at = parse_github_datetime(item.get("updated_at"))
                if since is not None and updated_at is not None and updated_at <= since:
                    reached_cursor = True
                    break
                collected.append(item)
            if reached_cursor or len(payload) < per_page:
                break
        return collected

    def commit_at(self, full_name: str, branch: str, until_iso: str) -> str | None:
        """SHA of the last commit on ``branch`` at or before ``until_iso``."""
        payload = self._request(
            "GET",
            f"{settings.GITHUB_API_BASE}/repos/{full_name}/commits",
            params={"sha": branch, "until": until_iso, "per_page": 1},
            allow_wait=True,
        )
        if isinstance(payload, list) and payload and isinstance(payload[0], dict):
            return payload[0].get("sha")
        return None

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        payload = self._request(
            "POST",
            f"{settings.GITHUB_API_BASE}/graphql",
            json={"query": query, "variables": variables},
            allow_wait=True,
        )
        if not isinstance(payload, dict):
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="GitHub GraphQL returned no data")
        if payload.get("errors") and not payload.get("data"):
            message = str((payload["errors"][0] or {}).get("message") or "GitHub GraphQL error")[:200]
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=message)
        return payload.get("data") or {}

    def get_blame(self, full_name: str, file_path: str, ref: str) -> dict[str, Any]:
        """Return blame ranges for a file, each mapped to its commit and first associated PR."""
        owner, _, name = full_name.partition("/")
        query = """
        query($owner: String!, $name: String!, $expression: String!, $path: String!) {
          repository(owner: $owner, name: $name) {
            object(expression: $expression) {
              ... on Commit {
                oid
                blame(path: $path) {
                  ranges {
                    startingLine
                    endingLine
                    age
                    commit {
                      oid
                      abbreviatedOid
                      messageHeadline
                      committedDate
                      author { name user { login } }
                      associatedPullRequests(first: 1) {
                        nodes { number title url mergedAt }
                      }
                    }
                  }
                }
              }
            }
          }
        }
        """
        data = self.graphql(query, {"owner": owner, "name": name, "expression": ref, "path": file_path})
        target = ((data.get("repository") or {}).get("object")) or {}
        blame = target.get("blame") or {}
        ranges = blame.get("ranges") if isinstance(blame.get("ranges"), list) else []
        return {"commit_oid": target.get("oid"), "ranges": ranges}

    def get_pull_request(self, full_name: str, number: int) -> dict[str, Any]:
        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/pulls/{number}"
        return self._request("GET", url, allow_wait=True)

    def list_pull_request_commits(self, full_name: str, number: int) -> list[dict[str, Any]]:
        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/pulls/{number}/commits"
        return self._request_list_paginated(url, allow_wait=True, per_page=100, max_pages=20)

    def list_pull_request_comments(self, full_name: str, number: int) -> list[dict[str, Any]]:
        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/issues/{number}/comments"
        return self._request_list_paginated(url, allow_wait=True, per_page=100, max_pages=20)

    def list_pull_request_reviews(self, full_name: str, number: int) -> list[dict[str, Any]]:
        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/pulls/{number}/reviews"
        return self._request_list_paginated(url, allow_wait=True, per_page=100, max_pages=20)

    def list_pull_request_files(self, full_name: str, number: int) -> list[dict[str, Any]]:
        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/pulls/{number}/files"
        return self._request_list_paginated(url, allow_wait=True, per_page=100, max_pages=20)

    def list_repository_tree(
        self,
        full_name: str,
        branch: str | None = None,
        max_entries: int = 5000,
    ) -> list[dict[str, Any]]:
        if not branch:
            repo = self.get_repository(full_name)
            branch = str(repo.get("default_branch") or "main")

        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/git/trees/{branch}"
        data = self._request("GET", url, params={"recursive": "1"}, allow_wait=True)
        tree = data.get("tree") if isinstance(data, dict) else []
        if not isinstance(tree, list):
            return []

        files: list[dict[str, Any]] = []
        for item in tree:
            if not isinstance(item, dict):
                continue
            if item.get("type") != "blob":
                continue
            files.append(
                {
                    "path": item.get("path"),
                    "size": item.get("size"),
                }
            )
            if len(files) >= max_entries:
                break
        return files

    def get_file_content(
        self,
        full_name: str,
        file_path: str,
        ref: str | None = None,
        max_chars: int = 12000,
    ) -> str:
        normalized_path = str(file_path or "").strip().replace("\\", "/")
        if not normalized_path:
            return ""

        url = f"{settings.GITHUB_API_BASE}/repos/{full_name}/contents/{quote(normalized_path, safe='/')}"
        params: dict[str, Any] = {}
        if ref:
            params["ref"] = ref

        payload = self._request("GET", url, params=params, allow_wait=True)
        if not isinstance(payload, dict):
            return ""
        if str(payload.get("type") or "").lower() != "file":
            return ""

        content = payload.get("content")
        encoding = str(payload.get("encoding") or "").lower()
        if not isinstance(content, str) or not content:
            return ""

        text_content = content
        if encoding == "base64":
            try:
                decoded = base64.b64decode(content, validate=False)
                text_content = decoded.decode("utf-8", errors="replace")
            except Exception:
                logger.warning("Unable to decode base64 content for %s in %s", normalized_path, full_name)
                return ""

        return text_content[: max(1, max_chars)]

    def search_code_paths(
        self,
        full_name: str,
        query: str,
        *,
        per_page: int = 20,
    ) -> list[str]:
        normalized_query = str(query or "").strip()
        if not normalized_query:
            return []

        url = f"{settings.GITHUB_API_BASE}/search/code"
        payload = self._request(
            "GET",
            url,
            params={
                "q": f"{normalized_query} repo:{full_name} in:path",
                "per_page": max(1, min(per_page, 100)),
            },
            allow_wait=True,
        )
        items = payload.get("items") if isinstance(payload, dict) else []
        if not isinstance(items, list):
            return []

        paths: list[str] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip()
            if not path or path in seen:
                continue
            seen.add(path)
            paths.append(path)
        return paths


@retry(
    retry=retry_if_exception_type((requests.RequestException, RetryableGitHubError)),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    stop=stop_after_attempt(settings.OUTBOUND_RETRY_ATTEMPTS),
    retry_error_callback=_github_unavailable,
)
def exchange_code_for_token(code: str, code_verifier: str) -> dict[str, Any]:
    github_circuit_breaker.before_request()
    try:
        response = requests.post(
            f"{settings.GITHUB_OAUTH_BASE}/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.GITHUB_CLIENT_ID,
                "client_secret": settings.GITHUB_CLIENT_SECRET,
                "code": code,
                "code_verifier": code_verifier,
                "redirect_uri": settings.GITHUB_OAUTH_REDIRECT_URI,
            },
            timeout=settings.REQUEST_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        github_circuit_breaker.record_failure()
        raise

    if response.status_code in {429, 500, 502, 503, 504}:
        github_circuit_breaker.record_failure()
        raise RetryableGitHubError(f"Retryable GitHub OAuth error: {response.status_code}")

    if response.status_code >= 400:
        logger.warning(
            "GitHub OAuth exchange failed",
            extra={
                "status_code": response.status_code,
                "response_excerpt": _response_excerpt(response),
            },
        )
        raise HTTPException(
            status_code=_upstream_status(response.status_code),
            detail="GitHub OAuth exchange failed",
        )

    github_circuit_breaker.record_success()
    return response.json()


@retry(
    retry=retry_if_exception_type((requests.RequestException, RetryableGitHubError)),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    stop=stop_after_attempt(settings.OUTBOUND_RETRY_ATTEMPTS),
    retry_error_callback=_github_unavailable,
)
def get_authenticated_user(token: str) -> dict[str, Any]:
    github_circuit_breaker.before_request()
    try:
        response = requests.get(
            f"{settings.GITHUB_API_BASE}/user",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=settings.REQUEST_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        github_circuit_breaker.record_failure()
        raise

    if response.status_code in {429, 500, 502, 503, 504}:
        github_circuit_breaker.record_failure()
        raise RetryableGitHubError(f"Retryable GitHub user fetch error: {response.status_code}")

    if response.status_code >= 400:
        logger.warning(
            "GitHub authenticated user lookup failed",
            extra={
                "status_code": response.status_code,
                "response_excerpt": _response_excerpt(response),
            },
        )
        raise HTTPException(
            status_code=_upstream_status(response.status_code),
            detail="GitHub user lookup failed",
        )

    github_circuit_breaker.record_success()
    return response.json()


def github_for_user(db: Any, current_user: Any) -> GitHubService:
    """GitHub client acting with the signed-in user's stored GitHub App token."""
    from app.core.access import require_github_account, require_user_id  # local: access imports this module lazily too
    from app.core.security import decrypt_token

    account = require_github_account(db, require_user_id(db, current_user.sub))
    return GitHubService(decrypt_token(account["access_token_encrypted"]))
