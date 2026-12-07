"""Короткоживущие сессии диалога. Персональные данные не пишутся в логи."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from threading import RLock
from typing import Any


@dataclass
class Session:
    peer_id: int
    fields: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, str]] = field(default_factory=list)
    saved_lead_id: str | None = None
    error_streak: int = 0
    last_activity: float = field(default_factory=time.time)

    def add(self, role: str, content: str, max_history: int) -> None:
        self.history.append({"role": role, "content": content})
        if len(self.history) > max_history:
            self.history = self.history[-max_history:]
        self.last_activity = time.time()

    @property
    def expired(self, ttl_seconds: int) -> bool:
        return time.time() - self.last_activity > ttl_seconds


class SessionStore:
    def __init__(self, ttl_minutes: int, max_history: int, max_sessions: int = 500) -> None:
        self.ttl = ttl_minutes * 60
        self.max_history = max_history
        self.max_sessions = max_sessions
        self._lock = RLock()
        self._sessions: dict[int, Session] = {}

    def get(self, peer_id: int) -> Session:
        with self._lock:
            now = time.time()
            expired = [k for k, s in self._sessions.items() if now - s.last_activity > self.ttl]
            for key in expired:
                self._sessions.pop(key, None)

            session = self._sessions.get(peer_id)
            if session is None:
                session = Session(peer_id=peer_id)
                if len(self._sessions) >= self.max_sessions:
                    oldest = min(self._sessions, key=lambda k: self._sessions[k].last_activity)
                    self._sessions.pop(oldest, None)
                self._sessions[peer_id] = session
            return session
