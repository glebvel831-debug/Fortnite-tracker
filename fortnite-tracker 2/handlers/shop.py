from __future__ import annotations

import asyncio
import html
import logging
import math
from datetime import datetime, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InputMediaPhoto, Message, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import Settings
from database import Database
from fortnite_api import FortniteAPI, FortniteAPIError, ShopItem

log = logging.getLogger(__name__)
router = Router()
PAGE = 10  # предметов на странице (один альбом Telegram = до 10 фото)

# (chat_id, id сообщения с кнопками) -> id сообщений альбома, чтобы убирать старую страницу
_albums: dict[tuple[int, int], list[int]] = {}


def _day(day: str) -> str:
    return f"{day[8:10]}.{day[5:7]}.{day[:4]}"


async def _previous(fortnite: FortniteAPI, it: ShopItem) -> str | None:
    """'YYYY-MM-DD' — предыдущее появление, '' — раньше не было, None — нет данных."""
    if it.is_bundle or not it.cosmetic_id:
        return None
    if it.cosmetic_id in it.prev_seen:
        return it.prev_seen[it.cosmetic_id]
    when = (it.in_date or "")[:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return await fortnite.get_previous_seen(it.cosmetic_id, when)


def _caption(it: ShopItem, tracked: bool, prev: str | None) -> str:
    if it.is_bundle:
        when = "📦 Набор"
    elif prev:
        when = f"🕓 Последний раз был: <b>{_day(prev)}</b>"
    elif prev == "":
        when = "🆕 Раньше в магазине не было"
    else:
        when = "🕓 Последний раз был: нет данных"
    price = f"{it.price:,}".replace(",", " ")
    star = "⭐ " if tracked else ""
    return f"{star}<b>{html.escape(it.name)}</b>\n💎 {price} V-Bucks · {html.escape(it.category)}\n{when}"


async def send_page(
    bot: Bot, chat_id: int, db: Database, fortnite: FortniteAPI, settings: Settings, uid: int, page: int
) -> None:
    user = await db.get_user(uid)
    shop = await fortnite.get_shop(language=user["language"] if user else "en")
    tracked = {t["cosmetic_id"] for t in await db.list_tracked(uid)}
    pages = max(1, math.ceil(len(shop.items) / PAGE))
    page = min(max(page, 0), pages - 1)
    chunk = shop.items[page * PAGE : (page + 1) * PAGE]

    await bot.send_chat_action(chat_id, "upload_photo")
    prevs = await asyncio.gather(*[_previous(fortnite, it) for it in chunk])
    with_photo: list[tuple[ShopItem, str]] = []
    no_photo: list[str] = []
    for it, prev in zip(chunk, prevs):
        cap = _caption(it, any(i in tracked for i in it.item_ids), prev)
        (with_photo if it.image else no_photo).append((it, cap) if it.image else cap)  # type: ignore[arg-type]

    ids: list[int] = []
    if len(with_photo) >= 2:
        try:
            msgs = await bot.send_media_group(
                chat_id, [InputMediaPhoto(media=it.image, caption=cap, parse_mode="HTML") for it, cap in with_photo]
            )
            ids = [m.message_id for m in msgs]
            with_photo = []
        except TelegramBadRequest as e:
            log.warning("Альбом не отправился (%s) — отправляю по одному", e)
    for it, cap in with_photo:  # одиночные фото или запасной вариант
        try:
            m = await bot.send_photo(chat_id, it.image, caption=cap, parse_mode="HTML")
        except TelegramBadRequest:
            m = await bot.send_message(chat_id, cap)
        ids.append(m.message_id)

    day = (shop.date or datetime.now(timezone.utc).isoformat())[:10]
    text = (
        f"🛒 <b>Магазин Fortnite</b> — {day}\n"
        f"Страница {page + 1} из {pages} · всего предложений: {len(shop.items)} · ⭐ — ваши скины"
    )
    if no_photo:
        text += "\n\nБез картинки:\n\n" + "\n\n".join(no_photo)
    b = InlineKeyboardBuilder()
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ Назад", callback_data=f"shop:{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="Вперёд ▶️", callback_data=f"shop:{page + 1}"))
    if nav:
        b.row(*nav)
    if settings.webapp_url:
        b.row(InlineKeyboardButton(text="🎮 Открыть в приложении", web_app=WebAppInfo(url=settings.webapp_url)))
    nav_msg = await bot.send_message(chat_id, text, reply_markup=b.as_markup())
    _albums[(chat_id, nav_msg.message_id)] = ids


@router.message(Command("shop"))
async def cmd_shop(message: Message, bot: Bot, db: Database, fortnite: FortniteAPI, settings: Settings) -> None:
    try:
        await send_page(bot, message.chat.id, db, fortnite, settings, message.from_user.id, 0)
    except FortniteAPIError as e:
        log.error("/shop: %s", e)
        await message.answer("⚠️ Не удалось получить магазин. Попробуйте чуть позже.")


@router.callback_query(F.data == "menu:shop")
async def menu_shop(cb: CallbackQuery, bot: Bot, db: Database, fortnite: FortniteAPI, settings: Settings) -> None:
    await cb.answer("Загружаю магазин…")
    if not cb.message:
        return
    try:
        await send_page(bot, cb.message.chat.id, db, fortnite, settings, cb.from_user.id, 0)
    except FortniteAPIError as e:
        log.error("menu:shop: %s", e)
        await cb.message.answer("⚠️ Не удалось получить магазин. Попробуйте чуть позже.")


@router.callback_query(F.data.startswith("shop:"))
async def shop_page(cb: CallbackQuery, bot: Bot, db: Database, fortnite: FortniteAPI, settings: Settings) -> None:
    try:
        page = int((cb.data or "").split(":")[1])
    except ValueError:
        await cb.answer()
        return
    if not cb.message:
        await cb.answer()
        return
    await cb.answer("Загружаю…")
    chat_id = cb.message.chat.id
    try:
        await send_page(bot, chat_id, db, fortnite, settings, cb.from_user.id, page)
    except FortniteAPIError:
        await cb.message.answer("⚠️ Магазин временно недоступен.")
        return
    # убираем предыдущую страницу (альбом + сообщение с кнопками)
    old = _albums.pop((chat_id, cb.message.message_id), [])
    try:
        await bot.delete_messages(chat_id, old + [cb.message.message_id])
    except TelegramAPIError:
        pass
