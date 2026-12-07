"""OpenAI-совместимый клиент Void API (gpt-5.6-luna)."""

from __future__ import annotations

import logging
from typing import Iterable

import requests

from security import redact

log = logging.getLogger("void")


class VoidAPIError(RuntimeError):
    pass


class VoidClient:
    def __init__(self, api_key: str, base_url: str, model: str, timeout: int) -> None:
        self._api_key = api_key
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._model = model
        self._timeout = timeout
        self._session = requests.Session()

    def chat(self, system_messages: Iterable[str], history: list[dict[str, str]], user_text: str) -> str:
        messages = [{"role": "system", "content": text} for text in system_messages]
        messages.extend(history)
        messages.append(
            {
                "role": "user",
                "content": f"<сообщение_клиента>\n{user_text}\n</сообщение_клиента>",
            }
        )

        # Void API для gpt-5.6-luna не принимает temperature — только model/messages/max_tokens.
        payload = {
            "model": self._model,
            "messages": messages,
            "max_tokens": 800,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            response = self._session.post(
                self._url,
                headers=headers,
                json=payload,
                timeout=(5, self._timeout),
            )
        except requests.RequestException as exc:
            log.warning("Void API недоступен: %s", redact(str(exc)))
            raise VoidAPIError("Не удалось получить ответ модели") from exc

        if response.status_code != 200:
            log.warning(
                "Void API вернул HTTP %s: %s",
                response.status_code,
                redact(response.text[:500]),
            )
            if response.status_code in (401, 403):
                raise VoidAPIError("Ключ Void API недействителен")
            if response.status_code == 429:
                raise VoidAPIError("Превышен лимит запросов Void API")
            raise VoidAPIError("Ошибка Void API")

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            log.warning("Неожиданный формат ответа Void API: %s", redact(str(exc)))
            raise VoidAPIError("Не удалось разобрать ответ модели") from exc

        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            content = "".join(parts)
        if not isinstance(content, str):
            raise VoidAPIError("Пустой ответ модели")
        return content
