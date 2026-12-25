"""OpenAI-compatible LLM HTTP client configured strictly via env/.env variables."""

from __future__ import annotations

import time
from typing import Protocol

import httpx

from app.config import Settings, is_missing_or_placeholder

_RETRYABLE_STATUS_CODES = {429, 503}


class LLMConfigurationError(RuntimeError):
    """Raised when required LLM environment variables are missing or placeholders."""


class LLMRequestError(RuntimeError):
    """Raised when the LLM HTTP endpoint fails or returns an unexpected response."""


class LLMClient(Protocol):
    """Minimal protocol for JSON-producing LLM completion clients."""

    def complete_json(self, system_prompt: str, user_message: str) -> str: ...


class OpenAICompatibleLLMClient:
    """Calls an OpenAI-compatible /chat/completions endpoint using httpx."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        if is_missing_or_placeholder(base_url):
            raise LLMConfigurationError(
                "LLM_BASE_URL is missing or still a placeholder. Set it in .env or environment."
            )
        if is_missing_or_placeholder(model):
            raise LLMConfigurationError(
                "LLM_MODEL is missing or still a placeholder. Set it in .env or environment."
            )
        if is_missing_or_placeholder(api_key):
            raise LLMConfigurationError(
                "LLM_API_KEY is missing or still a placeholder. Set it in .env or environment."
            )

        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.api_key = api_key.strip()
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}/chat/completions"

    def complete_json(self, system_prompt: str, user_message: str) -> str:
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        max_attempts = 3
        response: httpx.Response | None = None
        try:
            for attempt in range(max_attempts):
                if self._http_client is not None:
                    response = self._http_client.post(
                        self.endpoint_url,
                        json=payload,
                        headers=headers,
                        timeout=self.timeout_seconds,
                    )
                else:
                    with httpx.Client(timeout=self.timeout_seconds) as client:
                        response = client.post(
                            self.endpoint_url,
                            json=payload,
                            headers=headers,
                        )
                if (
                    response.status_code in _RETRYABLE_STATUS_CODES
                    and attempt < max_attempts - 1
                ):
                    time.sleep(0.5 * (2**attempt))
                    continue
                response.raise_for_status()
                break
        except httpx.HTTPError as exc:
            raise LLMRequestError(f"LLM API request failed: {exc}") from exc

        assert response is not None

        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMRequestError(f"Unexpected LLM API response payload: {exc}") from exc

        if not isinstance(content, str) or not content.strip():
            raise LLMRequestError("LLM API returned empty content.")
        return content


def create_llm_client_from_settings(settings: Settings) -> OpenAICompatibleLLMClient:
    """Build an OpenAICompatibleLLMClient from loaded Settings (no hardcoded defaults)."""
    return OpenAICompatibleLLMClient(
        base_url=settings.llm_base_url or "",
        model=settings.llm_model or "",
        api_key=settings.llm_api_key or "",
    )
