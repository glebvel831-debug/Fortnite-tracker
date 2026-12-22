from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from database import Database, now_iso
from fortnite_api import FortniteAPI, FortniteAPIError, ShopItem

log = logging.getLogger(__name__)
_lock = asyncio.Lock()


def format_date(value: str | None) -> str:
    if not value:
        return datetime.now(timezone.utc).strftime("%d.%m.%Y")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%d.%m.%Y")
    except ValueError:
        return value[:10]


def format_message(name: str, price: int, date_text: str, prev: str = "") -> str:
    prev_line = f"\n\n🕓 Последний раз был в магазине: {format_date(prev)}" if prev else ""
    return (
        "🎉 <b>НАЙДЕН НУЖНЫЙ СКИН!</b>\n\n"
        f"🔥 Название: <b>{html.escape(name)}</b>\n\n"
        f"💎 Цена: <b>{price:,}</b> V-Bucks\n\n"
        "🛒 Статус: Сейчас в магазине Fortnite!\n\n"
        f"📅 Дата появления: {date_text}"
        f"{prev_line}"
    ).replace(",", " ")


async def _send(bot: Bot, db: Database, fortnite: FortniteAPI, sub: dict, item: ShopItem, appearance: str) -> bool:
    uid = sub["user_id"]
    when = item.in_date or appearance
    prev = item.prev_seen.get(sub["cosmetic_id"])
    if prev is None:  # история не пришла вместе с магазином — запрашиваем отдельно
        prev = await fortnite.get_previous_seen(sub["cosmetic_id"], when)
    text = format_message(sub["name"], item.price, format_date(when), prev)
    image = sub.get("image_url") or item.image
    silent = bool(sub["silent"])
    for _ in range(2):
        try:
            if sub["with_image"] and image:
                try:
                    await bot.send_photo(uid, image, caption=text, disable_notification=silent)
                    return True
                except TelegramBadRequest as e:
                    log.warning("Не удалось отправить фото (%s), отправляю текстом", e)
            await bot.send_message(uid, text, disable_notification=silent)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except TelegramForbiddenError:
            log.info("Пользователь %s заблокировал бота — уведомления отключены", uid)
            await db.update_settings(uid, notifications_on=0)
            return False
        except TelegramAPIError as e:
            log.error("Ошибка Telegram при отправке %s: %s", uid, e)
            return False
    return False


async def check_shop(bot: Bot, db: Database, fortnite: FortniteAPI) -> None:
    """Одна проверка магазина. Вызывается планировщиком каждые N минут."""
    if _lock.locked():
        log.warning("Предыдущая проверка ещё идёт — пропускаю")
        return
    async with _lock:
        stamp = now_iso()
        await db.set_meta("last_check", stamp)
        try:
            shop = await fortnite.get_shop(language="en", force=True)
        except FortniteAPIError as e:
            log.error("Не удалось получить магазин: %s", e)
            await db.set_meta("last_error", str(e)[:300])
            return
        if not shop.items:
            # Пустой ответ считаем сбоем, иначе все «появления» сбросятся и придут дубли.
            log.warning("API вернул пустой магазин")
            await db.set_meta("last_error", "Пустой ответ магазина")
            return
        await db.set_meta("last_success", stamp)
        await db.set_meta("last_error", "")

        present: dict[str, ShopItem] = {}
        for it in sorted(shop.items, key=lambda i: i.is_bundle):  # отдельные предметы приоритетнее наборов
            for cid in it.item_ids:
                present.setdefault(cid, it)

        streaks = await db.sync_presence(set(present))
        await db.touch_last_seen(present.keys(), datetime.now(timezone.utc).strftime("%Y-%m-%d"))

        sent = 0
        for sub in await db.subscribers_for(set(present)):
            cid, uid = sub["cosmetic_id"], sub["user_id"]
            appearance = streaks[cid]
            if await db.was_notified(uid, cid, appearance):
                continue
            if await _send(bot, db, fortnite, sub, present[cid], appearance):
                await db.mark_notified(uid, cid, appearance)
                sent += 1
            await asyncio.sleep(0.05)  # лимиты Telegram
        log.info("Проверка завершена: %d предметов в магазине, отправлено уведомлений: %d", len(present), sent)
