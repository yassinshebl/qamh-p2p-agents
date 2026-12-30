"""Single Gemini API client wrapper with retry-inclusive call counting and LangSmith tags."""

from __future__ import annotations

import logging
import sys
import time
from typing import Any, TypeVar

from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel

from p2p.config import DEFAULT_GEMINI_MODEL, MAX_EVAL_MODEL_CALLS, get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMClient:
    """Thin wrapper around ChatGoogleGenerativeAI with strict call budgeting."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        max_calls: int = MAX_EVAL_MODEL_CALLS,
        retry_wait_seconds: float = 8.0,
        max_retries: int = 3,
        chat_model: Any | None = None,
    ) -> None:
        settings = get_settings()
        self.model = (model or settings.gemini_model or DEFAULT_GEMINI_MODEL).strip()
        self.api_key = (api_key if api_key is not None else settings.gemini_api_key).strip()
        self.max_calls = max_calls
        self.retry_wait_seconds = retry_wait_seconds
        self.max_retries = max_retries
        self.call_count = 0

        if chat_model is not None:
            self._chat_model = chat_model
        else:
            if not self.api_key:
                raise ValueError(
                    "Missing GEMINI_API_KEY. Set GEMINI_API_KEY in .env or environment."
                )
            # Do not pass deprecated sampling parameters (temperature, top_p, top_k)
            # to Gemini 3.5 Flash-Lite, and keep internal retries at 0 for exact counting.
            self._chat_model = ChatGoogleGenerativeAI(
                model=self.model,
                google_api_key=self.api_key,
                max_retries=0,
            )

    def reset_count(self) -> None:
        """Reset the model call counter."""
        self.call_count = 0

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        msg = f"{type(exc).__name__}: {exc}".lower()
        non_retryable = ("400", "401", "403", "404", "invalid_argument", "permission_denied")
        if any(tok in msg for tok in non_retryable):
            return False
        retryable = (
            "429",
            "resource_exhausted",
            "rate limit",
            "quota",
            "too many requests",
            "500",
            "502",
            "503",
            "504",
            "unavailable",
            "deadline",
            "timeout",
        )
        return any(tok in msg for tok in retryable)

    def invoke_structured(
        self,
        schema: type[T],
        prompt: str,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> T:
        """Invoke Gemini with structured Pydantic output, counting every attempt."""
        if self.call_count >= self.max_calls:
            raise RuntimeError(
                f"Model call budget exceeded ({self.call_count}/{self.max_calls})."
            )

        runnable = self._chat_model.with_structured_output(
            schema,
            method="json_schema",
        )
        config: dict[str, Any] = {}
        if tags:
            config["tags"] = list(tags)
        if metadata:
            config["metadata"] = dict(metadata)

        attempt = 0
        while True:
            if self.call_count >= self.max_calls:
                raise RuntimeError(
                    f"Model call budget exceeded ({self.call_count}/{self.max_calls})."
                )
            self.call_count += 1
            try:
                return runnable.invoke(prompt, config=config) if config else runnable.invoke(prompt)
            except Exception as exc:
                attempt += 1
                if (
                    self._is_retryable_error(exc)
                    and attempt <= self.max_retries
                    and self.call_count < self.max_calls
                ):
                    wait_s = self.retry_wait_seconds * (2 ** (attempt - 1))
                    logger.warning(
                        "Transient LLM error (%s). Retry %d/%d after %.1fs.",
                        type(exc).__name__,
                        attempt,
                        self.max_retries,
                        wait_s,
                    )
                    if wait_s > 0:
                        time.sleep(wait_s)
                    continue
                raise
