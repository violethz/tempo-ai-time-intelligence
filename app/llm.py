"""LLM Provider abstraction and Anthropic SDK integration (Exercise 01).

Supports configurable credentials, bounded timeouts, structured error handling,
and offline fallback without crashing.
"""

from __future__ import annotations

import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


@dataclass
class LLMResponse:
    content: str
    input_tokens: int = 0
    output_tokens: int = 0
    duration_seconds: float = 0.0
    model: str = ""
    provider: str = "anthropic"


class LLMError(Exception):
    """Base exception for LLM provider operations."""
    def __init__(self, message: str, status_code: int | None = None, user_friendly_message: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.user_friendly_message = user_friendly_message or message


class LLMAuthenticationError(LLMError):
    """Invalid or missing API key (401)."""
    pass


class LLMRateLimitError(LLMError):
    """API rate limits reached (429)."""
    pass


class LLMConnectionError(LLMError):
    """Network connection or timeout failure."""
    pass


class LLMProvider(ABC):
    """Abstract Base Class for LLM providers."""

    @abstractmethod
    def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int = 1500,
        temperature: float = 0.2,
    ) -> LLMResponse:
        """Generate a response from the LLM."""
        ...

    @abstractmethod
    def verify_connectivity(self) -> tuple[bool, str]:
        """Verify API credentials and connectivity."""
        ...


class AnthropicProvider(LLMProvider):
    """Anthropic Claude LLM provider implementation."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 2,
    ):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001")
        self.timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", timeout))
        self.max_retries = int(os.environ.get("LLM_MAX_RETRIES", max_retries))
        self._client: Any = None

    def _get_client(self) -> Any:
        if not self.api_key:
            raise LLMAuthenticationError(
                "Anthropic API key is not configured.",
                status_code=401,
                user_friendly_message="Anthropic API key is missing. Please set ANTHROPIC_API_KEY in your environment or .env file.",
            )
        if self._client is None:
            try:
                import anthropic
                self._client = anthropic.Anthropic(
                    api_key=self.api_key,
                    timeout=self.timeout,
                    max_retries=self.max_retries,
                )
            except ImportError:
                raise LLMError(
                    "anthropic package is not installed.",
                    user_friendly_message="The 'anthropic' package is not installed. Please install it using pip install anthropic.",
                )
        return self._client

    def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int = 1500,
        temperature: float = 0.2,
    ) -> LLMResponse:
        client = self._get_client()
        start_time = time.time()

        messages = [{"role": "user", "content": prompt}]
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": messages,
        }
        if system_prompt:
            kwargs["system"] = system_prompt

        try:
            import anthropic
            resp = client.messages.create(**kwargs)
            duration = time.time() - start_time

            content = ""
            for block in resp.content:
                if hasattr(block, "text"):
                    content += block.text

            input_tokens = getattr(resp.usage, "input_tokens", 0)
            output_tokens = getattr(resp.usage, "output_tokens", 0)

            return LLMResponse(
                content=content,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                duration_seconds=duration,
                model=self.model,
                provider="anthropic",
            )
        except Exception as e:
            duration = time.time() - start_time
            err_str = str(e)

            # Map known anthropic errors to clean typed exceptions
            if "authentication" in err_str.lower() or "401" in err_str or "api_key" in err_str.lower():
                raise LLMAuthenticationError(
                    f"Authentication error: {err_str}",
                    status_code=401,
                    user_friendly_message="Invalid Anthropic API key. Please check your credentials.",
                ) from e
            elif "rate_limit" in err_str.lower() or "429" in err_str:
                raise LLMRateLimitError(
                    f"Rate limit exceeded: {err_str}",
                    status_code=429,
                    user_friendly_message="Anthropic API rate limit exceeded. Please wait a few moments before retrying.",
                ) from e
            elif "timeout" in err_str.lower() or "connection" in err_str.lower():
                raise LLMConnectionError(
                    f"Connection failed / timeout: {err_str}",
                    user_friendly_message="Network timeout connecting to Anthropic API. Please check your internet connection.",
                ) from e
            elif "context_length_exceeded" in err_str.lower() or "maximum context" in err_str.lower():
                raise LLMError(
                    f"Context length exceeded: {err_str}",
                    user_friendly_message="Planning context exceeded the model's maximum context length.",
                ) from e
            else:
                raise LLMError(
                    f"LLM request failed: {err_str}",
                    user_friendly_message=f"LLM service error: {err_str}",
                ) from e

    def verify_connectivity(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "ANTHROPIC_API_KEY is not configured."
        try:
            resp = self.generate(
                prompt="Respond with 'ok'",
                max_tokens=5,
                temperature=0.0,
            )
            return True, f"Connected to Anthropic API (model: {self.model}, {resp.duration_seconds:.2f}s)"
        except LLMAuthenticationError:
            return False, "Invalid API key (401 Unauthorized)."
        except LLMRateLimitError:
            return False, "Rate limit reached (429)."
        except LLMConnectionError as e:
            return False, f"Connection failed: {e.user_friendly_message}"
        except Exception as e:
            return False, f"Connection check failed: {str(e)}"


def get_llm_provider(
    api_key: str | None = None,
    model: str | None = None,
) -> LLMProvider | None:
    """Return an configured LLMProvider instance, or None if credentials are not configured."""
    key = api_key or os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return None
    return AnthropicProvider(api_key=key, model=model)
