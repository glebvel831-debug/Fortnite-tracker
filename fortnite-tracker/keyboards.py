from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder


def main_menu(webapp_url: str = "") -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if webapp_url:
        b.row(InlineKeyboardButton(text="🎮 ОТКРЫТЬ FORTNITE TRACKER", web_app=WebAppInfo(url=webapp_url)))
    b.row(
        InlineKeyboardButton(text="🔍 Найти скин", callback_data="menu:search"),
        InlineKeyboardButton(text="➕ Добавить скин", callback_data="menu:add"),
    )
    b.row(
        InlineKeyboardButton(text="➖ Удалить скин", callback_data="menu:remove"),
        InlineKeyboardButton(text="📋 Мои скины", callback_data="menu:list"),
    )
    b.row(
        InlineKeyboardButton(text="🛒 Магазин Fortnite", callback_data="menu:shop"),
        InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu:settings"),
    )
    return b.as_markup()


def settings_kb(user: dict) -> InlineKeyboardMarkup:
    def mark(v: int) -> str:
        return "✅" if v else "❌"

    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text=f"{mark(user['notifications_on'])} Уведомления", callback_data="set:notif"))
    b.row(InlineKeyboardButton(text=f"{mark(user['with_image'])} Картинка в уведомлении", callback_data="set:image"))
    b.row(InlineKeyboardButton(text=f"{mark(user['silent'])} Без звука", callback_data="set:silent"))
    b.row(InlineKeyboardButton(text="⬅️ В меню", callback_data="menu:home"))
    return b.as_markup()


def settings_text(user: dict) -> str:
    on = "включены" if user["notifications_on"] else "выключены"
    return (
        "⚙️ <b>Настройки</b>\n\n"
        f"Уведомления: <b>{on}</b>\n"
        "Нажмите на пункт, чтобы переключить. Остальные настройки (язык, частота обновления) — в мини-приложении."
    )


def after_card_kb(tracked: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if tracked:
        b.row(InlineKeyboardButton(text="➖ Удалить из отслеживания", callback_data="tr:rm"))
    else:
        b.row(InlineKeyboardButton(text="✅ Добавить в отслеживание", callback_data="tr:add"))
    b.row(InlineKeyboardButton(text="❌ Отмена", callback_data="tr:cancel"))
    return b.as_markup()


def list_actions_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="➕ Добавить", callback_data="menu:add"),
        InlineKeyboardButton(text="➖ Удалить", callback_data="menu:remove"),
    )
    return b.as_markup()


def remove_kb(rows: list[dict]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for r in rows:
        b.row(InlineKeyboardButton(text=f"➖ {r['name']}"[:60], callback_data=f"rm:{r['id']}"))
    return b.as_markup()
