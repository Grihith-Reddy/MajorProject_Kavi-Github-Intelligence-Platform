"""Shared Gemini client: one place for the model chain, quota fallback, model discovery, the
generateContent call with its retries, and JSON extraction from model output. AIService (PR
summaries and the classic chat pipeline) builds on it; the agent, Guardian, promises and the
evaluation harness call its public methods."""

import json
import logging
import re
import time
from typing import Any

import requests
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.resilience import ai_circuit_breaker
from app.core.settings import settings

logger = logging.getLogger(__name__)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")
_UNICODE_QUOTE_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u00ab": '"',
        "\u00bb": '"',
    }
)


class RetryableAIError(Exception):
    pass


_model_exhausted_until: dict[str, float] = {}
QUOTA_COOLDOWN_SECONDS = 3600


def is_quota_exhausted(status_code: int, body_text: str) -> bool:
    lowered = (body_text or "").lower()
    return status_code == 429 and ("quota" in lowered or "resource_exhausted" in lowered or "rate limit" in lowered)


def mark_model_exhausted(model_name: str) -> None:
    _model_exhausted_until[model_name] = time.time() + QUOTA_COOLDOWN_SECONDS
    logger.warning("Gemini model '%s' is over its free-tier quota; using the next model for an hour.", model_name)


def gemini_model_chain(primary: str) -> list[str]:
    """Primary model first, then configured fallbacks, skipping models that recently hit their quota.

    Each Gemini model has its own free-tier quota, so falling back keeps KAVI working
    at no cost when one model's daily allowance runs out.
    """
    chain: list[str] = []
    for name in [primary, *str(settings.AI_FALLBACK_MODELS or "").split(",")]:
        cleaned = name.strip().removeprefix("models/")
        if cleaned and cleaned not in chain:
            chain.append(cleaned)
    now = time.time()
    return [name for name in chain if _model_exhausted_until.get(name, 0) <= now]


