from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database import Database
from fortnite_api import FortniteAPI, FortniteAPIError
from keyboards import after_card_kb

log = logging.getLogger(__name__)
router = Router()


class Flow(StatesGroup):
    waiting_query = State()


async def prompt_query(target: Message, state: FSMContext, mode: str) -> None:
    await state.set_state(Flow.waiting_query)
    await state.update_data(mode=mode)
    verb = "добавить" if mode == "add" else "найти"
    await target.answer(
        f"✍️ Введите название скина, который хотите {verb}.\n"
        "Можно часть названия, например: <i>Peely</i> или <i>Jonesy</i>.\n\nОтмена — /cancel"
    )


def fmt_day(day: str) -> str:
    """2025-06-10 -> 10.06.2025"""
    return f"{day[8:10]}.{day[5:7]}.{day[:4]}" if len(day) >= 10 else day


async def _shop_ids(fortnite: FortniteAPI) -> set[str]:
    try:
        shop = await fortnite.get_shop(language="en")
    except FortniteAPIError:
        return set()
    return {i for it in shop.items for i in it.item_ids}


async def _in_shop_now(fortnite: FortniteAPI, cosmetic_id: str) -> bool:
    try:
        shop = await fortnite.get_shop(language="en")
    except FortniteAPIError:
        return False
    return any(cosmetic_id in it.item_ids for it in shop.items)


async def show_card(target: Message, state: FSMContext, db: Database, fortnite: FortniteAPI, cand: dict, user_id: int) -> None:
    tracked = await db.is_tracked(user_id, cand["id"])
    await state.update_data(selected=cand)
    lines = [f"🔥 <b>{html.escape(cand['name'])}</b>"]
    meta = " · ".join(x for x in (cand.get("type"), cand.get("rarity")) if x)
    if meta:
        lines.append(f"<i>{html.escape(meta)}</i>")
    if cand.get("description"):
        lines.append(html.escape(cand["description"])[:300])
    if await _in_shop_now(fortnite, cand["id"]):
        lines.append("\n🛒 <b>Сейчас в магазине!</b>")
    elif cand.get("last_seen"):
        lines.append(f"\n📅 Последний раз в магазине: <b>{fmt_day(cand['last_seen'])}</b>")
    else:
        lines.append("\n📅 Последний раз в магазине: нет данных (возможно, ещё не продавался)")
    lines.append("\n✅ Уже в вашем списке" if tracked else "\nДобавить в отслеживание?")
    caption = "\n".join(lines)
    kb = after_card_kb(tracked)
    if cand.get("image"):
        try:
            await target.answer_photo(cand["image"], caption=caption, reply_markup=kb)
            return
        except TelegramBadRequest as e:
            log.warning("Фото не отправлено: %s", e)
    await target.answer(caption, reply_markup=kb)


async def run_search(
    target: Message, state: FSMContext, db: Database, fortnite: FortniteAPI, query: str, mode: str, user_id: int
) -> None:
    user = await db.get_user(user_id)
    lang = user["language"] if user else "ru"
    try:
        found = await fortnite.search(query, language=lang)
    except FortniteAPIError as e:
        log.error("Поиск не удался: %s", e)
        await state.clear()
        await target.answer("⚠️ Не удалось выполнить поиск (Fortnite API недоступен). Попробуйте позже.")
        return
    if len(query.strip()) < 2:
        await state.set_state(Flow.waiting_query)
        await state.update_data(mode=mode)
        await target.answer("Введите хотя бы 2 символа.")
        return
    if not found:
        await state.set_state(Flow.waiting_query)
        await state.update_data(mode=mode)
        await target.answer(f"😕 По запросу «{html.escape(query)}» ничего не найдено. Попробуйте другое название или /cancel.")
        return
    await state.set_state(None)
    await state.update_data(mode=mode, cands=found[:8])
    if len(found) == 1:
        await show_card(target, state, db, fortnite, found[0], user_id)
        return
    in_shop = await _shop_ids(fortnite)
    b = InlineKeyboardBuilder()
    rows = []
    for i, c in enumerate(found[:8]):
        label = c["name"] + (f" ({c['type']})" if c.get("type") else "")
        b.row(InlineKeyboardButton(text=label[:60], callback_data=f"pk:{i}"))
        if c["id"] in in_shop:
            status = "🛒 сейчас в магазине"
        elif c.get("last_seen"):
            status = f"📅 был: {fmt_day(c['last_seen'])}"
        else:
            status = "📅 нет данных о магазине"
        rows.append(f"{i + 1}. <b>{html.escape(c['name'])}</b> — <i>{status}</i>")
    await target.answer(
        f"🔎 Найдено вариантов: {len(found)}. Выберите нужный:\n\n" + "\n".join(rows), reply_markup=b.as_markup()
    )


@router.message(Command("search"))
async def cmd_search(message: Message, command: CommandObject, state: FSMContext, db: Database, fortnite: FortniteAPI) -> None:
    if command.args:
        await run_search(message, state, db, fortnite, command.args, "search", message.from_user.id)
    else:
        await prompt_query(message, state, "search")


@router.callback_query(F.data == "menu:search")
async def menu_search(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.message:
        await prompt_query(cb.message, state, "search")
    await cb.answer()


@router.message(Flow.waiting_query, F.text, ~F.text.startswith("/"))
async def on_query(message: Message, state: FSMContext, db: Database, fortnite: FortniteAPI) -> None:
    mode = (await state.get_data()).get("mode", "search")
    await run_search(message, state, db, fortnite, message.text or "", mode, message.from_user.id)


@router.callback_query(F.data.startswith("pk:"))
async def on_pick(cb: CallbackQuery, state: FSMContext, db: Database, fortnite: FortniteAPI) -> None:
    cands = (await state.get_data()).get("cands") or []
    try:
        cand = cands[int((cb.data or "").split(":")[1])]
    except (ValueError, IndexError):
        await cb.answer("Список устарел. Повторите поиск.", show_alert=True)
        return
    if cb.message:
        await show_card(cb.message, state, db, fortnite, cand, cb.from_user.id)
    await cb.answer()
