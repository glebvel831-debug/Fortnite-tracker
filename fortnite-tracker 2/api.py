"""FastAPI backend для Mini App. Общая БД и общий клиент Fortnite API с ботом."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config import Settings
from database import Database
from fortnite_api import FortniteAPI, FortniteAPIError

log = logging.getLogger(__name__)
ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
DIST_DIR = Path(__file__).parent / "webapp" / "dist"      # собранная React-версия (если есть)
LITE_DIR = Path(__file__).parent / "webapp" / "lite"      # версия без сборки


def verify_init_data(init_data: str, bot_token: str, max_age: int) -> dict:
    """Проверка подписи Telegram initData (HMAC-SHA256). Возвращает объект user или бросает ValueError."""
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", None)
    if not received:
        raise ValueError("нет подписи hash")
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise ValueError("неверная подпись")
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        raise ValueError("неверный auth_date")
    if time.time() - auth_date > max_age:
        raise ValueError("данные авторизации устарели")
    try:
        user = json.loads(pairs["user"])
        int(user["id"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("нет данных пользователя")
    return user


class TrackBody(BaseModel):
    cosmetic_id: str = Field(pattern=ID_RE.pattern)


class SettingsBody(BaseModel):
    notifications_on: bool | None = None
    with_image: bool | None = None
    silent: bool | None = None
    language: Literal["ru", "en"] | None = None
    refresh_seconds: int | None = Field(default=None, ge=15, le=3600)


def public_settings(u: dict) -> dict:
    return {
        "notifications_on": bool(u["notifications_on"]),
        "with_image": bool(u["with_image"]),
        "silent": bool(u["silent"]),
        "language": u["language"],
        "refresh_seconds": int(u["refresh_seconds"]),
    }


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def create_app(settings: Settings, db: Database, fortnite: FortniteAPI) -> FastAPI:
    app = FastAPI(title="Fortnite Tracker API", docs_url=None, redoc_url=None, openapi_url=None)
    api = APIRouter(prefix="/api")

    async def auth(authorization: str = Header(default="")) -> dict:
        scheme, _, raw = authorization.partition(" ")
        if scheme.lower() != "tma" or not raw:
            raise HTTPException(401, "Откройте приложение из Telegram")
        try:
            tg_user = verify_init_data(raw, settings.bot_token, settings.initdata_max_age)
        except ValueError as e:
            log.warning("initData отклонён: %s", e)
            raise HTTPException(401, f"Ошибка авторизации: {e}")
        uid = int(tg_user["id"])
        await db.upsert_user(uid, tg_user.get("username"), tg_user.get("language_code"))
        user = await db.get_user(uid)
        assert user
        return user

    async def shop_ids(lang: str) -> set[str] | None:
        try:
            shop = await fortnite.get_shop(language=lang)
        except FortniteAPIError:
            return None
        return {i for it in shop.items for i in it.item_ids}

    @app.get("/health")
    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True}

    @api.get("/me")
    async def me(user: dict = Depends(auth)) -> dict:
        last_check = await db.get_meta("last_check") or None
        last_success = await db.get_meta("last_success") or None
        error = await db.get_meta("last_error") or None
        interval = settings.check_interval_minutes
        status = "pending"
        if last_success:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(last_success)).total_seconds()
            status = "error" if (error or age > interval * 180) else "ok"
        elif error:
            status = "error"
        return {
            "id": user["user_id"],
            "settings": public_settings(user),
            "tracked_count": await db.count_tracked(user["user_id"]),
            "monitoring": {
                "status": status,
                "last_check": last_check,
                "last_success": last_success,
                "interval_minutes": interval,
                "error": error,
            },
        }

    @api.get("/shop")
    async def shop(user: dict = Depends(auth)) -> dict:
        try:
            data = await fortnite.get_shop(language=user["language"])
        except FortniteAPIError as e:
            log.error("/api/shop: %s", e)
            raise HTTPException(502, "Fortnite API временно недоступен")
        tracked = {t["cosmetic_id"] for t in await db.list_tracked(user["user_id"])}
        items = []
        for it in data.items:
            d = asdict(it)
            d["tracked"] = any(i in tracked for i in it.item_ids)
            items.append(d)
        return {"date": data.date, "updated_at": _iso(data.fetched_at), "items": items}

    @api.get("/search")
    async def search(q: str = "", user: dict = Depends(auth)) -> list[dict]:
        q = q.strip()[:60]
        if len(q) < 2:
            return []
        try:
            results = await fortnite.search(q, language=user["language"], limit=24)
        except FortniteAPIError as e:
            log.error("/api/search: %s", e)
            raise HTTPException(502, "Поиск временно недоступен")
        tracked = {t["cosmetic_id"] for t in await db.list_tracked(user["user_id"])}
        in_shop = await shop_ids(user["language"]) or set()
        for r in results:
            r["tracked"] = r["id"] in tracked
            r["in_shop"] = r["id"] in in_shop
        return results

    @api.get("/tracked")
    async def tracked(user: dict = Depends(auth)) -> list[dict]:
        rows = await db.list_tracked(user["user_id"])
        in_shop = await shop_ids(user["language"]) or set()
        for r in rows:
            r["in_shop"] = r["cosmetic_id"] in in_shop
        return rows

    @api.post("/tracked", status_code=201)
    async def add(body: TrackBody, user: dict = Depends(auth)) -> dict:
        try:
            cos = await fortnite.get_cosmetic(body.cosmetic_id, language="en")
        except FortniteAPIError as e:
            log.error("/api/tracked add: %s", e)
            raise HTTPException(502, "Fortnite API временно недоступен")
        if not cos:
            raise HTTPException(404, "Предмет не найден")
        created = await db.add_tracked(user["user_id"], cos)
        return {"added": created, "item": cos}

    @api.delete("/tracked/{cosmetic_id}")
    async def remove(cosmetic_id: str, user: dict = Depends(auth)) -> dict:
        if not ID_RE.match(cosmetic_id):
            raise HTTPException(400, "Неверный идентификатор")
        return {"removed": await db.remove_tracked_by_cosmetic(user["user_id"], cosmetic_id)}

    @api.put("/settings")
    async def update_settings(body: SettingsBody, user: dict = Depends(auth)) -> dict:
        data = body.model_dump(exclude_none=True)
        for k in ("notifications_on", "with_image", "silent"):
            if k in data:
                data[k] = int(data[k])
        await db.update_settings(user["user_id"], **data)
        fresh = await db.get_user(user["user_id"])
        assert fresh
        return public_settings(fresh)

    if not settings.webapp_url:
        # Mini App выключено: открыт только адрес для проверки хостингом
        @app.get("/")
        async def root() -> dict:
            return {"ok": True, "service": "fortnite-tracker"}

        return app

    app.include_router(api)
    web_dir = DIST_DIR if (DIST_DIR / "index.html").exists() else LITE_DIR
    if (web_dir / "index.html").exists():
        log.info("Mini App раздаётся из %s", web_dir)
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="webapp")
    else:
        log.warning("Файлы Mini App не найдены")
    return app
