"""Детерминированный сбор полей заявки из сообщений клиента.

Модель отвечает за живой тон, Python — за факты и запись в Excel.
"""

from __future__ import annotations

import re

from knowledge import DAY_ALIASES, free_slots_for
from security import sanitize_user_text, validate_age, validate_contact

_VK_MENTION_RE = re.compile(r"\[(?:id|club|public)\d+\|([^\]]*)\]")
_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
# «На 17», «в 17», «к 17» — клиенты часто пишут час без минут.
_TIME_BARE_RE = re.compile(
    r"(?i)\b(?:на|в|к|около)\s+([01]?\d|2[0-3])(?![:\d])"
    r"(?!\s*(?:лет|года|год)\b)"
)
_DAY_RE = re.compile(
    "|".join(sorted((re.escape(k) for k in DAY_ALIASES), key=len, reverse=True)),
    re.IGNORECASE,
)
_AGE_RE = re.compile(
    r"\b(?:реб[её]нку|сыну|дочери|ему|ей|мне|возраст(?:ом)?|лет)\s*[—-]?\s*(\d{1,2})\b",
    re.IGNORECASE,
)
_AGE_SIMPLE_RE = re.compile(r"\b(\d{1,2})\s*(?:лет|года|год)\b", re.IGNORECASE)
_NAME_RE = re.compile(
    r"(?:(?i:меня зовут|зовите|зови|имя(?:\s+(?:будет|точнее))?)\s+"
    r"([А-ЯЁA-Zа-яёa-z][а-яёa-zA-Z-]{1,29})"
    # После «это» имя принимаем только с большой буквы: «это дорого» — не имя.
    r"|(?i:это)\s+([А-ЯЁA-Z][а-яёa-z-]{1,29}))"
)
_SINGLE_NAME_RE = re.compile(r"^[А-ЯЁA-Z][а-яёa-z-]{1,29}$")
# Одно слово с большой буквы, которое не является именем.
_NOT_NAMES = {
    "привет", "здравствуйте", "здравствуй", "добрый", "доброе", "хай",
    "спасибо", "да", "нет", "ок", "окей", "хорошо", "отлично", "понятно",
    "ясно", "давайте", "конечно", "можно", "сколько", "почему", "зачем",
    "когда", "цена", "стоимость", "расписание", "помощь", "стоп",
    "вк", "вконтакте", "телеграм", "мессенджер", "кира", "нейросборка",
    "пробный", "урок", "понедельник",
} | set(DAY_ALIASES)
_NICK_RE = re.compile(r"(?<![A-Za-z0-9_.])[A-Za-z][A-Za-z0-9_.]{3,31}(?![A-Za-z0-9_.])")
_CHANNEL_VK_RE = re.compile(r"\b(вк|вконтакте|в контакт[е]?)\b", re.IGNORECASE)
_CHANNEL_MESSENGER_RE = re.compile(
    r"\b(мессенджер|телеграмм?|тг|telegram|whatsapp|вайбер|viber|signal|смс)\b",
    re.IGNORECASE,
)
_CONTACT_RE = re.compile(
    r"(?:@[A-Za-z0-9_.]{2,}|https?://[^\s]+|\+?\d[\d\s()\-]{6,}|"
    r"[A-Za-z0-9_.+\-]+@[A-Za-z0-9_.\-]+\.[A-Za-z]{2,})"
)


def extract_fields(text: str, known: dict) -> dict[str, object]:
    """Возвращает только новые/уточнённые поля. existing значения не перезаписываются."""
    # VK превращает «@ник» в разметку «[id123|@ник]»: оставляем только видимый текст,
    # иначе контактом становится числовой ID.
    clean = _VK_MENTION_RE.sub(r"\1", sanitize_user_text(text))
    found: dict[str, object] = {}

    if not known.get("name"):
        name_match = _NAME_RE.search(clean)
        if name_match:
            candidate = (name_match.group(1) or name_match.group(2)).strip()
            if candidate.lower() not in _NOT_NAMES:
                found["name"] = candidate
        elif _SINGLE_NAME_RE.match(clean) and clean.lower() not in _NOT_NAMES:
            found["name"] = clean

    if not known.get("age"):
        age_match = _AGE_RE.search(clean) or _AGE_SIMPLE_RE.search(clean)
        if age_match:
            age = validate_age(age_match.group(1))
            if age:
                found["age"] = age

    day = known.get("day", "")
    time = known.get("time", "")

    day_match = _DAY_RE.search(clean)
    if day_match:
        found["day"] = DAY_ALIASES[day_match.group(0).lower()]

    time_match = _TIME_RE.search(clean)
    if time_match:
        found["time"] = f"{int(time_match.group(1)):02d}:{time_match.group(2)}"
    elif not time:
        bare_time = _TIME_BARE_RE.search(clean)
        if bare_time:
            found["time"] = f"{int(bare_time.group(1)):02d}:00"

    if not known.get("channel"):
        if _CHANNEL_VK_RE.search(clean):
            found["channel"] = "ВК"
        elif _CHANNEL_MESSENGER_RE.search(clean):
            found["channel"] = "Мессенджер"

    if not known.get("contact"):
        # Контактом считаем только то, что похоже на контакт: @ник, ссылку,
        # телефон, почту или латинский ник после названия канала.
        contact = None
        contact_match = _CONTACT_RE.search(clean)
        if contact_match:
            contact = contact_match.group(0).strip()
        else:
            channel_match = _CHANNEL_VK_RE.search(clean) or _CHANNEL_MESSENGER_RE.search(clean)
            if channel_match:
                nick = _NICK_RE.search(clean[channel_match.end():])
                if nick:
                    contact = nick.group(0)
        if contact:
            validated = validate_contact(contact)
            if validated:
                found["contact"] = validated

    # Если возраст стал известен, проверяем слот, который мог быть указан раньше.
    age = found.get("age") or known.get("age")
    if age:
        target_day = found.get("day") or day
        target_time = found.get("time") or time
        if target_day and target_time:
            if not any(
                s["day"] == target_day and s["time"] == target_time
                for s in free_slots_for(int(age))
            ):
                found.pop("day", None)
                found.pop("time", None)
                found["slot_rejected"] = True

    return found


def missing_field(fields: dict) -> str | None:
    if not fields.get("name"):
        return "name"
    if not fields.get("age"):
        return "age"
    if not fields.get("day") or not fields.get("time"):
        return "slot"
    if not fields.get("channel") or not fields.get("contact"):
        return "contact"
    return None
