"""Точка входа: Telegram-бот (aiogram 3) + планировщик проверок + FastAPI для Mini App в одном процессе."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import uvicorn
from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, MenuButtonDefault, MenuButtonWebApp, WebAppInfo
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from api import create_app
from config import load_settings
from database import Database
from fortnite_api import FortniteAPI
from handlers import search, shop, start, tracking
from notifications import check_shop

log = logging.getLogger("bot")


class UserMiddleware(BaseMiddleware):
    """Регистрирует пользователя в БД при любом обращении к боту."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(self, handler: Callable[[Any, dict], Awaitable[Any]], event: Any, data: dict) -> Any:
        user = data.get("event_from_user")
        if user and not user.is_bot:
            await self.db.upsert_user(user.id, user.username, user.language_code)
        return await handler(event, data)


async def main() -> None:
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)

    db = Database(settings.db_path)
    await db.init()
    fortnite = FortniteAPI(settings.fortnite_api_key)
    await fortnite.start()

    bot = Bot(token=settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage(), db=db, fortnite=fortnite, settings=settings)
    dp.update.outer_middleware(UserMiddleware(db))
    dp.include_routers(start.router, search.router, tracking.router, shop.router)

    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        check_shop,
        "interval",
        minutes=settings.check_interval_minutes,
        args=[bot, db, fortnite],
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=5),
        max_instances=1,
        coalesce=True,
        id="check_shop",
    )

    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, db, fortnite), host=settings.api_host, port=settings.api_port, log_level="warning")
    )

    try:
        me = await bot.get_me()
        log.info("Бот @%s запущен", me.username)
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Запуск и меню"),
                BotCommand(command="add", description="Добавить скин"),
                BotCommand(command="remove", description="Удалить скин"),
                BotCommand(command="list", description="Мои скины"),
                BotCommand(command="shop", description="Магазин Fortnite"),
                BotCommand(command="search", description="Найти скин"),
                BotCommand(command="status", description="Статус бота"),
                BotCommand(command="notify", description="Вкл/выкл уведомления"),
                BotCommand(command="help", description="Справка"),
            ]
        )
        if settings.webapp_url:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Открыть приложение", web_app=WebAppInfo(url=settings.webapp_url))
            )
        else:
            # убираем ранее установленную кнопку Mini App
            await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
        await bot.delete_webhook(drop_pending_updates=False)

        scheduler.start()
        poll = asyncio.create_task(dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types()))
        web = asyncio.create_task(server.serve())
        done, pending = await asyncio.wait({poll, web}, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t.exception():
                log.error("Компонент завершился с ошибкой: %r", t.exception())
        server.should_exit = True
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)
        await bot.session.close()
        await fortnite.close()
        await db.close()
        log.info("Остановлено")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
