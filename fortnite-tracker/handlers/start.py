from __future__ import annotations

import html
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config import Settings
from database import Database
from keyboards import main_menu, settings_kb, settings_text

router = Router()

HELP = (
    "📖 <b>Команды</b>\n\n"
    "/start — запуск и главное меню\n"
    "/add <i>[название]</i> — добавить скин в отслеживание\n"
    "/remove <i>[название]</i> — удалить скин из списка\n"
    "/list — мои отслеживаемые скины\n"
    "/shop — текущий магазин Fortnite\n"
    "/search <i>[название]</i> — найти скин\n"
    "/status — статус бота и мониторинга\n"
    "/notify <i>on|off</i> — включить / выключить уведомления\n"
    "/cancel — отменить текущее действие\n"
    "/help — эта справка"
)


def _fmt_time(value: str) -> str:
    if not value:
        return "ещё не было"
    try:
        return datetime.fromisoformat(value).strftime("%d.%m.%Y %H:%M:%S UTC")
    except ValueError:
        return value


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    name = html.escape(message.from_user.first_name if message.from_user else "")
    text = (
        f"🎮 <b>Fortnite Tracker</b>\n\nПривет, {name}!\n\n"
        "Я слежу за магазином предметов Fortnite и сразу напишу, "
        "когда в нём появится скин из вашего списка.\n\n"
        f"🔄 Магазин проверяется каждые {settings.check_interval_minutes} мин.\n"
        "👇 Выберите действие в меню"
        + (" или откройте мини-приложение." if settings.webapp_url else ".")
    )
    await message.answer(text, reply_markup=main_menu(settings.webapp_url))


@router.callback_query(F.data == "menu:home")
async def menu_home(cb: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    if cb.message:
        await cb.message.answer("🏠 <b>Главное меню</b>", reply_markup=main_menu(settings.webapp_url))
    await cb.answer()


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Действие отменено.")


@router.message(Command("status"))
async def cmd_status(message: Message, db: Database, settings: Settings) -> None:
    uid = message.from_user.id
    user = await db.get_user(uid)
    last_check = await db.get_meta("last_check")
    last_success = await db.get_meta("last_success")
    error = await db.get_meta("last_error")
    state = "🟢 работает" if last_success and not error else ("🔴 ошибка API" if error else "🟡 ожидает первой проверки")
    lines = [
        "📊 <b>Статус бота</b>\n",
        f"Мониторинг: {state}",
        f"Последняя проверка: {_fmt_time(last_check)}",
        f"Успешная проверка: {_fmt_time(last_success)}",
        f"Интервал: {settings.check_interval_minutes} мин.",
        f"Ваших скинов в отслеживании: <b>{await db.count_tracked(uid)}</b>",
        f"Уведомления: {'включены' if user and user['notifications_on'] else 'выключены'}",
    ]
    if error:
        lines.append(f"Последняя ошибка: <code>{html.escape(error)}</code>")
    await message.answer("\n".join(lines))


@router.message(Command("notify"))
async def cmd_notify(message: Message, command: CommandObject, db: Database) -> None:
    uid = message.from_user.id
    arg = (command.args or "").strip().lower()
    user = await db.get_user(uid)
    if arg in ("on", "вкл", "1"):
        new = 1
    elif arg in ("off", "выкл", "0"):
        new = 0
    else:
        new = 0 if user and user["notifications_on"] else 1
    await db.update_settings(uid, notifications_on=new)
    await message.answer("🔔 Уведомления включены." if new else "🔕 Уведомления выключены.")


@router.callback_query(F.data == "menu:settings")
async def menu_settings(cb: CallbackQuery, db: Database) -> None:
    user = await db.get_user(cb.from_user.id)
    if cb.message and user:
        await cb.message.answer(settings_text(user), reply_markup=settings_kb(user))
    await cb.answer()


@router.callback_query(F.data.startswith("set:"))
async def toggle_setting(cb: CallbackQuery, db: Database) -> None:
    field = {"notif": "notifications_on", "image": "with_image", "silent": "silent"}.get((cb.data or "").split(":")[1])
    user = await db.get_user(cb.from_user.id)
    if not field or not user:
        await cb.answer()
        return
    await db.update_settings(cb.from_user.id, **{field: 0 if user[field] else 1})
    user = await db.get_user(cb.from_user.id)
    if cb.message and user:
        try:
            await cb.message.edit_text(settings_text(user), reply_markup=settings_kb(user))
        except TelegramBadRequest:
            pass
    await cb.answer("Сохранено")
