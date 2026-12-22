from __future__ import annotations

import html
import logging
import math
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import Settings
from database import Database
from fortnite_api import FortniteAPI, FortniteAPIError

log = logging.getLogger(__name__)
router = Router()
PAGE = 20


async def render(db: Database, fortnite: FortniteAPI, settings: Settings, uid: int, page: int) -> tuple[str, InlineKeyboardMarkup]:
    user = await db.get_user(uid)
    shop = await fortnite.get_shop(language=user["language"] if user else "en")
    tracked = {t["cosmetic_id"] for t in await db.list_tracked(uid)}
    pages = max(1, math.ceil(len(shop.items) / PAGE))
    page = min(max(page, 0), pages - 1)
    lines = []
    for it in shop.items[page * PAGE : (page + 1) * PAGE]:
        star = "⭐ " if any(i in tracked for i in it.item_ids) else ""
        prev = it.prev_seen.get(it.cosmetic_id or "") if it.cosmetic_id else ""
        was = f"\n      🕓 был: {prev[8:10]}.{prev[5:7]}.{prev[:4]}" if prev else ""
        lines.append(f"{star}<b>{html.escape(it.name)}</b> — {it.price} 💎 <i>({html.escape(it.category)})</i>{was}")
    day = (shop.date or datetime.now(timezone.utc).isoformat())[:10]
    text = (
        f"🛒 <b>Магазин Fortnite</b> — {day}\n"
        f"Предложений: {len(shop.items)} · ⭐ — ваши скины\n\n" + "\n".join(lines)
    )
    b = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"shop:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="shop:noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"shop:{page + 1}"))
    b.row(*nav)
    if settings.webapp_url:
        b.row(InlineKeyboardButton(text="🎮 Открыть в приложении", web_app=WebAppInfo(url=settings.webapp_url)))
    return text, b.as_markup()


@router.message(Command("shop"))
async def cmd_shop(message: Message, db: Database, fortnite: FortniteAPI, settings: Settings) -> None:
    try:
        text, kb = await render(db, fortnite, settings, message.from_user.id, 0)
    except FortniteAPIError as e:
        log.error("/shop: %s", e)
        await message.answer("⚠️ Не удалось получить магазин. Попробуйте чуть позже.")
        return
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "menu:shop")
async def menu_shop(cb: CallbackQuery, db: Database, fortnite: FortniteAPI, settings: Settings) -> None:
    if cb.message:
        try:
            text, kb = await render(db, fortnite, settings, cb.from_user.id, 0)
            await cb.message.answer(text, reply_markup=kb)
        except FortniteAPIError as e:
            log.error("menu:shop: %s", e)
            await cb.message.answer("⚠️ Не удалось получить магазин. Попробуйте чуть позже.")
    await cb.answer()


@router.callback_query(F.data.startswith("shop:"))
async def shop_page(cb: CallbackQuery, db: Database, fortnite: FortniteAPI, settings: Settings) -> None:
    arg = (cb.data or "").split(":")[1]
    if arg == "noop" or not cb.message:
        await cb.answer()
        return
    try:
        text, kb = await render(db, fortnite, settings, cb.from_user.id, int(arg))
        await cb.message.edit_text(text, reply_markup=kb)
    except FortniteAPIError:
        await cb.answer("Магазин временно недоступен", show_alert=True)
        return
    except (TelegramBadRequest, ValueError):
        pass
    await cb.answer()
