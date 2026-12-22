from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from database import Database
from fortnite_api import FortniteAPI, FortniteAPIError
from handlers.search import fmt_day, prompt_query, run_search
from keyboards import list_actions_kb, remove_kb

log = logging.getLogger(__name__)
router = Router()
MAX_BUTTONS = 40


def _chunks(lines: list[str], limit: int = 3800) -> list[str]:
    out, cur, size = [], [], 0
    for line in lines:
        if cur and size + len(line) + 1 > limit:
            out.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        out.append("\n".join(cur))
    return out


async def _strip_keyboard(cb: CallbackQuery) -> None:
    if cb.message:
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass


# ---- добавление ----------------------------------------------------------
@router.message(Command("add"))
async def cmd_add(message: Message, command: CommandObject, state: FSMContext, db: Database, fortnite: FortniteAPI) -> None:
    if command.args:
        await run_search(message, state, db, fortnite, command.args, "add", message.from_user.id)
    else:
        await prompt_query(message, state, "add")


@router.callback_query(F.data == "menu:add")
async def menu_add(cb: CallbackQuery, state: FSMContext) -> None:
    if cb.message:
        await prompt_query(cb.message, state, "add")
    await cb.answer()


@router.callback_query(F.data == "tr:add")
async def confirm_add(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    sel = (await state.get_data()).get("selected")
    if not sel:
        await cb.answer("Сессия устарела. Начните заново: /add", show_alert=True)
        return
    created = await db.add_tracked(cb.from_user.id, sel)
    await state.clear()
    await _strip_keyboard(cb)
    total = await db.count_tracked(cb.from_user.id)
    if cb.message:
        verb = "добавлен в отслеживание" if created else "уже был в вашем списке"
        await cb.message.answer(
            f"✅ <b>{html.escape(sel['name'])}</b> {verb}.\nВсего скинов в списке: <b>{total}</b>\n\n"
            "Добавить ещё — /add. Я напишу, как только скин появится в магазине."
        )
    await cb.answer()


@router.callback_query(F.data == "tr:rm")
async def confirm_remove(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    sel = (await state.get_data()).get("selected")
    if not sel:
        await cb.answer("Сессия устарела. Используйте /remove", show_alert=True)
        return
    removed = await db.remove_tracked_by_cosmetic(cb.from_user.id, sel["id"])
    await state.clear()
    await _strip_keyboard(cb)
    if cb.message:
        await cb.message.answer(
            f"🗑 <b>{html.escape(sel['name'])}</b> удалён из списка." if removed else "Этого скина уже нет в списке."
        )
    await cb.answer()


@router.callback_query(F.data == "tr:cancel")
async def cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await _strip_keyboard(cb)
    await cb.answer("Отменено")


# ---- удаление --------------------------------------------------------------
async def _show_remove(target: Message, db: Database, uid: int, query: str = "") -> None:
    rows = await db.list_tracked(uid)
    if query:
        q = query.lower()
        matches = [r for r in rows if q in r["name"].lower()]
        if not matches:
            await target.answer(f"В вашем списке нет скинов, похожих на «{html.escape(query)}».")
            return
        if len(matches) == 1:
            await db.remove_tracked(uid, matches[0]["id"])
            await target.answer(f"🗑 <b>{html.escape(matches[0]['name'])}</b> удалён из списка.")
            return
        rows = matches
    if not rows:
        await target.answer("Ваш список пуст. Добавьте скин: /add")
        return
    note = f"\n\nПоказаны первые {MAX_BUTTONS}. Для остальных: /remove <i>название</i>" if len(rows) > MAX_BUTTONS else ""
    await target.answer("➖ Выберите скин для удаления:" + note, reply_markup=remove_kb(rows[:MAX_BUTTONS]))


@router.message(Command("remove"))
async def cmd_remove(message: Message, command: CommandObject, db: Database) -> None:
    await _show_remove(message, db, message.from_user.id, (command.args or "").strip())


@router.callback_query(F.data == "menu:remove")
async def menu_remove(cb: CallbackQuery, db: Database) -> None:
    if cb.message:
        await _show_remove(cb.message, db, cb.from_user.id)
    await cb.answer()


@router.callback_query(F.data.startswith("rm:"))
async def remove_one(cb: CallbackQuery, db: Database) -> None:
    try:
        row_id = int((cb.data or "").split(":")[1])
    except ValueError:
        await cb.answer()
        return
    removed = await db.remove_tracked(cb.from_user.id, row_id)
    rows = await db.list_tracked(cb.from_user.id)
    if cb.message:
        try:
            if rows:
                await cb.message.edit_text("➖ Выберите скин для удаления:", reply_markup=remove_kb(rows[:MAX_BUTTONS]))
            else:
                await cb.message.edit_text("Список пуст. Добавьте скин: /add")
        except TelegramBadRequest:
            pass
    await cb.answer("Удалено" if removed else "Уже удалён")


# ---- список ------------------------------------------------------------------
async def _show_list(target: Message, db: Database, fortnite: FortniteAPI, uid: int) -> None:
    rows = await db.list_tracked(uid)
    if not rows:
        await target.answer("📋 Ваш список пуст.\nДобавьте первый скин: /add", reply_markup=list_actions_kb())
        return
    try:
        shop = await fortnite.get_shop(language="en")
        in_shop = {i for it in shop.items for i in it.item_ids}
    except FortniteAPIError:
        in_shop = set()
    # Для скинов без даты пробуем узнать историю магазина отдельным запросом
    missing = [r for r in rows if not r["last_seen"] and r["cosmetic_id"] not in in_shop][:15]
    for r in missing:
        try:
            cos = await fortnite.get_cosmetic(r["cosmetic_id"])
        except FortniteAPIError:
            break
        if cos and cos.get("last_seen"):
            r["last_seen"] = cos["last_seen"]
            await db.set_last_seen(r["cosmetic_id"], cos["last_seen"])
    lines = [f"📋 <b>Мои скины ({len(rows)})</b>\n"]
    for n, r in enumerate(rows, 1):
        if r["cosmetic_id"] in in_shop:
            status = "🛒 сейчас в магазине"
        elif r["last_seen"]:
            status = f"📅 последний раз в магазине: {fmt_day(r['last_seen'])}"
        else:
            status = "📅 в магазине ещё не появлялся"
        lines.append(f"{n}. <b>{html.escape(r['name'])}</b> — <i>{status}</i>")
    parts = _chunks(lines)
    for i, part in enumerate(parts):
        await target.answer(part, reply_markup=list_actions_kb() if i == len(parts) - 1 else None)


@router.message(Command("list"))
async def cmd_list(message: Message, db: Database, fortnite: FortniteAPI) -> None:
    await _show_list(message, db, fortnite, message.from_user.id)


@router.callback_query(F.data == "menu:list")
async def menu_list(cb: CallbackQuery, db: Database, fortnite: FortniteAPI) -> None:
    if cb.message:
        await _show_list(cb.message, db, fortnite, cb.from_user.id)
    await cb.answer()
