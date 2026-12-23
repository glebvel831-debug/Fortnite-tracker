from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    bot_token: str
    webapp_url: str
    db_path: str
    fortnite_api_key: str
    check_interval_minutes: int
    api_host: str
    api_port: int
    initdata_max_age: int
    log_level: str


def _int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        raise SystemExit(f"Переменная {name} должна быть числом, а не {raw!r}")


def load_settings() -> Settings:
    token = os.getenv("BOT_TOKEN", "").strip()
    if ":" not in token:
        raise SystemExit(
            "BOT_TOKEN не задан или имеет неверный формат. "
            "Скопируйте .env.example в .env и вставьте токен от @BotFather."
        )
    webapp_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
    if webapp_url and not webapp_url.startswith("https://"):
        raise SystemExit("WEBAPP_URL должен начинаться с https:// (требование Telegram).")
    return Settings(
        bot_token=token,
        webapp_url=webapp_url,
        db_path=os.getenv("DB_PATH", "data/tracker.db").strip() or "data/tracker.db",
        fortnite_api_key=os.getenv("FORTNITE_API_KEY", "").strip(),
        check_interval_minutes=_int("CHECK_INTERVAL_MINUTES", 5),
        # Хостинги сообщают порт через переменную PORT — тогда слушаем все адреса
        api_host=os.getenv("API_HOST", "").strip() or ("0.0.0.0" if os.getenv("PORT") else "127.0.0.1"),
        api_port=_int("PORT", 0) or _int("API_PORT", 8000),
        initdata_max_age=_int("INITDATA_MAX_AGE", 86400),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )
