"""Точка входа чат-бота «НейроСборка» (Кира).

VK Long Poll -> валидация -> модель gpt-5.6-luna через Void API -> безопасный ответ -> Excel.
"""

from __future__ import annotations

import logging
import signal
import threading
from typing import Any

from collector import extract_fields, missing_field
from config import Settings
from knowledge import build_system_context, load_markdown
from lead_store import LeadStore
from security import (
    RateLimiter,
    pseudonymize,
    redact,
    safe_reply,
    sanitize_user_text,
)
from sessions import SessionStore
from void_client import VoidAPIError, VoidClient
from vk_client import VKAPIError, VKClient

log = logging.getLogger("bot")


def configure_logging(level: str) -> None:
    class SecretFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            if record.args:
                try:
                    record.msg = redact(record.getMessage())
                    record.args = ()
                except Exception:  # noqa: BLE001
                    record.msg = "[log redacted]"
                    record.args = ()
            else:
                record.msg = redact(str(record.msg))
            return True

    handler = logging.StreamHandler()
    handler.addFilter(SecretFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    logging.basicConfig(level=getattr(logging, level, logging.INFO), handlers=[handler])


def free_slots_hint(age: int, store: LeadStore) -> str:
    rows = store.free_slots(age)
    if not rows:
        return "Свободных окон на этот возраст сейчас нет — нужно передать заявку администратору."
    parts = []
    for row in rows[:4]:
        date = f", дата {row['date']}" if row.get("date") else ""
        parts.append(f"{row['day']} {row['time']} МСК{date} ({row['mentor']})")
    return "Свободные окна: " + "; ".join(parts) + "."


def build_runtime_note(
    fields: dict[str, Any],
    need: str | None,
    store: LeadStore,
    lead_id: str | None,
    slot_rejected: bool,
) -> str:
    age = fields.get("age")
    age_text = str(age) if age else "неизвестен"
    slot_text = (
        f"{fields.get('day')} {fields.get('time')} МСК"
        if fields.get("day") and fields.get("time")
        else "не выбран"
    )
    contact_state = "получен, не повторяй вслух" if fields.get("contact") else "не получен"

    lines = [
        "СЛУЖЕБНАЯ ЗАМЕТКА (не показывать клиенту):",
        f"- Имя: {fields.get('name') or 'не получено'}",
        f"- Возраст ребёнка: {age_text}",
        f"- Слот: {slot_text}",
        f"- Канал: {fields.get('channel') or 'не выбран'}; контакт: {contact_state}",
        f"- Не хватает: {need or 'ничего'}",
    ]
    if slot_rejected:
        lines.append("- ВНИМАНИЕ: названный клиентом слот занят или не подходит. Предложи свободные окна.")
    if lead_id:
        lines.append(f"- Заявка сохранена, ID {lead_id}. Подтверди детали и скажи, что ссылка придёт заранее.")
    if need == "slot" and age:
        lines.append("- " + free_slots_hint(int(age), store))
    if need == "slot" and not age:
        lines.append("- Сначала уточни возраст, потом предлагай окна.")

    lines.append(
        "Правила ответа: задай максимум один вопрос; не повторяй уже собранные данные; "
        "не называй точную календарную дату, если её нет в заметке; сохраняй тон Киры."
    )
    return "\n".join(lines)


def ask_next_step(
    fields: dict[str, Any],
    need: str | None,
    store: LeadStore,
    slot_rejected: bool = False,
) -> str:
    """Детерминированный вопрос: только следующий недостающий шаг, без выдуманных деталей."""
    if slot_rejected:
        age = fields.get("age")
        if age:
            return "Это окно уже занято или не подходит по возрасту. " + free_slots_hint(int(age), store)
        return "Это окно уже занято. Сколько лет ребёнку — подберу свободные окна."
    if need == "name":
        return "Как к вам обращаться?"
    if need == "age":
        return "Сколько лет ребёнку?"
    if need == "slot":
        age = fields.get("age")
        day = fields.get("day")
        if age and day and not fields.get("time"):
            hint = free_slots_hint(int(age), store)
            return f"Подскажите точное время на {str(day).lower()} — {hint}"
        if age:
            return "Какое время удобно? " + free_slots_hint(int(age), store)
        return "Сколько лет ребёнку — тогда подберу свободные окна?"
    if need == "contact":
        return "Где удобно напомнить — ВК или мессенджер? И сам контакт, пожалуйста."
    return "Напишите, пожалуйста, возраст ребёнка — подберу программу."


def fallback_reply(
    fields: dict[str, Any],
    need: str | None,
    store: LeadStore,
    lead_id: str | None,
    error_streak: int,
    slot_rejected: bool = False,
) -> str:
    """Если модель недоступна, спрашиваем только следующий недостающий шаг."""
    if error_streak >= 3 and not lead_id:
        return (
            "Похоже, связь с моим блокнотом пока нестабильна 🙂 Чтобы никого не дергать, "
            "передам вашу заявку администратору — он свяжется в рабочее время, 10:00–20:00 МСК. "
            "Если хотите, напишите ещё раз чуть позже."
        )

    prefix = "Небольшая заминка с моим блокнотом, но я на связи 🙂 "
    if lead_id:
        return prefix + (
            f"Записываю: {fields.get('name')}, {fields.get('age')} лет, "
            f"{fields.get('day')} {fields.get('time')} МСК. Ссылку на урок пришлём заранее."
        )
    return prefix + ask_next_step(fields, need, store, slot_rejected)


_CONFIRMATION_MARKERS = (
    "передаю заявку", "передам заявку", "передаю данные", "заявка:",
    "подтверждаю", "записал", "записываю тебя", "до встречи на пробном",
    "пришлём ссылку", "пришлю ссылку", "подходит ✅",
)


def looks_like_confirmation(reply: str) -> bool:
    lowered = reply.lower()
    return any(marker in lowered for marker in _CONFIRMATION_MARKERS)


class Bot:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        prompt = load_markdown(settings.prompt_path)
        kb = load_markdown(settings.kb_path)
        self.system_messages = build_system_context(prompt, kb)
        self.store = LeadStore(settings.excel_path)
        self.sessions = SessionStore(
            ttl_minutes=settings.session_ttl_minutes,
            max_history=settings.max_history,
        )
        self.rate_limiter = RateLimiter(settings.rate_limit_per_min)
        self.void = VoidClient(
            settings.void_key,
            settings.void_base_url,
            settings.model,
            settings.request_timeout,
        )
        self.vk = VKClient(settings.vk_token, settings.vk_api_version, settings.group_id)

    def notify_admin(self, lead_id: str, fields: dict[str, Any]) -> None:
        """Личное сообщение администратору о новой заявке."""
        admin_id = self.settings.admin_notify_peer_id
        if not admin_id:
            return
        text = (
            "Новая заявка на пробный урок — «НейроСборка»\n"
            f"ID: {lead_id}\n"
            f"Имя: {fields.get('name', '—')}\n"
            f"Возраст ребёнка: {fields.get('age', '—')}\n"
            f"Слот: {fields.get('day', '—')} {fields.get('time', '—')} МСК\n"
            f"Канал: {fields.get('channel', '—')}\n"
            f"Контакт: {fields.get('contact', '—')}\n"
            "Статус: Новая"
        )
        try:
            self.vk.send_message(admin_id, text)
            log.info("Уведомление администратору отправлено: %s", lead_id)
        except VKAPIError as exc:
            log.warning("Не удалось уведомить администратора: %s", redact(str(exc)))

    def handle(self, peer_id: int, raw_text: str) -> None:
        if not self.rate_limiter.allow(str(peer_id)):
            log.info("Лимит запросов: %s", pseudonymize(peer_id))
            return

        text = sanitize_user_text(raw_text)
        if not text:
            return
        session = self.sessions.get(peer_id)

        extracted = extract_fields(text, session.fields)
        slot_rejected = bool(extracted.pop("slot_rejected", False))
        session.fields.update(extracted)

        log.info(
            "Входящее: peer=%s fields=%s",
            pseudonymize(peer_id),
            ",".join(sorted(session.fields.keys())),
        )

        lead_id = session.saved_lead_id
        new_lead = False
        mentor = ""
        if not lead_id:
            age = session.fields.get("age")
            if age and session.fields.get("day") and session.fields.get("time"):
                if not self.store.is_slot_free(
                    str(session.fields["day"]), str(session.fields["time"]), int(age)
                ):
                    session.fields.pop("day", None)
                    session.fields.pop("time", None)
                    slot_rejected = True

            need = missing_field(session.fields)
            if need is None:
                result = self.store.create_lead(
                    name=str(session.fields.get("name", "")),
                    age=int(session.fields["age"]),
                    day=str(session.fields["day"]),
                    time=str(session.fields["time"]),
                    channel=str(session.fields.get("channel", "")),
                    contact=str(session.fields.get("contact", "")),
                    comment="Из чата Киры",
                )
                if result.ok:
                    lead_id = result.lead_id
                    mentor = result.mentor
                    session.saved_lead_id = lead_id
                    new_lead = True
                    log.info("Заявка создана: %s", lead_id)
                    self.notify_admin(lead_id, dict(session.fields))
                else:
                    session.fields.pop("day", None)
                    session.fields.pop("time", None)
                    slot_rejected = True
                    need = missing_field(session.fields)
                    log.info("Слот не подтверждён: %s", redact(result.reason))
        else:
            need = missing_field(session.fields)

        log.info(
            "Решение: need=%s lead=%s slot_rejected=%s",
            need,
            bool(lead_id),
            slot_rejected,
        )

        if new_lead and lead_id:
            # Подтверждение выдаём детерминированно: модель не должна «придумать» запись.
            reply = (
                f"Готово, {session.fields.get('name')}! Записываю на пробный урок: "
                f"{session.fields.get('day')} {session.fields.get('time')} МСК"
                + (f" ({mentor})" if mentor else "")
                + f". Номер заявки {lead_id}. Ссылку пришлём заранее, "
                "администратор подтвердит запись в рабочее время, 10:00–20:00 МСК 🙂"
            )
        else:
            note = build_runtime_note(session.fields, need, self.store, lead_id, slot_rejected)
            system_messages = list(self.system_messages) + [note]

            try:
                reply = self.void.chat(system_messages, session.history, text)
                session.error_streak = 0
            except VoidAPIError as exc:
                session.error_streak += 1
                log.error("Ошибка модели (attempt %s): %s", session.error_streak, redact(str(exc)))
                reply = fallback_reply(
                    session.fields,
                    need,
                    self.store,
                    lead_id,
                    session.error_streak,
                    slot_rejected,
                )
            reply = safe_reply(reply)

            # Защита от галлюцинаций модели: без сохранённой заявки нельзя подтверждать запись.
            if need is not None and looks_like_confirmation(reply):
                log.warning("Модель подтвердила заявку без всех данных — заменяю на вопрос")
                reply = ask_next_step(session.fields, need, self.store, slot_rejected)

        session.add("user", text, self.settings.max_history)
        session.add("assistant", reply, self.settings.max_history)

        try:
            self.vk.send_message(peer_id, reply)
        except VKAPIError as exc:
            log.error("Не удалось отправить сообщение: %s", redact(str(exc)))


def main() -> None:
    settings = Settings.from_env()
    configure_logging(settings.log_level)
    log.info("Старт бота. Модель: %s", settings.model)
    bot = Bot(settings)
    stop = threading.Event()

    def stop_handler(signum, frame):  # noqa: ARG001
        log.info("Остановка по сигналу %s", signum)
        stop.set()

    signal.signal(signal.SIGINT, stop_handler)
    signal.signal(signal.SIGTERM, stop_handler)

    while not stop.is_set():
        try:
            bot.vk.listen(bot.handle, stop)
        except VKAPIError as exc:
            log.error("Long Poll перезапуск: %s", redact(str(exc)))
            if not stop.wait(5):
                continue
        except Exception as exc:  # noqa: BLE001
            log.error("Неожиданная ошибка цикла: %s", redact(str(exc)))
            stop.wait(5)


if __name__ == "__main__":
    main()
