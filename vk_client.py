"""VK API + Long Poll для сообщества."""

from __future__ import annotations

import logging
import secrets
import time
from collections import deque
from typing import Callable

import requests

from security import redact

log = logging.getLogger("vk")

MAX_MESSAGE_CHARS = 3900


class VKAPIError(RuntimeError):
    pass


class VKClient:
    def __init__(self, token: str, version: str, group_id: int | None) -> None:
        self._token = token
        self._version = version
        self._group_id = group_id
        self._session = requests.Session()

    def _api(self, method: str, params: dict) -> dict:
        payload = {
            **params,
            "access_token": self._token,
            "v": self._version,
        }
        try:
            response = self._session.get(
                f"https://api.vk.com/method/{method}",
                params=payload,
                timeout=(5, 15),
            )
        except requests.RequestException as exc:
            log.warning("VK API недоступен: %s", redact(str(exc)))
            raise VKAPIError("Не удалось вызвать VK API") from exc

        if response.status_code != 200:
            log.warning("VK API HTTP %s: %s", response.status_code, redact(response.text[:300]))
            raise VKAPIError("Ошибка VK API")

        try:
            data = response.json()
        except ValueError as exc:
            raise VKAPIError("Некорректный ответ VK API") from exc

        if "error" in data:
            error = data["error"]
            code = error.get("error_code", "?")
            message = redact(str(error.get("error_msg", "")))[:200]
            log.warning("VK API error %s: %s", code, message)
            raise VKAPIError(f"Ошибка VK API ({code})")
        return data.get("response", {})

    def resolve_group_id(self) -> int:
        if self._group_id:
            return self._group_id
        response = self._api("groups.getById", {})
        if isinstance(response, list) and response:
            self._group_id = int(response[0]["id"])
        elif isinstance(response, dict) and "id" in response:
            self._group_id = int(response["id"])
        else:
            raise VKAPIError("Не удалось определить ID сообщества. Заполните VK_GROUP_ID в .env")
        return self._group_id

    def get_long_poll_server(self) -> dict:
        group_id = self.resolve_group_id()
        response = self._api("groups.getLongPollServer", {"group_id": group_id})
        required = ("key", "server", "ts")
        if not all(k in response for k in required):
            raise VKAPIError("Не удалось получить Long Poll сервер")
        return {"key": response["key"], "server": response["server"], "ts": response["ts"]}

    def send_message(self, peer_id: int, text: str) -> None:
        chunks = self._split(text)
        for chunk in chunks:
            self._api(
                "messages.send",
                {
                    "peer_id": peer_id,
                    "message": chunk,
                    "random_id": secrets.randbelow(2**31),
                },
            )
            if len(chunks) > 1:
                time.sleep(0.35)

    @staticmethod
    def _split(text: str) -> list[str]:
        if len(text) <= MAX_MESSAGE_CHARS:
            return [text]
        chunks = []
        rest = text
        while rest:
            if len(rest) <= MAX_MESSAGE_CHARS:
                chunks.append(rest)
                break
            border = rest.rfind("\n", 0, MAX_MESSAGE_CHARS)
            if border < MAX_MESSAGE_CHARS // 2:
                border = MAX_MESSAGE_CHARS
            chunks.append(rest[:border].rstrip())
            rest = rest[border:].lstrip()
        return chunks

    def _listen_polling(
        self,
        handler: Callable[[int, str], None],
        stop_event,
    ) -> None:
        """Резервный транспорт: опрос api.vk.com, если lp.vk.com недоступен (например, сбой DNS)."""
        seen: deque[int] = deque()
        seen_set: set[int] = set()

        def remember(message_id: int) -> bool:
            if message_id in seen_set:
                return False
            seen.append(message_id)
            seen_set.add(message_id)
            while len(seen) > 1000:
                seen_set.discard(seen.popleft())
            return True

        log.info("Резервный опрос VK API запущен")
        while not stop_event.is_set():
            try:
                conversations = self._api("messages.getConversations", {"count": 20})
            except VKAPIError:
                stop_event.wait(5)
                continue

            for item in conversations.get("items", []):
                conversation = item.get("conversation", {})
                peer = conversation.get("peer", {})
                peer_id = peer.get("id")
                last_id = conversation.get("last_message_id")
                if not peer_id or (last_id is not None and last_id in seen_set):
                    continue
                try:
                    history = self._api(
                        "messages.getHistory", {"peer_id": int(peer_id), "count": 10}
                    )
                except VKAPIError:
                    continue

                for message in history.get("items", []):
                    message_id = message.get("id")
                    if message_id is None or not remember(int(message_id)):
                        continue
                    if message.get("out") or int(message.get("from_id", 0)) < 0:
                        continue
                    if time.time() - int(message.get("date", 0)) > 600:
                        continue
                    text = message.get("text") or ""
                    if not str(text).strip():
                        continue
                    try:
                        handler(int(peer_id), str(text))
                    except Exception as exc:  # noqa: BLE001
                        log.error("Ошибка обработки сообщения: %s", redact(str(exc)))

            stop_event.wait(4)

    def listen(
        self,
        handler: Callable[[int, str], None],
        stop_event,
    ) -> None:
        server_info = self.get_long_poll_server()
        server = server_info["server"]
        key = server_info["key"]
        ts = server_info["ts"]
        now = lambda: int(time.time())

        log.info("Long Poll запущен")
        failures = 0
        while not stop_event.is_set():
            try:
                response = self._session.get(
                    server,
                    params={
                        "act": "a_check",
                        "key": key,
                        "ts": ts,
                        "wait": 25,
                        "mode": 2,
                        "version": 3,
                    },
                    timeout=(5, 35),
                )
                if response.status_code != 200:
                    log.warning("Long Poll HTTP %s", response.status_code)
                    failures += 1
                    if failures >= 3:
                        self._listen_polling(handler, stop_event)
                        return
                    time.sleep(2)
                    continue
                data = response.json()
            except requests.RequestException as exc:
                failures += 1
                log.warning("Long Poll сетевая ошибка (%s): %s", failures, redact(str(exc)))
                if failures >= 3:
                    log.warning("Long Poll недоступен — переключаюсь на опрос VK API")
                    self._listen_polling(handler, stop_event)
                    return
                time.sleep(3)
                continue
            except ValueError:
                failures += 1
                log.warning("Long Poll вернул не JSON")
                if failures >= 3:
                    self._listen_polling(handler, stop_event)
                    return
                time.sleep(3)
                continue

            failures = 0

            if "failed" in data:
                code = data["failed"]
                if code == 1:
                    ts = data.get("ts", ts)
                else:
                    server_info = self.get_long_poll_server()
                    server, key, ts = (
                        server_info["server"],
                        server_info["key"],
                        server_info["ts"],
                    )
                time.sleep(1)
                continue

            ts = data.get("ts", ts)
            for update in data.get("updates", []):
                if update.get("type") != "message_new":
                    continue
                obj = update.get("object") or {}
                message = obj.get("message", obj)
                if message.get("out") or int(message.get("from_id", 0)) < 0:
                    continue
                if now() - int(message.get("date", 0)) > 600:
                    continue
                text = message.get("text") or ""
                peer_id = int(message.get("peer_id", 0))
                if not peer_id or not str(text).strip():
                    continue
                try:
                    handler(peer_id, str(text))
                except Exception as exc:  # noqa: BLE001 — изолируем обработку сообщения
                    log.error("Ошибка обработки сообщения: %s", redact(str(exc)))
