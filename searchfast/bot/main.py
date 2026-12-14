"""Telegram-бот SearchFast — тонкий клиент: все данные получает через API сервера.

    python -X utf8 -m searchfast.bot.main

Переменные окружения (можно положить в файл .env в корне проекта):
    SF_BOT_TOKEN    токен бота от @BotFather (обязательно)
    SF_API_URL      адрес API, по умолчанию http://127.0.0.1:8771
    SF_WEBAPP_URL   https-адрес Mini App, например https://example.trycloudflare.com/app (необязательно:
                    без него бот работает, но кнопки «Открыть приложение» не показываются)
    SF_TG_PROXY     прокси для api.telegram.org, например socks5://127.0.0.1:1080 (необязательно)
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, BufferedInputFile, ReplyKeyboardRemove, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp,
                           Message, WebAppInfo)

from ..tgauth import bot_secret
from . import texts

log = logging.getLogger("searchfast.bot")
ALT_QUERIES: dict[str, str] = {}      # короткий ключ → запрос (callback_data ≤ 64 байт)
ROOT = Path(__file__).resolve().parents[2]


class Api:
    """Клиент API сервера. От имени пользователя бот подписывает запросы секретом, выведенным из токена."""

    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.secret = bot_secret(token)
        self.http: aiohttp.ClientSession | None = None

    async def _req(self, method: str, path: str, uid: int | None = None, **kw):
        if self.http is None:
            self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        headers = {"Authorization": f"bot {self.secret}"}
        if uid is not None:
            headers["X-Telegram-User"] = str(uid)
        async with self.http.request(method, self.base + path, headers=headers, **kw) as r:
            data = await r.json(content_type=None)
            if r.status >= 400:
                raise ApiError(data.get("detail") if isinstance(data, dict) else str(data))
            return data

    async def get(self, path, uid=None, **params):
        return await self._req("GET", path, uid, params=params)

    async def post(self, path, uid=None, body=None):
        return await self._req("POST", path, uid, json=body)

    async def post_bytes(self, path, body=None) -> bytes:
        if self.http is None:
            self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        async with self.http.post(self.base + path, json=body, headers={"Authorization": f"bot {self.secret}"}) as r:
            if r.status >= 400:
                raise ApiError(f"ошибка {r.status}")
            return await r.read()

    async def upload(self, path, field: str, filename: str, data: bytes, content_type: str):
        form = aiohttp.FormData()
        form.add_field(field, data, filename=filename, content_type=content_type)
        form.add_field("k", "5")
        return await self._req("POST", path, None, data=form)

    async def delete(self, path, uid=None):
        return await self._req("DELETE", path, uid)

    async def close(self):
        if self.http:
            await self.http.close()


class ApiError(Exception):
    pass


def webapp_button(text: str, webapp: str | None, query: str = "") -> InlineKeyboardButton | None:
    if not webapp or not webapp.startswith("https://"):
        return None
    return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=webapp + query))


def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[b for b in row if b] for row in rows if any(row)])


def build_router(api: Api, webapp: str | None) -> Router:
    r = Router(name="searchfast")

    async def safe(target: Message, coro):
        try:
            return await coro
        except ApiError as e:
            await target.answer(f"Не получилось: {e}")
        except aiohttp.ClientError:
            await target.answer("Сервер SearchFast недоступен. Попробуйте через минуту.")
        return None

    @r.message(CommandStart())
    async def start(m: Message, command: CommandObject):
        if m.from_user:                    # регистрация пользователя на сервере
            await safe(m, api.get("/api/me", m.from_user.id))
        if command.args and command.args.startswith("p") and command.args[1:].isdigit():
            return await show_product(m, int(command.args[1:]))
        name = m.from_user.first_name if m.from_user else ""
        # убрать клавиатуру старого прототипа, если она осталась в чате
        await m.answer(f"Здравствуйте, {name}!", reply_markup=ReplyKeyboardRemove())
        await m.answer(texts.HELP,
                       reply_markup=kb([webapp_button("🛒 Открыть приложение", webapp)]))

    @r.message(Command("help"))
    async def help_(m: Message):
        await m.answer(texts.HELP)

    @r.message(Command("status"))
    async def status(m: Message):
        s = await safe(m, api.get("/api/status"))
        if s:
            await m.answer(texts.status(s))

    @r.message(Command("subs"))
    async def subs(m: Message):
        me = await safe(m, api.get("/api/me", m.from_user.id))
        if me is None:
            return
        rows = [[InlineKeyboardButton(text=f"✖ Отписаться от {i}", callback_data=f"uns:{s['id']}")]
                for i, s in enumerate(me["subscriptions"], 1)]
        await m.answer(texts.subscriptions(me["subscriptions"]), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

    @r.message(Command("compare"))
    async def compare(m: Message):
        await show_compare(m, m.from_user.id)

    async def show_compare(m: Message, uid: int):
        me = await safe(m, api.get("/api/me", uid))
        if me is None:
            return
        ids = [c["id"] for c in me["compare"]]
        if len(ids) < 2:
            names = "\n".join(f"• {c['title']}" for c in me["compare"])
            await m.answer("В сравнении " + (f"пока один товар:\n{names}" if ids else "пусто")
                           + "\nДобавьте ещё товар той же категории кнопкой «⚖ В сравнение».")
            return
        data = await safe(m, api.post("/api/compare", body={"ids": ids}))
        if data:
            await m.answer(texts.comparison(data), reply_markup=kb(
                [webapp_button("⚙ Настроить веса", webapp, "?view=compare")],
                [InlineKeyboardButton(text="🗑 Очистить сравнение", callback_data="cmpclr")]))

    async def show_product(m: Message, pid: int):
        p = await safe(m, api.get(f"/api/products/{pid}"))
        if p is None:
            return
        await m.answer(texts.product_card(p), reply_markup=kb(
            [InlineKeyboardButton(text="🔁 Аналоги", callback_data=f"an:{pid}"),
             InlineKeyboardButton(text="⚖ В сравнение", callback_data=f"cmp:{pid}")],
            [InlineKeyboardButton(text="🔔 Следить за ценой", callback_data=f"sub:{pid}"),
             webapp_button("📱 Подробнее", webapp, f"?p={pid}")]))

    async def send_results(m: Message, data: dict, head: str = ""):
        q = data["query"]
        buttons = [InlineKeyboardButton(text=str(i), callback_data=f"p:{h['id']}")
                   for i, h in enumerate(data["hits"][:5], 1)]
        markup = None
        if buttons and not data["understood"].get("out_of_domain"):
            markup = kb(buttons, [webapp_button("📱 Все результаты", webapp, "?q=" + quote(q))])
        await m.answer((head + "\n\n" if head else "") + texts.search_results(data), reply_markup=markup)

    async def send_kit(m: Message, body: dict):
        await m.bot.send_chat_action(m.chat.id, "upload_document")
        kit = await safe(m, api.post("/api/kit", body=body))
        if kit is None:
            return
        await m.answer(texts.kit(kit), reply_markup=kb(
            [webapp_button("📱 Открыть и заменить позиции", webapp, "?view=kit&q=" + quote(body.get("text", "")))]))
        if kit["items"]:
            data = await api.post_bytes("/api/kit/xlsx", kit["request"])
            await m.answer_document(BufferedInputFile(data, filename=f"smeta_{kit['request']['cameras']}cam.xlsx"),
                                    caption="Смета в Excel: позиции, цены, поставщики и проверки совместимости")

    @r.message(Command("kit"))
    async def kit_cmd(m: Message, command: CommandObject):
        if not command.args:
            return await m.answer(texts.KIT_HELP)
        await send_kit(m, {"text": command.args[:300]})

    @r.message(F.text & F.text.regexp(texts.KIT_INTENT))
    async def kit_text(m: Message):
        await send_kit(m, {"text": m.text.strip()[:300]})

    @r.message(F.text & ~F.text.startswith("/"))
    async def search(m: Message):
        q = m.text.strip()[:200]
        await m.bot.send_chat_action(m.chat.id, "typing")
        data = await safe(m, api.get("/api/search", q=q, k=5))
        if data is not None:
            await send_results(m, data)

    @r.message(F.voice | F.audio | F.video_note)
    async def voice(m: Message):
        f = m.voice or m.audio or m.video_note
        if (f.duration or 0) > 60:
            return await m.answer("Голосовой запрос — до минуты. Скажите коротко: что нужно и главные характеристики.")
        await m.bot.send_chat_action(m.chat.id, "typing")
        buf = await m.bot.download(f)
        name, ctype = ("voice.mp4", "video/mp4") if m.video_note else ("voice.ogg", getattr(f, "mime_type", None) or "audio/ogg")
        data = await safe(m, api.upload("/api/search/voice", "audio", name, buf.read(), ctype))
        if data is not None:
            await send_results(m, data, texts.voice_head(data))

    @r.message(F.photo | (F.document & F.document.mime_type.startswith("image/")))
    async def photo(m: Message):
        f = m.photo[-1] if m.photo else m.document
        await m.bot.send_chat_action(m.chat.id, "typing")
        buf = await m.bot.download(f)
        data = await safe(m, api.upload("/api/search/photo", "image", "photo.jpg", buf.read(),
                                        getattr(f, "mime_type", None) or "image/jpeg"))
        if data is None:
            return
        await send_results(m, data, texts.photo_head(data))
        v = data.get("vision") or {}
        if data.get("matched_by") in ("vision", "none") and v.get("alternatives"):
            rows = []
            for a in v["alternatives"][:2]:
                q = f"{a['query']} {data['brand']}" if data.get("brand") else a["query"]
                token = str(len(ALT_QUERIES) % 10000)
                ALT_QUERIES[token] = q
                rows.append([InlineKeyboardButton(text=f"Это {a['label']}?", callback_data=f"alt:{token}")])
            await m.answer("Если распознал неточно, выберите:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))

    @r.callback_query(F.data.startswith("alt:"))
    async def cb_alt(c: CallbackQuery):
        q = ALT_QUERIES.get(c.data[4:])
        if not q:
            return await c.answer("Устарело — пришлите фото ещё раз", show_alert=True)
        await c.answer()
        data = await safe(c.message, api.get("/api/search", q=q, k=5))
        if data is not None:
            await send_results(c.message, data, f"Ищу: «{q}»")

    @r.callback_query(F.data.startswith("p:"))
    async def cb_product(c: CallbackQuery):
        await c.answer()
        await show_product(c.message, int(c.data[2:]))

    @r.callback_query(F.data.startswith("an:"))
    async def cb_analogs(c: CallbackQuery):
        await c.answer("Подбираю аналоги…")
        pid = int(c.data[3:])
        data = await safe(c.message, api.get(f"/api/analogs/{pid}"))
        if data:
            await c.message.answer(texts.analogs(data), reply_markup=kb(
                [webapp_button("⚙ Веса и причины", webapp, f"?p={pid}&view=analogs")]))

    @r.callback_query(F.data.startswith("cmp:"))
    async def cb_compare(c: CallbackQuery):
        try:
            res = await api.post("/api/me/compare", c.from_user.id, {"product_id": int(c.data[4:])})
        except (ApiError, aiohttp.ClientError) as e:
            return await c.answer(f"Ошибка: {e}", show_alert=True)
        note = "Другая категория — сравнение начато заново. " if res["reset"] else ""
        await c.answer(f"{note}В сравнении: {len(res['compare'])}")
        if len(res["compare"]) >= 2:
            await show_compare(c.message, c.from_user.id)

    @r.callback_query(F.data == "cmpclr")
    async def cb_compare_clear(c: CallbackQuery):
        await api.delete("/api/me/compare/0", c.from_user.id)
        await c.answer("Сравнение очищено")

    @r.callback_query(F.data.startswith("sub:"))
    async def cb_sub(c: CallbackQuery):
        try:
            await api.post("/api/me/subscriptions", c.from_user.id,
                           {"product_id": int(c.data[4:]), "kind": "any_change"})
        except (ApiError, aiohttp.ClientError) as e:
            return await c.answer(f"Ошибка: {e}", show_alert=True)
        await c.answer("Готово: сообщу об изменении цены или наличия", show_alert=True)

    @r.callback_query(F.data.startswith("uns:"))
    async def cb_unsub(c: CallbackQuery):
        try:
            await api.delete(f"/api/me/subscriptions/{int(c.data[4:])}", c.from_user.id)
        except (ApiError, aiohttp.ClientError) as e:
            return await c.answer(f"Ошибка: {e}", show_alert=True)
        await c.answer("Подписка отменена")

    return r


async def notifier(bot: Bot, api: Api, period: int = 60) -> None:
    """Забирает с сервера уведомления о ценах и отправляет подписчикам."""
    while True:
        try:
            for n in await api.get("/api/notifications/pending"):
                try:
                    kit_req = (n.get("payload") or {}).get("kit")
                    if kit_req:
                        data = await api.post_bytes("/api/kit/xlsx", kit_req)
                        await bot.send_document(n["user_id"], BufferedInputFile(
                            data, filename=f"smeta_{kit_req.get('cameras', '')}cam.xlsx"), caption=n["text"])
                    else:
                        await bot.send_message(n["user_id"], n["text"], reply_markup=kb(
                            [InlineKeyboardButton(text="Открыть товар", callback_data=f"p:{n['product_id']}")]))
                except TelegramForbiddenError:
                    log.info("пользователь %s заблокировал бота", n["user_id"])
                except TelegramAPIError:
                    log.exception("не отправлено уведомление %s", n["id"])
                    continue
                await api.post(f"/api/notifications/{n['id']}/sent")
        except (ApiError, aiohttp.ClientError) as e:
            log.warning("уведомления: сервер недоступен (%s)", e)
        await asyncio.sleep(period)


async def run() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    token = os.environ.get("SF_BOT_TOKEN")
    if not token:
        raise SystemExit("Нет SF_BOT_TOKEN: получите токен у @BotFather и укажите в .env")
    api = Api(os.environ.get("SF_API_URL", "http://127.0.0.1:8771"), token)
    webapp = os.environ.get("SF_WEBAPP_URL") or None
    session = AiohttpSession(proxy=os.environ["SF_TG_PROXY"]) if os.environ.get("SF_TG_PROXY") else None
    bot = Bot(token, session=session, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(build_router(api, webapp))
    await bot.set_my_commands([BotCommand(command="start", description="Начало"),
                               BotCommand(command="kit", description="Собрать систему видеонаблюдения под объект"),
                               BotCommand(command="compare", description="Список сравнения"),
                               BotCommand(command="subs", description="Мои подписки"),
                               BotCommand(command="status", description="Актуальность данных"),
                               BotCommand(command="help", description="Справка")])
    if webapp and webapp.startswith("https://"):
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Каталог", web_app=WebAppInfo(url=webapp)))
    me = await bot.get_me()
    log.warning("бот @%s запущен; API %s; Mini App %s", me.username, api.base, webapp or "не задан")
    task = asyncio.create_task(notifier(bot, api))
    try:
        await dp.start_polling(bot)
    finally:
        task.cancel()
        await api.close()
        await bot.session.close()


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(run())


if __name__ == "__main__":
    main()
