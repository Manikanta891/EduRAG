"""Asynchronous Grounded Token Streaming Generator for EduRAG Call 2 (Subsystem 5).

Implements Architecture Specification Section 7:
- Asynchronous token streaming generator (AsyncIterator[str]) using the configured Groq model.
- Low-latency generation with strict temperature=0.1 for high factual consistency.
- Real-time SLA metrics instrumentation: Time to First Token (TTFT < 150ms),
  total generation time, and output tokens per second.
- Synchronous iterator adapter for Streamlit UI (`st.write_stream`).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, Iterator, List, Optional

from src.config.model_budget import REPLY_TOKENS, fits_prompt
from src.config.settings import get_settings

logger = logging.getLogger(__name__)

DEFAULT_GROQ_MODEL = get_settings().groq_model
DEFAULT_TEMPERATURE = 0.1


@dataclass
class StreamMetrics:
    """Live performance metrics tracked during token streaming."""
    ttft_ms: float = 0.0
    total_ms: float = 0.0
    token_count: int = 0
    tokens_per_sec: float = 0.0
    first_token_received: bool = False

    def finalize(self, total_elapsed_ms: float) -> None:
        self.total_ms = round(total_elapsed_ms, 2)
        if self.total_ms > 0 and self.token_count > 0:
            self.tokens_per_sec = round((self.token_count / (self.total_ms / 1000.0)), 1)
        else:
            self.tokens_per_sec = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ttft_ms": self.ttft_ms,
            "total_ms": self.total_ms,
            "token_count": self.token_count,
            "tokens_per_sec": self.tokens_per_sec,
        }


class GenerationUnavailableError(RuntimeError):
    """The model failed to complete a grounded reply."""


class GenerationTruncatedError(GenerationUnavailableError):
    """The provider exhausted its reply budget rather than completing an answer."""


class TokenStreamer:
    """Drives real-time token streaming for Call 2 grounded generation."""

    def __init__(
        self,
        groq_client: Optional[Any] = None,
        model_name: str = DEFAULT_GROQ_MODEL,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> None:
        self.groq_client = groq_client
        self.model_name = model_name
        self.temperature = temperature

    def _init_groq_if_needed(self) -> Optional[Any]:
        """Lazy loads Groq client if not explicitly injected."""
        if self.groq_client is not None:
            return self.groq_client
        settings = get_settings()
        if not settings.groq_api_key:
            return None
        try:
            from groq import Groq
            self.groq_client = Groq(
                api_key=settings.groq_api_key, max_retries=0, timeout=settings.groq_request_timeout_seconds,
            )
            return self.groq_client
        except Exception as error:
            logger.warning("Could not initialize Groq client in TokenStreamer (%s).", type(error).__name__)
            return None

    async def stream_grounded_response_async(
        self,
        messages: List[Dict[str, str]],
        metrics: Optional[StreamMetrics] = None,
    ) -> AsyncIterator[str]:
        """Stream using an asynchronous provider and propagate incomplete responses."""
        metrics = metrics or StreamMetrics()
        if not fits_prompt(messages):
            raise ValueError("The answer prompt exceeds the model context budget.")
        t0 = time.perf_counter()
        client = self.groq_client
        settings = get_settings()
        if client is None and settings.groq_api_key:
            from groq import AsyncGroq
            if not hasattr(self, "_async_client"):
                self._async_client = AsyncGroq(
                    api_key=settings.groq_api_key, max_retries=0, timeout=settings.groq_request_timeout_seconds,
                )
            client = self._async_client

        if client is None:
            raise GenerationUnavailableError("The answer model is unavailable.")

        options = dict(model=self.model_name, messages=messages, stream=True,
                       temperature=self.temperature, max_completion_tokens=REPLY_TOKENS)
        create = client.chat.completions.create
        try:
            completion = await create(**options) if inspect.iscoroutinefunction(create) else await asyncio.to_thread(create, **options)
            if inspect.isawaitable(completion):
                completion = await completion
            finished = False
            truncated = False
            try:
                async for chunk in self._iterate_completion(completion):
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finished = finished or getattr(choice, "finish_reason", None) == "stop"
                    truncated = truncated or getattr(choice, "finish_reason", None) == "length"
                    if choice.delta.content:
                        if not metrics.first_token_received:
                            metrics.ttft_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                            metrics.first_token_received = True
                        metrics.token_count += 1
                        yield choice.delta.content
            finally:
                close = getattr(completion, "close", None)
                if close is not None:
                    if inspect.iscoroutinefunction(close):
                        await close()
                    else:
                        await asyncio.to_thread(close)
            if truncated:
                raise GenerationTruncatedError("The answer exceeded the model's response limit.")
            if not finished:
                raise GenerationUnavailableError("The answer model ended the response before completion.")
        except GenerationUnavailableError:
            raise
        except Exception as error:
            raise GenerationUnavailableError("The answer model could not complete the response.") from error
        metrics.finalize((time.perf_counter() - t0) * 1000.0)

    @staticmethod
    async def _iterate_completion(completion):
        if hasattr(completion, "__aiter__"):
            async for chunk in completion:
                yield chunk
        else:
            iterator = iter(completion)
            while (chunk := await asyncio.to_thread(next, iterator, None)) is not None:
                yield chunk

    def stream_grounded_response_sync(
        self,
        messages: List[Dict[str, str]],
        metrics: Optional[StreamMetrics] = None,
    ) -> Iterator[str]:
        """Synchronous token streaming iterator suitable for Streamlit st.write_stream."""
        metrics = metrics or StreamMetrics()
        if not fits_prompt(messages):
            raise ValueError("The answer prompt exceeds the model context budget.")
        client = self._init_groq_if_needed()
        if client is None:
            raise GenerationUnavailableError("The answer model is unavailable.")
        start = time.perf_counter()
        finished = False
        truncated = False
        try:
            completion = client.chat.completions.create(
                model=self.model_name, messages=messages, stream=True,
                temperature=self.temperature, max_completion_tokens=REPLY_TOKENS,
            )
            try:
                for chunk in completion:
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finished = finished or getattr(choice, "finish_reason", None) == "stop"
                    truncated = truncated or getattr(choice, "finish_reason", None) == "length"
                    if choice.delta.content:
                        if not metrics.first_token_received:
                            metrics.ttft_ms = round((time.perf_counter() - start) * 1000.0, 2)
                            metrics.first_token_received = True
                        metrics.token_count += 1
                        yield choice.delta.content
            finally:
                close = getattr(completion, "close", None)
                if close is not None:
                    close()
        except GenerationUnavailableError:
            raise
        except Exception as error:
            raise GenerationUnavailableError("The answer model could not complete the response.") from error
        if truncated:
            raise GenerationTruncatedError("The answer exceeded the model's response limit.")
        if not finished:
            raise GenerationUnavailableError("The answer model ended the response before completion.")
        metrics.finalize((time.perf_counter() - start) * 1000.0)
