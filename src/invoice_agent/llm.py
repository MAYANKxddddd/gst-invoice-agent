"""Client for any OpenAI-compatible model server: Ollama, Groq, Gemini, OpenAI, vLLM."""

from __future__ import annotations

import time
from typing import Any, Protocol

import httpx


class ModelError(Exception):
    """The model server could not give a usable answer."""


class ModelTimeout(ModelError):
    """Not retried at once: the same request would take as long again."""


class Chat(Protocol):
    def complete(
        self, messages: list[dict[str, Any]], *, schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...  # fmt: skip


class OpenAICompatible:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout: float = 600) -> None:
        self.url, self.model = f"{base_url.rstrip('/')}/chat/completions", model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(timeout=timeout, headers=headers)

    def complete(
        self, messages: list[dict[str, Any]], *, schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        body: dict[str, Any] = {
            "model": self.model, "messages": messages, "temperature": 0, "max_tokens": 2000,
        }  # fmt: skip
        if schema:
            body["response_format"] = {
                "type": "json_schema", "json_schema": {"name": "answer", "schema": schema},
            }  # fmt: skip
        if tools:
            body["tools"] = tools
        problem = ""
        for attempt in range(4):
            if attempt:
                time.sleep(2**attempt)
            try:
                response = self._http.post(self.url, json=body)
            except httpx.ReadTimeout as exc:
                raise ModelTimeout("The model took too long to answer") from exc
            except httpx.TransportError as exc:
                problem = type(exc).__name__
                continue
            if response.status_code == 429 or response.status_code >= 500:
                problem = f"status {response.status_code}"
                continue
            if response.is_error:
                raise ModelError(f"The model server refused the request ({response.status_code})")
            try:
                message: dict[str, Any] = response.json()["choices"][0]["message"]
            except (ValueError, KeyError, IndexError) as exc:
                raise ModelError("The model server sent an unexpected answer") from exc
            return message
        raise ModelError(f"The model server is not available ({problem})")
