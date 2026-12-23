from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import aiosqlite

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id          INTEGER PRIMARY KEY,
    username         TEXT,
    notifications_on INTEGER NOT NULL DEFAULT 1,
    with_image       INTEGER NOT NULL DEFAULT 1,
    silent           INTEGER NOT NULL DEFAULT 0,
    language         TEXT    NOT NULL DEFAULT 'ru',
    refresh_seconds  INTEGER NOT NULL DEFAULT 60,
    created_at       TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS tracked (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    cosmetic_id TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    image_url   TEXT    NOT NULL DEFAULT '',
    type        TEXT    NOT NULL DEFAULT '',
    rarity      TEXT    NOT NULL DEFAULT '',
    last_seen   TEXT,
    added_at    TEXT    NOT NULL,
    UNIQUE(user_id, cosmetic_id)
);
CREATE INDEX IF NOT EXISTS idx_tracked_cosmetic ON tracked(cosmetic_id);
-- История уведомлений: одно появление скина (streak) = одно уведомление
CREATE TABLE IF NOT EXISTS notified (
    user_id     INTEGER NOT NULL,
    cosmetic_id TEXT    NOT NULL,
    appearance  TEXT    NOT NULL,
    sent_at     TEXT    NOT NULL,
    PRIMARY KEY (user_id, cosmetic_id, appearance)
);
-- Какие предметы сейчас находятся в магазине и когда мы впервые это заметили
CREATE TABLE IF NOT EXISTS presence (
    cosmetic_id  TEXT PRIMARY KEY,
    streak_start TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SETTING_FIELDS = {"notifications_on", "with_image", "silent", "language", "refresh_seconds"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._db: aiosqlite.Connection | None = None

    async def init(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA foreign_keys=ON")
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        log.info("База данных готова: %s", self.path)

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    # ---- низкоуровневые помощники -------------------------------------
    async def _all(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        assert self._db
        async with self._db.execute(sql, tuple(params)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def _one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = await self._all(sql, params)
        return rows[0] if rows else None

    async def _exec(self, sql: str, params: Iterable[Any] = ()) -> int:
        assert self._db
        cur = await self._db.execute(sql, tuple(params))
        await self._db.commit()
        n = cur.rowcount
        await cur.close()
        return n

    # ---- пользователи --------------------------------------------------
    async def upsert_user(self, user_id: int, username: str | None, language_code: str | None) -> None:
        lang = "en" if (language_code or "").lower().startswith("en") else "ru"
        await self._exec(
            "INSERT INTO users(user_id, username, language, created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username",
            (user_id, username, lang, now_iso()),
        )

    async def get_user(self, user_id: int) -> dict | None:
        return await self._one("SELECT * FROM users WHERE user_id=?", (user_id,))

    async def update_settings(self, user_id: int, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in SETTING_FIELDS and v is not None}
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        await self._exec(f"UPDATE users SET {cols} WHERE user_id=?", (*fields.values(), user_id))

    # ---- список отслеживания --------------------------------------------
    async def add_tracked(self, user_id: int, cos: dict) -> bool:
        n = await self._exec(
            "INSERT OR IGNORE INTO tracked(user_id, cosmetic_id, name, image_url, type, rarity, last_seen, added_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                user_id,
                cos["id"],
                cos["name"],
                cos.get("image") or "",
                cos.get("type") or "",
                cos.get("rarity_key") or "",
                cos.get("last_seen"),
                now_iso(),
            ),
        )
        return n > 0

    async def remove_tracked(self, user_id: int, row_id: int) -> bool:
        return await self._exec("DELETE FROM tracked WHERE id=? AND user_id=?", (row_id, user_id)) > 0

    async def remove_tracked_by_cosmetic(self, user_id: int, cosmetic_id: str) -> bool:
        return await self._exec(
            "DELETE FROM tracked WHERE cosmetic_id=? AND user_id=?", (cosmetic_id, user_id)
        ) > 0

    async def list_tracked(self, user_id: int) -> list[dict]:
        return await self._all("SELECT * FROM tracked WHERE user_id=? ORDER BY added_at DESC, id DESC", (user_id,))

    async def count_tracked(self, user_id: int) -> int:
        row = await self._one("SELECT COUNT(*) AS n FROM tracked WHERE user_id=?", (user_id,))
        return int(row["n"]) if row else 0

    async def is_tracked(self, user_id: int, cosmetic_id: str) -> bool:
        return await self._one(
            "SELECT 1 AS x FROM tracked WHERE user_id=? AND cosmetic_id=?", (user_id, cosmetic_id)
        ) is not None

    # ---- проверка магазина -----------------------------------------------
    async def set_last_seen(self, cosmetic_id: str, day: str) -> None:
        await self._exec("UPDATE tracked SET last_seen=? WHERE cosmetic_id=? AND last_seen IS NULL", (day, cosmetic_id))

    async def sync_presence(self, present: set[str]) -> dict[str, str]:
        """Обновляет таблицу «что сейчас в магазине». Возвращает {cosmetic_id: streak_start}."""
        assert self._db
        rows = await self._all("SELECT cosmetic_id, streak_start FROM presence")
        current = {r["cosmetic_id"]: r["streak_start"] for r in rows}
        stamp = now_iso()
        for cid in present - current.keys():
            current[cid] = stamp
            await self._db.execute("INSERT OR IGNORE INTO presence(cosmetic_id, streak_start) VALUES(?,?)", (cid, stamp))
        for cid in current.keys() - present:
            await self._db.execute("DELETE FROM presence WHERE cosmetic_id=?", (cid,))
        await self._db.commit()
        return {cid: current[cid] for cid in present}

    async def touch_last_seen(self, cosmetic_ids: Iterable[str], day: str) -> None:
        assert self._db
        await self._db.executemany(
            "UPDATE tracked SET last_seen=? WHERE cosmetic_id=?", [(day, cid) for cid in cosmetic_ids]
        )
        await self._db.commit()

    async def subscribers_for(self, cosmetic_ids: set[str]) -> list[dict]:
        rows = await self._all(
            "SELECT t.user_id, t.cosmetic_id, t.name, t.image_url, u.with_image, u.silent "
            "FROM tracked t JOIN users u ON u.user_id = t.user_id WHERE u.notifications_on = 1"
        )
        return [r for r in rows if r["cosmetic_id"] in cosmetic_ids]

    async def was_notified(self, user_id: int, cosmetic_id: str, appearance: str) -> bool:
        return await self._one(
            "SELECT 1 AS x FROM notified WHERE user_id=? AND cosmetic_id=? AND appearance=?",
            (user_id, cosmetic_id, appearance),
        ) is not None

    async def mark_notified(self, user_id: int, cosmetic_id: str, appearance: str) -> None:
        await self._exec(
            "INSERT OR IGNORE INTO notified(user_id, cosmetic_id, appearance, sent_at) VALUES(?,?,?,?)",
            (user_id, cosmetic_id, appearance, now_iso()),
        )

    # ---- meta --------------------------------------------------------------
    async def set_meta(self, key: str, value: str) -> None:
        await self._exec(
            "INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    async def get_meta(self, key: str, default: str = "") -> str:
        row = await self._one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default
