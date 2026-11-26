from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup, InlineKeyboardMarkup, InlineKeyboardButton
from html import escape

from .catalog import CatalogRepository
from .database import Database
from .presentation import format_comparison, format_product
from .search import parse_query
from .sources.index import IndexConnector
from .links import avito_search_url, web_url
from .sources.coordinator import SearchCoordinator
from .kits import KitRequest, parse_kit_text, build_kit, estimate_text
from aiogram.types import BufferedInputFile
from pydantic import ValidationError


class UserFlow(StatesGroup):
    searching = State()
    comparing = State()
    kit_draft = State()
    kit_confirm = State()


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔎 Найти технику"), KeyboardButton(text="⚖️ Сравнить")],
            [KeyboardButton(text="🧰 Собрать комплект")],
            [KeyboardButton(text="📍 Моё местоположение", request_location=True)],
            [KeyboardButton(text="💰 По цене"), KeyboardButton(text="📍 По расстоянию")],
            [KeyboardButton(text="ℹ️ Помощь"), KeyboardButton(text="🗑 Удалить геопозицию")],
        ], resize_keyboard=True,
    )


def build_router(catalog: CatalogRepository, database: Database, coordinator: SearchCoordinator | None = None) -> Router:
    router = Router(name="app")
    coordinator = coordinator or SearchCoordinator([IndexConnector(catalog)], cache_ttl_seconds=0)

    async def register(message: Message) -> None:
        if message.from_user:
            database.upsert_user(message.from_user.id, message.from_user.username)

    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext) -> None:
        await state.clear()
        await register(message)
        await message.answer(
            "Привет! Я App — интеллектуальный помощник по выбору технических товаров.\n\n"
            "Опишите бюджет и задачи обычными словами, а я подберу и объясню лучшие варианты.",
            reply_markup=main_keyboard(),
        )

    @router.message(Command("help"))
    @router.message(F.text == "ℹ️ Помощь")
    async def help_message(message: Message) -> None:
        await message.answer(
            "🔎 <b>Поиск</b> — напишите запрос вроде «коммутатор на 8 портов до 5000 рублей в Симферополе».\n"
            "⚖️ <b>Сравнение</b> — укажите названия 2–3 моделей через запятую.\n\n"
            "🧰 <b>/kit</b> — смета для IP-камер: оборудование, расходники и проверка ограничений.\n\n"
            "Отправьте геопозицию для расстояния по прямой и выберите сортировку. Геопозиция хранится только в памяти до /start или перезапуска.\n"
            "Цены берутся из последнего обновления каталога; актуальность проверяйте у продавца.\n"
            "Кнопка Avito открывает внешний поиск. Объявления Avito не входят в сравнение.",
            reply_markup=main_keyboard(),
        )

    @router.message(Command("search"))
    @router.message(F.text == "🔎 Найти технику")
    async def ask_search(message: Message, state: FSMContext) -> None:
        await state.set_state(UserFlow.searching)
        await message.answer(
            "Опишите товар и требования одним сообщением.\n"
            "Например: <i>коммутатор на 8 портов 1 Гбит/с до 5000 рублей в Симферополе</i>",
            reply_markup=main_keyboard(),
        )

    @router.message(Command('kit'))
    @router.message(F.text == '🧰 Собрать комплект')
    async def ask_kit(message: Message, state: FSMContext) -> None:
        await state.set_state(UserFlow.kit_draft)
        await state.update_data(kit=None)
        await message.answer(
            '🧰 <b>Комплект для IP-видеонаблюдения</b>\n'
            'Пилот: камеры 2 Мп / 2.8 мм, внутренняя проводка PoE, локальная запись. '
            'Напишите количество камер, общий метраж, самую длинную линию и срок архива.\n\n'
            '<i>4 камеры, 80 метров кабеля, самая длинная линия 25 м, архив 7 дней, до 45 тысяч, максимум 2 магазина</i>\n\n'
            'Если регистратор уже есть, добавьте «есть регистратор: модель». Диск посчитаю отдельно.')

    async def prepare_kit(message: Message, state: FSMContext) -> None:
        parsed = parse_kit_text((message.text or '')[:2000])
        if not parsed['fields']:
            await message.answer('Не удалось разобрать параметры. Используйте пример из /kit; обычный поиск — /search.')
            return
        try:
            request = KitRequest(**parsed['fields'])
        except ValidationError:
            await message.answer('Проверьте числа: 1–16 камер, общая длина не меньше самой длинной линии и не больше количества камер × длину этой линии.')
            return
        await state.update_data(kit=request.model_dump())
        await state.set_state(UserFlow.kit_confirm)
        await message.answer(
            f'<b>Проверьте параметры</b>\nКамер: {request.cameras}; кабель: {request.cable_m:g} м; '
            f'самая длинная линия: {str(request.longest_run_m) + " м" if request.longest_run_m else "не указана"}.\n'
            f'Архив: {request.archive_days} дней; поток: {request.bitrate_mbps:g} Мбит/с на камеру; магазинов: до {request.max_stores}.\n'
            f'Бюджет: {str(request.budget) + " ₽" if request.budget else "не задан"}. '
            f'Регистратор: {escape(request.existing_recorder) if request.existing_recorder else "купить новый"}.\n\n'
            + escape(' '.join(parsed['warnings'])) + '\n\nНапишите «Рассчитать», чтобы получить смету, или /kit для исправления.')

    async def calculate_kit(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        request = KitRequest(**data['kit'])
        products, sellers = catalog.snapshot() if hasattr(catalog, 'snapshot') else (catalog.all(), catalog.sellers())
        result = build_kit(request, products, sellers)
        plan = next(iter(result['plans']), result['partial'])
        if plan:
            summary = f'{"Сумма позиций" if plan["price_complete"] else "Неполная сумма"}: {plan["subtotal"]:,.0f} ₽. Магазинов: {len(plan["stores"])}.\n'
            if plan['missing']:
                summary += 'Не найдены: ' + ', '.join(plan['missing']) + '.\n'
            if plan['over_budget']:
                summary += f'Бюджет превышен на {plan["over_budget"]:,.0f} ₽.\n'
        else:
            summary = 'Комплект не собран: выбранные условия нарушают технические ограничения.\n'
        await message.answer(escape(summary + 'Это предварительная смета: совместимость, количество на складе и монтаж требуют проверки. Подробности и ссылки — в файле.'))
        await message.answer_document(BufferedInputFile(estimate_text(result).encode('utf-8-sig'), filename='SearchFast-смета.txt'))
        await state.set_state(None)

    async def confirm_kit_hint(message: Message) -> None:
        await message.answer('Напишите «Рассчитать», /kit для исправления или /search для обычного поиска.')

    @router.message(F.location)
    async def location(message: Message, state: FSMContext) -> None:
        await state.update_data(latitude=message.location.latitude, longitude=message.location.longitude)
        await message.answer('Геопозиция сохранена. Напишите товар; расстояние будет рассчитано по прямой.', reply_markup=main_keyboard())

    @router.message(F.text == '🗑 Удалить геопозицию')
    async def forget_location(message: Message, state: FSMContext) -> None:
        await state.update_data(latitude=None, longitude=None, sort='relevance')
        await message.answer('Геопозиция удалена.')

    @router.message(F.text.in_({'💰 По цене', '📍 По расстоянию'}))
    async def sort_order(message: Message, state: FSMContext) -> None:
        order = 'price' if message.text == '💰 По цене' else 'distance'
        data = await state.get_data()
        if order == 'distance' and data.get('latitude') is None:
            await message.answer('Сначала отправьте геопозицию кнопкой «Моё местоположение».')
            return
        await state.update_data(sort=order)
        await message.answer('Сортировка выбрана. Напишите поисковый запрос.')

    async def search(message: Message, state: FSMContext) -> None:
        query = (message.text or "").strip()
        if not query:
            await message.answer("Напишите требования текстом, например: «SSD Samsung 1 ТБ до 10000 рублей».")
            return
        await register(message)
        search_id = database.save_search(message.from_user.id, query)
        criteria = parse_query(query)
        preferences = await state.get_data()
        criteria.latitude = preferences.get('latitude')
        criteria.longitude = preferences.get('longitude')
        criteria.sort = preferences.get('sort', 'relevance')
        response = await coordinator.search(query, criteria, limit=10)
        results = response.results
        database.save_results(search_id, results)
        header = "Предложения из сохранённого каталога:" if results else "В сохранённом каталоге подходящих предложений не найдено."
        await message.answer(header, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text='Искать на Avito ↗', url=avito_search_url(query))]]))
        for index, result in enumerate(results, 1):
            source = result.offer.source if result.offer else "локальный индекс"
            url = web_url(result.offer.url) if result.offer else None
            markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть товар ↗', url=url)]]) if url else None
            await message.answer(f"<b>#{index}</b> · {escape(source)}\n{format_product(result.product, result.score, result.reasons, result.offer, result.seller, result.distance_km, result.stale)}", reply_markup=markup)
        if response.warnings:
            await message.answer("⚠️ " + escape("\n".join(response.warnings[:3])))
        await state.set_state(None)
        await message.answer("Можно выполнить новый поиск или сравнить эти модели.", reply_markup=main_keyboard())

    @router.message(Command("compare"))
    @router.message(F.text == "⚖️ Сравнить")
    async def ask_compare(message: Message, state: FSMContext) -> None:
        await state.set_state(UserFlow.comparing)
        await message.answer(
            "Введите 2–3 названия товаров через запятую.\n"
            "Например: <i>TP-Link TL-SG108, D-Link DGS-1008A</i>",
            reply_markup=main_keyboard(),
        )

    @router.message(UserFlow.comparing)
    async def compare(message: Message, state: FSMContext) -> None:
        names = [part.strip().lower() for part in (message.text or "").split(",") if part.strip()]
        products = catalog.all()
        selected = []
        for name in names:
            matches = [p for p in products if name in p.title.lower() or name == p.id.lower()]
            if matches and matches[0] not in selected:
                selected.append(matches[0])
        if len(selected) < 2:
            await message.answer("Не удалось найти две модели. Скопируйте точные названия из результатов поиска и разделите их запятыми.")
            return
        await message.answer(format_comparison(selected[:3]))
        await state.set_state(None)
        await message.answer("Готово. Можете запустить новый поиск.", reply_markup=main_keyboard())

    router.message(UserFlow.kit_draft, F.text, ~F.text.startswith('/'))(prepare_kit)
    router.message(UserFlow.kit_confirm, F.text.casefold() == 'рассчитать')(calculate_kit)
    router.message(UserFlow.kit_confirm, ~F.text.startswith('/'))(confirm_kit_hint)
    router.message(UserFlow.searching, F.text)(search)

    @router.message()
    async def fallback(message: Message, state: FSMContext) -> None:
        if message.text and not message.text.startswith('/'):
            await search(message, state)
        else:
            await message.answer("Напишите название товара или используйте /help.", reply_markup=main_keyboard())

    return router

