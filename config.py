"""Конфигурация бота. Секреты читаются только из окружения/.env, в код не вшиваются."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def load_dotenv(path: Path | None = None) -> None:
    """Минимальный загрузчик .env без внешних зависимостей."""
    path = path or (BASE_DIR / ".env")
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


load_dotenv()


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _get_int(name: str, default: int) -> int:
    raw = _get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Параметр {name} должен быть целым числом") from exc


def _required(name: str) -> str:
    value = _get(name)
    if not value:
        raise RuntimeError(
            f"Не задан обязательный параметр {name}. "
            "Скопируйте .env.example в .env и заполните ключи. Подробности — README.md."
        )
    return value


@dataclass(frozen=True)
class Settings:
    vk_token: str
    void_key: str
    group_id: int | None
    admin_notify_peer_id: int | None
    vk_api_version: str
    model: str
    void_base_url: str
    kb_path: Path
    prompt_path: Path
    excel_path: Path
    log_level: str
    rate_limit_per_min: int
    session_ttl_minutes: int
    max_history: int
    request_timeout: int

    @classmethod
    def from_env(cls) -> "Settings":
        group_raw = _get("VK_GROUP_ID")
        group_id = int(group_raw) if group_raw.isdigit() else None
        admin_raw = _get("ADMIN_NOTIFY_PEER_ID")
        admin_notify_peer_id = int(admin_raw) if admin_raw.isdigit() else None

        return cls(
            vk_token=_required("VK_ACCESS_TOKEN"),
            void_key=_required("VOID_API_KEY"),
            group_id=group_id,
            admin_notify_peer_id=admin_notify_peer_id,
            vk_api_version=_get("VK_API_VERSION", "5.199"),
            model=_get("MODEL", "gpt-5.6-luna"),
            void_base_url=_get("VOID_BASE_URL", "https://void-api.tech/v1").rstrip("/"),
            kb_path=BASE_DIR / _get(
                "KB_PATH", "База знаний онлайн-школы «НейроСборка».md"
            ),
            prompt_path=BASE_DIR / _get("SYSTEM_PROMPT_PATH", "system_prompt.md"),
            excel_path=BASE_DIR / _get("EXCEL_PATH", "Заявки_НейроСборка.xlsx"),
            log_level=_get("LOG_LEVEL", "INFO").upper(),
            rate_limit_per_min=_get_int("RATE_LIMIT_PER_MIN", 8),
            session_ttl_minutes=_get_int("SESSION_TTL_MINUTES", 30),
            max_history=_get_int("MAX_HISTORY", 12),
            request_timeout=_get_int("REQUEST_TIMEOUT", 60),
        )
