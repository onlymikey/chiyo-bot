from __future__ import annotations

import asyncio
import logging
from typing import Any

from openai import AsyncOpenAI, BadRequestError, RateLimitError

from config import settings

logger = logging.getLogger(__name__)

_RATE_LIMIT_BACKOFFS: tuple[float, ...] = (5.0, 12.0)


class LLMClient:
    """Cliente LLM reutilizable compatible con OpenAI (default: Gemini vía Google AI Studio)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        default_model: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.base_url = (base_url if base_url is not None else settings.llm_base_url).strip()
        self.api_key = (api_key if api_key is not None else settings.llm_api_key).strip()
        self.default_model = (default_model if default_model is not None else settings.llm_model).strip()
        self.timeout = timeout
        self._client: AsyncOpenAI | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url and self.default_model)

    def _get_client(self) -> AsyncOpenAI:
        if not self.is_configured:
            raise RuntimeError(
                "LLMClient no está configurado. Define LLM_API_KEY, LLM_BASE_URL y LLM_MODEL en .env."
            )
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout,
            )
        return self._client

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float = 0.8,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        """Envía una conversación a /chat/completions y retorna el texto de respuesta."""
        client = self._get_client()
        target_model = (model or self.default_model).strip()

        kwargs: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if response_format is not None:
            kwargs["response_format"] = response_format

        dropped_response_format = False
        attempt = 0
        while True:
            try:
                response = await client.chat.completions.create(**kwargs)
                break
            except BadRequestError as exc:
                if "response_format" in kwargs and not dropped_response_format:
                    dropped_response_format = True
                    kwargs.pop("response_format", None)
                    logger.warning(
                        "Proveedor LLM rechazó response_format (%s); reintentando sin él.",
                        exc,
                    )
                    continue
                raise
            except RateLimitError as exc:
                if attempt >= len(_RATE_LIMIT_BACKOFFS):
                    raise
                delay = _RATE_LIMIT_BACKOFFS[attempt]
                attempt += 1
                logger.warning(
                    "LLM rate limit (429) en %s; reintentando en %.1fs (%d/%d): %s",
                    target_model,
                    delay,
                    attempt,
                    len(_RATE_LIMIT_BACKOFFS),
                    exc,
                )
                await asyncio.sleep(delay)

        content = response.choices[0].message.content if response.choices else None
        return (content or "").strip()

    async def complete(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        model: str | None = None,
        temperature: float = 0.8,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        """Atajo para una consulta simple con prompt de sistema opcional."""
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return await self.chat(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
            logger.info("Cliente LLM cerrado.")
