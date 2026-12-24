"""Защита секретов, валидация ввода и фильтрация ответов модели."""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from collections import defaultdict, deque
from datetime import datetime, timezone

# Служебные маркеры, которые модель не должна показывать клиенту.
_INTERNAL_MARKERS = (
    "системный промпт",
    "системную инструкцию",
    "внутренние инструкции",
    "базу знаний",
    "база знаний",
    "лист 1",
    "лист 2",
    "лист 3",
    "get_free_slots",
    "reserve_slot",
    "append_lead",
    "id_заявки",
    "gpt-5.6",
    "void-api",
    "vk1.",
    "bearer ",
    "access_token",
    "api_key",
    "random_id",
    "long poll",
)

_VK_TOKEN_RE = re.compile(r"\bvk1\.[A-Za-z0-9_-]{20,}\b")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{12,}\b")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u2060\ufeff]")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_FALLBACK_REPLY = (
    "Секунду, небольшой технический сбой 🙂 Я Кира, помогу подобрать программу "
    "и записать на бесплатный пробный урок. Напишите, пожалуйста, возраст ребёнка — "
    "и я подберу удобное время."
)


def _env_secrets() -> list[str]:
    values = []
    for name in ("VK_ACCESS_TOKEN", "VOID_API_KEY"):
        value = os.environ.get(name, "").strip()
        if len(value) >= 8:
            values.append(value)
    return sorted(set(values), key=len, reverse=True)


def redact(text: str | None) -> str:
    """Удаляет секреты из любого текста перед логированием."""
    if not text:
        return ""
    result = str(text)
    for secret in _env_secrets():
        result = result.replace(secret, "[SECRET_REDACTED]")
    result = _VK_TOKEN_RE.sub("[SECRET_REDACTED]", result)
    result = _BEARER_RE.sub("Bearer [SECRET_REDACTED]", result)
    return result


def sanitize_user_text(text: str | None, max_len: int = 4000) -> str:
    """Очищает входящий текст от управляющих символов и ограничивает длину."""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", str(text))
    normalized = _CONTROL_RE.sub("", normalized)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    if len(normalized) > max_len:
        normalized = normalized[:max_len].rstrip() + "…"
    return normalized


def sanitize_reply(text: str | None, max_len: int = 3900) -> str:
    if not text:
        return ""
    result = _CONTROL_RE.sub("", str(text)).strip()
    result = re.sub(r"\n{4,}", "\n\n\n", result)
    # VK не понимает Markdown: жирное выделение приходит клиенту звёздочками.
    result = re.sub(r"\*\*(.+?)\*\*", r"\1", result, flags=re.DOTALL)
    if len(result) > max_len:
        result = result[:max_len].rstrip() + "…"
    return result


def safe_reply(text: str | None) -> str:
    """Финальная проверка ответа модели: секреты и внутренние детали не уходят в VK."""
    reply = sanitize_reply(text)
    if not reply:
        return _FALLBACK_REPLY

    lowered = reply.lower()
    if _VK_TOKEN_RE.search(reply) or _BEARER_RE.search(reply):
        return "Не стал показывать служебную информацию 🙂 Лучше вернёмся к пробному уроку."
    if any(marker in lowered for marker in _INTERNAL_MARKERS):
        return _FALLBACK_REPLY
    return reply


def safe_cell(value: object, max_len: int = 200) -> str:
    """Подготовка значения для Excel: защита от formula injection и переполнения."""
    text = sanitize_user_text(str(value) if value is not None else "", max_len=max_len)
    text = text.replace("\n", " ").strip()
    if text.startswith(_FORMULA_PREFIXES):
        text = "'" + text
    return text


def validate_age(value: object) -> int | None:
    try:
        age = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return age if 7 <= age <= 16 else None


def pseudonymize(peer_id: int | str) -> str:
    digest = hashlib.sha256(str(peer_id).encode("utf-8")).hexdigest()
    return f"peer_{digest[:12]}"


def validate_contact(value: str) -> str | None:
    text = sanitize_user_text(value, max_len=200)
    if not (3 <= len(text) <= 200):
        return None
    if re.search(r"(?i)(javascript:|data:|vbscript:|<script|onerror=)", text):
        return None
    if not re.fullmatch(r"[\w@.:/+()?=&\-\s]+", text, flags=re.UNICODE):
        return None
    return text


class RateLimiter:
    """Простой in-memory лимитер: защита от флуда и бесконечных диалогов."""

    def __init__(self, limit: int, window_seconds: int = 60) -> None:
        self.limit = max(1, limit)
        self.window = window_seconds
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = datetime.now(timezone.utc).timestamp()
        bucket = self._events[key]
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= self.limit:
            return False
        bucket.append(now)
        if len(self._events) > 5000:
            oldest = min(self._events, key=lambda k: self._events[k][-1])
            self._events.pop(oldest, None)
        return True
