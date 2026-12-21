"""One Gemini generateContent call returning JSON. Keys travel in a header and are never logged."""

from __future__ import annotations

import json
from http import HTTPStatus

import httpx

from ..config.models import GeminiSource


class GeminiError(Exception):
    """One model and key failed. `status` is None when no usable response arrived."""

    def __init__(self, reason: str, status: int | None = None):
        self.status = status
        super().__init__(reason)


class GeminiClient:
    def __init__(self, cfg: GeminiSource, *, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(
            base_url=cfg.base_url,
            timeout=cfg.timeout_seconds,
            headers={"User-Agent": cfg.user_agent},
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def generate_json(
        self, model: str, key: str, system: str, user: str, schema: dict, temperature: float
    ) -> dict:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
            },
        }
        try:
            response = self._http.post(
                f"/v1beta/models/{model}:generateContent",
                json=body,
                headers={"x-goog-api-key": key},
            )
        except httpx.TransportError as exc:
            raise GeminiError(type(exc).__name__) from None
        if response.status_code != HTTPStatus.OK:
            raise GeminiError(f"HTTP {response.status_code}", response.status_code)
        try:
            parts = response.json()["candidates"][0]["content"]["parts"]
            answer = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
        except (ValueError, KeyError, IndexError, TypeError):
            raise GeminiError("unusable response") from None
        if not isinstance(answer, dict):
            raise GeminiError("unusable response")
        return answer