class GeminiClient:
    # Process-wide state shared by every client: a model found by discovery, and Gemini switched
    # off after an auth error.
    _gemini_disabled_reason: str | None = None
    _resolved_model_name: str | None = None
    _model_discovery_attempted = False

    def __init__(self) -> None:
        provider = settings.AI_PROVIDER.lower()
        self._gemini_enabled = provider == "gemini" and bool(settings.AI_API_KEY)

    def model_name(self) -> str:
        """The model to use first: the one discovery found, else the configured one."""
        return GeminiClient._resolved_model_name or self.normalize_model_name(settings.AI_MODEL)

    def extract_json_object(self, raw: str) -> dict[str, Any]:
        text = (raw or "").strip()
        if not text:
            raise ValueError("Empty response from Gemini")

        fenced = _JSON_FENCE_RE.search(text)
        if fenced:
            text = fenced.group(1).strip()
        candidates: list[str] = [text]
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            candidates.append(text[start : end + 1])
        candidates.extend(self._extract_balanced_json_candidates(text))

        seen: set[str] = set()
        parse_errors: list[Exception] = []
        for candidate in candidates:
            normalized = str(candidate or "").strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            try:
                return self._parse_json_candidate(normalized)
            except Exception as exc:
                parse_errors.append(exc)

        if parse_errors:
            raise parse_errors[-1]
        raise ValueError("Gemini response did not include JSON object")

    def _parse_json_candidate(self, text: str) -> dict[str, Any]:
        variants = [text]
        cleaned = text.lstrip("\ufeff").replace("\x00", "").strip()
        if cleaned != text:
            variants.append(cleaned)

        ascii_quotes = cleaned.translate(_UNICODE_QUOTE_TRANSLATION)
        if ascii_quotes and ascii_quotes not in variants:
            variants.append(ascii_quotes)

        no_trailing_commas = _TRAILING_COMMA_RE.sub(r"\1", ascii_quotes)
        if no_trailing_commas and no_trailing_commas not in variants:
            variants.append(no_trailing_commas)

        for variant in variants:
            try:
                parsed = json.loads(variant)
                if isinstance(parsed, dict):
                    return parsed
                if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    return parsed[0]
            except json.JSONDecodeError:
                continue

        # Bubble the last parse failure with a clear message.
        json.loads(variants[-1])
        raise ValueError("Gemini JSON response was not an object")

    def _extract_balanced_json_candidates(self, text: str) -> list[str]:
        candidates: list[str] = []
        in_string = False
        escape_next = False
        depth = 0
        start_idx: int | None = None

        for idx, ch in enumerate(text):
            if ch == '"' and not escape_next:
                in_string = not in_string

            if not in_string:
                if ch == "{":
                    if depth == 0:
                        start_idx = idx
                    depth += 1
                elif ch == "}" and depth > 0:
                    depth -= 1
                    if depth == 0 and start_idx is not None:
                        candidates.append(text[start_idx : idx + 1])
                        start_idx = None

            if ch == "\\" and not escape_next:
                escape_next = True
            else:
                escape_next = False

        return candidates

    def _response_text(self, response: requests.Response) -> str:
        try:
            return (response.text or "").strip()
        except Exception:
            return ""

    def _is_generation_config_compat_error(self, error_text: str) -> bool:
        lowered = str(error_text or "").lower()
        return (
            "responsemimetype" in lowered
            or "response mime type" in lowered
            or "responseschema" in lowered
            or "unknown field" in lowered
            or "invalid json payload" in lowered
        )

    @retry(
        retry=retry_if_exception_type((requests.RequestException, RetryableAIError)),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        stop=stop_after_attempt(settings.OUTBOUND_RETRY_ATTEMPTS),
    )
    def call_gemini(
        self,
        prompt: str,
        temperature: float,
        max_output_tokens: int,
        response_mime_type: str | None = None,
    ) -> str:
        if not settings.AI_API_KEY:
            raise RuntimeError("AI_API_KEY missing for Gemini call")

        ai_circuit_breaker.before_request()
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_output_tokens,
            },
        }
        if response_mime_type:
            body["generationConfig"]["responseMimeType"] = response_mime_type

        response = None
        model_name = ""
        for candidate in gemini_model_chain(GeminiClient._resolved_model_name or self.normalize_model_name(settings.AI_MODEL)):
            model_name = candidate
            try:
                response = requests.post(
                    self.generate_url(candidate),
                    headers=self.headers(),
                    json=body,
                    timeout=settings.REQUEST_TIMEOUT_SECONDS,
                )
            except requests.RequestException:
                ai_circuit_breaker.record_failure()
                raise
            if is_quota_exhausted(response.status_code, self._response_text(response)):
                mark_model_exhausted(candidate)
                continue
            break
        if response is None or is_quota_exhausted(response.status_code, self._response_text(response)):
            # Not retryable: every model is over quota until the cooldown ends.
            raise RuntimeError("All configured Gemini models are over their free-tier quota right now.")

        if response.status_code == 404:
            discovered_model = self.discover_supported_model()
            if discovered_model and discovered_model != model_name:
                logger.warning(
                    "Configured model '%s' not found. Switching Gemini model to '%s'.",
                    model_name,
                    discovered_model,
                )
                model_name = discovered_model
                GeminiClient._resolved_model_name = discovered_model
                try:
                    response = requests.post(
                        self.generate_url(model_name),
                        headers=self.headers(),
                        json=body,
                        timeout=settings.REQUEST_TIMEOUT_SECONDS,
                    )
                except requests.RequestException:
                    ai_circuit_breaker.record_failure()
                    raise

        # Compatibility fallback for models/endpoints that reject JSON output hints.
        if response.status_code == 400 and response_mime_type:
            raw_error = self._response_text(response)
            if self._is_generation_config_compat_error(raw_error):
                logger.warning(
                    "Gemini request rejected responseMimeType on model '%s'; retrying without responseMimeType.",
                    model_name,
                )
                body_without_mime = {
                    "contents": body.get("contents"),
                    "generationConfig": {
                        "temperature": temperature,
                        "maxOutputTokens": max_output_tokens,
                    },
                }
                try:
                    response = requests.post(
                        self.generate_url(model_name),
                        headers=self.headers(),
                        json=body_without_mime,
                        timeout=settings.REQUEST_TIMEOUT_SECONDS,
                    )
                except requests.RequestException:
                    ai_circuit_breaker.record_failure()
                    raise

        if response.status_code in {429, 500, 502, 503, 504}:
            ai_circuit_breaker.record_failure()
            raise RetryableAIError(f"Retryable Gemini API error: {response.status_code}")

        if response.status_code >= 400:
            error_message = f"Gemini API error (HTTP {response.status_code})"

            if response.status_code in {401, 403}:
                GeminiClient._gemini_disabled_reason = error_message
                logger.error("Disabling Gemini for this process. Reason: %s", error_message)

            raise RuntimeError(error_message)

        ai_circuit_breaker.record_success()
        data = response.json()
        candidates = data.get("candidates") if isinstance(data, dict) else []
        parts = (
            candidates[0].get("content", {}).get("parts", [])
            if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict)
            else []
        )
        text_chunks = []
        if isinstance(parts, list):
            for part in parts:
                if not isinstance(part, dict):
                    continue
                chunk = part.get("text")
                if chunk:
                    text_chunks.append(str(chunk))
        text = "\n".join(text_chunks).strip()
        if not text:
            raise ValueError("Gemini returned empty text response")
        return text

    def can_use_gemini(self) -> bool:
        if not self._gemini_enabled:
            return False
        if GeminiClient._gemini_disabled_reason:
            logger.debug("Gemini disabled for this process: %s", GeminiClient._gemini_disabled_reason)
            return False
        return True

    def generate_url(self, model_name: str) -> str:
        return (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent"
        )

    def headers(self) -> dict[str, str]:
        return {"x-goog-api-key": settings.AI_API_KEY or ""}

    def normalize_model_name(self, model_name: str) -> str:
        cleaned = (model_name or "").strip()
        if cleaned.startswith("models/"):
            return cleaned[len("models/") :]
        return cleaned

    def discover_supported_model(self) -> str | None:
        if GeminiClient._model_discovery_attempted:
            return GeminiClient._resolved_model_name

        GeminiClient._model_discovery_attempted = True
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        try:
            response = requests.get(
                url,
                headers=self.headers(),
                timeout=settings.REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            logger.warning("Unable to discover Gemini models (%s)", type(exc).__name__)
            ai_circuit_breaker.record_failure()
            return None
        if response.status_code >= 400:
            logger.warning("Unable to discover Gemini models (HTTP %s).", response.status_code)
            if response.status_code in {429, 500, 502, 503, 504}:
                ai_circuit_breaker.record_failure()
            return None

        models = response.json().get("models", [])
        candidates: list[str] = []
        for model in models:
            methods = model.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            raw_name = str(model.get("name") or "")
            if not raw_name:
                continue
            candidates.append(self.normalize_model_name(raw_name))

        if not candidates:
            return None

        preferred_prefixes = (
            "gemini-2.5-flash",
            "gemini-2.0-flash",
            "gemini-1.5-flash",
            "gemini-1.5-pro",
        )
        for prefix in preferred_prefixes:
            for candidate in candidates:
                if candidate.startswith(prefix):
                    GeminiClient._resolved_model_name = candidate
                    return candidate

        GeminiClient._resolved_model_name = candidates[0]
        return candidates[0]
