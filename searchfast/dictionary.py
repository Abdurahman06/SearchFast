"""Словарь технических характеристик — единый источник правды.

Из этого модуля генерируется design/seed.sql (tools/gen_seed.py), его же
используют экстрактор, валидатор, подбор аналогов и TOPSIS.

Правила совместимости (compat) для подбора аналогов:
    equal    — значение аналога должно совпадать (для множеств — совпадать как множество)
    gte      — аналог не хуже: число >=, для enum — порядок ord >=
    lte      — аналог не больше (например, потребляемая мощность)
    superset — множество аналога содержит все значения оригинала (кодеки)
    ignore   — при подборе аналога не проверяется
critical=True означает: без выполнения правила аналог не считается совместимым.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DATA_TYPES = ("number", "integer", "boolean", "enum", "text")
COMPAT_RULES = ("equal", "gte", "lte", "superset", "ignore")
CRITERIA = ("benefit", "cost")


@dataclass(frozen=True)
class Unit:
    code: str
    name_ru: str
    dimension: str
    to_base: float
    is_base: bool = False
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class EnumValue:
    code: str
    label_ru: str
    synonyms: tuple[str, ...] = ()
    ord: int | None = None


@dataclass(frozen=True)
class Attribute:
    code: str
    name_ru: str
    data_type: str
    dimension: str | None = None
    display_unit: str | None = None
    is_multi: bool = False
    min_value: float | None = None
    max_value: float | None = None
    description: str = ""
    values: tuple[EnumValue, ...] = ()

    def enum(self, code: str) -> EnumValue | None:
        for v in self.values:
            if v.code == code:
                return v
        return None


@dataclass(frozen=True)
class CategoryAttribute:
    attribute: str
    required: bool = False
    criterion: str | None = None      # benefit / cost — участвует в TOPSIS
    weight: float | None = None       # вес по умолчанию среди технических критериев
    critical: bool = False            # обязателен для совместимости аналога
    compat: str = "ignore"
    # проверять только если у оригинала attr == value (длина волны приёма — только у BiDi)
    applies_if: tuple[str, object] | None = None
    # значение, если в описании не указано (BiDi всегда пишут явно → отсутствие = False)
    absent_means: object | None = None


@dataclass(frozen=True)
class Category:
    code: str
    name_ru: str
    parent: str | None = None
    attributes: tuple[CategoryAttribute, ...] = ()

    def attr(self, code: str) -> CategoryAttribute | None:
        for ca in self.attributes:
            if ca.attribute == code:
                return ca
        return None


# --------------------------------------------------------------------------
# Единицы. Порядок синонимов не важен: при разборе побеждает самый длинный.
# Неоднозначные синонимы (одиночные «М», «G» без контекста) сюда не включены.
# --------------------------------------------------------------------------
UNITS: tuple[Unit, ...] = (
    Unit("kbps", "Кбит/с", "bitrate", 0.001, aliases=("кбит/с", "kbps", "kbit/s", "кб/с")),
    Unit("mbps", "Мбит/с", "bitrate", 1, True, ("мбит/с", "мбит", "mbps", "mbit/s", "мб/с", "mb/s", "m")),
    Unit("gbps", "Гбит/с", "bitrate", 1000, aliases=("гбит/с", "гбит", "gbps", "gbit/s", "гб/с", "gb/s", "g", "ge")),
    Unit("w", "Вт", "power", 1, True, ("вт", "w", "ватт")),
    Unit("v", "В", "voltage", 1, True, ("в", "v", "vdc", "vac", "вольт")),
    Unit("nm", "нм", "wavelength", 1, True, ("нм", "nm")),
    Unit("mm", "мм", "length", 0.001, aliases=("мм", "mm")),
    Unit("cm", "см", "length", 0.01, aliases=("см", "cm")),
    Unit("m", "м", "length", 1, True, ("м", "m", "метр", "метров", "метра")),
    Unit("km", "км", "length", 1000, aliases=("км", "km")),
    Unit("gb", "ГБ", "capacity", 1, True, ("гб", "gb", "гбайт", "гигабайт", "гигабайта", "гигабайтов")),
    Unit("tb", "ТБ", "capacity", 1000, aliases=("тб", "tb", "тбайт", "терабайт", "терабайта", "терабайтов")),
    Unit("mp", "Мп", "resolution", 1, True, ("мп", "mp", "мпикс", "мегапикс", "mpx")),
    Unit("h", "ч", "time", 1, True, ("ч", "h", "час", "часов")),
    Unit("rpm", "об/мин", "rotation", 1, True, ("об/мин", "rpm")),
    Unit("a", "А", "current", 1, True, ("а", "a", "ампер", "амп")),
)

# Синонимы разных измерений пересекаются («m» — и Мбит/с в «100M», и метры в
# «300m»; «gb» — гигабайты, «gb/s» — гигабиты). Поэтому разбор величины всегда
# идёт с указанием ожидаемого измерения: см. units.parse_quantity(text, dimension).


def _e(code, label, synonyms=(), ord=None) -> EnumValue:
    return EnumValue(code, label, tuple(synonyms), ord)


ATTRIBUTES: tuple[Attribute, ...] = (
    # ---------------- сеть: коммутаторы ----------------
    Attribute("ports_rj45", "Порты RJ-45", "integer", min_value=0, max_value=96,
              description="Общее число медных портов RJ-45, включая uplink"),
    Attribute("ports_sfp", "Порты SFP/SFP+", "integer", min_value=0, max_value=48,
              description="Число оптических слотов SFP, SFP+ или combo"),
    Attribute("port_speed_max", "Макс. скорость порта", "number", "bitrate", "mbps", min_value=10, max_value=400000,
              description="Наибольшая скорость среди портов доступа"),
    Attribute("uplink_speed", "Скорость uplink", "number", "bitrate", "mbps", min_value=10, max_value=400000,
              description="Скорость порта для подключения к ядру сети или NVR"),
    Attribute("poe_ports", "Порты с PoE", "integer", min_value=0, max_value=96,
              description="Число портов, выдающих питание PoE"),
    Attribute("poe_standard", "Стандарт PoE", "enum", is_multi=True,
              description="Поддерживаемые стандарты IEEE 802.3af/at/bt или пассивный PoE",
              values=(
                  _e("passive", "Пассивный PoE", ("passive", "пассивный", "passive poe"), 0),
                  _e("802.3af", "IEEE 802.3af", ("802.3af", "ieee 802.3af"), 1),
                  _e("802.3at", "IEEE 802.3at (PoE+)", ("802.3at", "ieee 802.3at", "poe+"), 2),
                  _e("802.3bt", "IEEE 802.3bt (PoE++)", ("802.3bt", "ieee 802.3bt", "poe++", "hi-poe"), 3),
              )),
    Attribute("poe_budget", "Бюджет PoE", "number", "power", "w", min_value=1, max_value=3000,
              description="Суммарная мощность PoE на все порты"),
    Attribute("managed", "Управление", "enum",
              description="Неуправляемый, smart (web), управляемый L2 или L3",
              values=(
                  _e("unmanaged", "Неуправляемый", ("неуправляемый", "unmanaged"), 0),
                  _e("smart", "Smart / Web-управляемый", ("smart", "web smart", "easy smart", "web-управляемый"), 1),
                  _e("l2", "Управляемый L2", ("управляемый", "managed", "l2", "l2+"), 2),
                  _e("l3", "Управляемый L3", ("l3", "l3 lite"), 3),
              )),
    Attribute("form_factor_net", "Исполнение", "enum",
              description="Настольный или для 19\" стойки",
              values=(
                  _e("desktop", "Настольный", ("настольный", "desktop")),
                  _e("rack19", "Для стойки 19\"", ("19\"", "19''", "19 дюймов", "rack", "rackmount", "1u", "стоечный", "в стойку")),
              )),
    Attribute("mtbf", "Наработка на отказ (MTBF)", "number", "time", "h", min_value=1000, max_value=10_000_000,
              description="Средняя наработка на отказ в часах"),

    # ---------------- сеть: SFP-модули ----------------
    Attribute("sfp_form", "Форм-фактор модуля", "enum",
              description="Тип оптического модуля",
              values=(
                  _e("sfp", "SFP", ("sfp",), 1),
                  _e("sfp+", "SFP+", ("sfp+",), 2),
                  _e("sfp28", "SFP28", ("sfp28",), 3),
                  _e("qsfp+", "QSFP+", ("qsfp+",), 4),
                  _e("qsfp28", "QSFP28", ("qsfp28",), 5),
              )),
    Attribute("data_rate", "Скорость передачи", "number", "bitrate", "gbps", min_value=100, max_value=400000,
              description="Номинальная скорость модуля"),
    Attribute("fiber_mode", "Тип волокна", "enum",
              description="Одномодовое (SM) или многомодовое (MM) волокно; медь для RJ-45 модулей",
              values=(
                  _e("sm", "Одномодовое (SM)", ("sm", "smf", "single mode", "single-mode", "одномод", "одномодовый", "одномодовое")),
                  _e("mm", "Многомодовое (MM)", ("mm", "mmf", "multi mode", "multimode", "многомод", "многомодовый", "многомодовое")),
                  _e("copper", "Медь (RJ-45)", ("copper", "медь", "1000base-t", "10gbase-t")),
              )),
    Attribute("wavelength_tx", "Длина волны передатчика", "number", "wavelength", "nm", min_value=750, max_value=1700,
              description="Длина волны передачи, нм"),
    Attribute("wavelength_rx", "Длина волны приёмника", "number", "wavelength", "nm", min_value=750, max_value=1700,
              description="Длина волны приёма для BiDi-модулей, нм"),
    Attribute("bidi", "BiDi (WDM, одно волокно)", "boolean",
              description="Модуль работает по одному волокну на двух длинах волн"),
    Attribute("connector", "Разъём", "enum",
              description="Оптический или медный разъём модуля",
              values=(
                  _e("lc", "LC", ("lc", "duplex lc", "lc duplex", "lc/upc")),
                  _e("sc", "SC", ("sc", "sc/upc")),
                  _e("rj45", "RJ-45", ("rj45", "rj-45")),
                  _e("sfp_slot", "Слот SFP", ("слот sfp", "sfp слот", "sfp-слот", "sfp slot")),
              )),
    Attribute("reach", "Дальность", "number", "length", "km", min_value=1, max_value=200_000,
              description="Максимальная дальность передачи"),
    Attribute("ddm", "DDM/DOM диагностика", "boolean",
              description="Цифровой мониторинг параметров модуля (DDM/DOM)"),
    Attribute("temp_range", "Температурный диапазон", "enum",
              description="Коммерческий (0…+70 °C) или промышленный (−40…+85 °C)",
              values=(
                  _e("commercial", "Коммерческий 0…+70 °C", ("commercial", "коммерческий"), 0),
                  _e("industrial", "Промышленный −40…+85 °C", ("industrial", "промышленный", "индустриальный"), 1),
              )),
    Attribute("vendor_coding", "Совместимость (прошивка)", "enum",
              description="Под чьё оборудование прошит модуль; чужая прошивка может блокироваться коммутатором",
              values=(
                  _e("generic", "Универсальная (MSA)", ("generic", "универсальный", "msa")),
                  _e("cisco", "Cisco", ("cisco",)),
                  _e("huawei", "Huawei", ("huawei",)),
                  _e("juniper", "Juniper", ("juniper",)),
                  _e("hpe", "HPE / Aruba", ("hpe", "hp", "aruba")),
                  _e("mikrotik", "MikroTik", ("mikrotik",)),
                  _e("eltex", "Eltex", ("eltex", "элтекс")),
                  _e("snr", "SNR", ("snr",)),
              )),

    # ---------------- общие ----------------
    Attribute("power_consumption", "Потребляемая мощность", "number", "power", "w", min_value=0.1, max_value=3000,
              description="Максимальное потребление устройства"),
    Attribute("supply_voltage", "Напряжение питания", "number", "voltage", "v", min_value=3, max_value=400,
              description="Номинальное напряжение питания (12 В DC, 220 В AC и т.д.)"),
    Attribute("ip_rating", "Степень защиты IP", "enum",
              description="Пыле- и влагозащита корпуса",
              values=(
                  _e("ip66", "IP66", ("ip66",), 1),
                  _e("ip67", "IP67", ("ip67",), 2),
                  _e("ip68", "IP68", ("ip68",), 3),
              )),

    # ---------------- видеонаблюдение ----------------
    Attribute("resolution_mp", "Разрешение", "number", "resolution", "mp", min_value=0.3, max_value=50,
              description="Разрешение матрицы в мегапикселях"),
    Attribute("focal_length", "Фокусное расстояние", "number", "length", "mm", min_value=0.001, max_value=0.1,
              description="Фокусное расстояние объектива; для вариофокальных — минимальное"),
    Attribute("ir_range", "Дальность ИК-подсветки", "number", "length", "m", min_value=1, max_value=500,
              description="Дальность ИК-подсветки"),
    Attribute("camera_form", "Тип корпуса камеры", "enum",
              description="Цилиндрическая, купольная, турельная, поворотная PTZ",
              values=(
                  _e("bullet", "Цилиндрическая", ("цилиндрическая", "bullet", "буллет")),
                  _e("dome", "Купольная", ("купольная", "dome")),
                  _e("turret", "Турельная", ("турельная", "turret", "eyeball")),
                  _e("ptz", "Поворотная PTZ", ("ptz", "поворотная", "speed dome")),
              )),
    Attribute("video_codec", "Видеокодеки", "enum", is_multi=True,
              description="Поддерживаемые кодеки сжатия видео",
              values=(
                  _e("h264", "H.264", ("h.264", "h264", "avc"), 1),
                  _e("h265", "H.265", ("h.265", "h265", "hevc"), 2),
                  _e("h265p", "H.265+", ("h.265+", "smart h.265+"), 3),
              )),
    Attribute("onvif", "Поддержка ONVIF", "boolean", description="Заявлена поддержка протокола ONVIF"),
    Attribute("channels", "Число каналов", "integer", min_value=1, max_value=256,
              description="Число подключаемых IP-камер"),
    Attribute("incoming_bitrate", "Входящий поток", "number", "bitrate", "mbps", min_value=1, max_value=10000,
              description="Максимальный суммарный входящий видеопоток"),
    Attribute("hdd_bays", "Слоты HDD", "integer", min_value=0, max_value=24,
              description="Число отсеков для жёстких дисков"),
    Attribute("hdd_max_capacity", "Макс. ёмкость на слот", "number", "capacity", "tb", min_value=100, max_value=50000,
              description="Максимальная поддерживаемая ёмкость одного диска"),

    # ---------------- накопители ----------------
    Attribute("capacity", "Ёмкость", "number", "capacity", "tb", min_value=100, max_value=50000,
              description="Объём накопителя"),
    Attribute("disk_interface", "Интерфейс", "enum",
              description="Интерфейс подключения накопителя",
              values=(
                  _e("sata3", "SATA III (6 Гбит/с)", ("sata iii", "sata 6gb/s", "sata-iii", "sata3", "sata 3")),
                  _e("sas", "SAS", ("sas",)),
              )),
    Attribute("disk_form", "Форм-фактор диска", "enum",
              description="3.5 или 2.5 дюйма",
              values=(
                  _e("3.5", "3.5\"", ("3.5\"", "3,5\"", "lff")),
                  _e("2.5", "2.5\"", ("2.5\"", "2,5\"", "sff")),
              )),
    Attribute("rpm", "Скорость вращения", "number", "rotation", "rpm", min_value=4000, max_value=15000,
              description="Скорость вращения шпинделя"),
    Attribute("surveillance_class", "Для видеонаблюдения", "boolean",
              description="Серия для систем видеонаблюдения (режим 24/7)"),

    # ---------------- кабель ----------------
    Attribute("cable_cat", "Категория кабеля", "enum",
              description="Категория витой пары",
              values=(
                  _e("cat5e", "Cat 5e", ("cat5e", "cat 5e", "кат. 5е", "категория 5е", "5e"), 1),
                  _e("cat6", "Cat 6", ("cat6", "cat 6", "кат. 6", "категория 6"), 2),
                  _e("cat6a", "Cat 6a", ("cat6a", "cat 6a", "кат. 6а", "категория 6а"), 3),
              )),
    Attribute("conductor", "Материал жилы", "enum",
              description="Медь или омеднённый алюминий (CCA)",
              values=(
                  _e("cca", "CCA (омеднённый алюминий)", ("cca", "омеднённый алюминий", "омедненный"), 1),
                  _e("cu", "Медь", ("медь", "cu", "медный", "copper", "чистая медь"), 2),
              )),
    Attribute("shielding", "Экранирование", "enum",
              description="UTP, FTP, SFTP",
              values=(
                  _e("utp", "UTP", ("utp", "u/utp", "неэкранированный"), 0),
                  _e("ftp", "FTP", ("ftp", "f/utp", "экранированный"), 1),
                  _e("sftp", "SFTP", ("sftp", "s/ftp"), 2),
              )),
    Attribute("pack_length", "Длина в упаковке", "number", "length", "m", min_value=1, max_value=1000,
              description="Длина бухты или катушки"),

    # ---------------- сеть: Wi-Fi ----------------
    Attribute("wifi_role", "Тип устройства Wi-Fi", "enum",
              description="Роутер, точка доступа, mesh-система или беспроводной мост",
              values=(
                  _e("router", "Роутер", ("роутер", "маршрутизатор", "router", "wi-fi роутер", "wifi роутер")),
                  _e("ap", "Точка доступа", ("точка доступа", "access point", "точки доступа")),
                  _e("mesh", "Mesh-система", ("mesh", "mesh-система", "меш")),
                  _e("bridge", "Беспроводной мост", ("wi-fi мост", "беспроводной мост", "радиомост", "bridge")),
              )),
    Attribute("wifi_standard", "Стандарт Wi-Fi", "enum",
              description="Поколение Wi-Fi: 4 (802.11n), 5 (ac), 6 (ax), 6E, 7 (be)",
              values=(
                  _e("wifi4", "Wi-Fi 4 (802.11n)", ("802.11n", "wi-fi 4", "wifi 4", "wifi4"), 1),
                  _e("wifi5", "Wi-Fi 5 (802.11ac)", ("802.11ac", "wi-fi 5", "wifi 5", "wifi5"), 2),
                  _e("wifi6", "Wi-Fi 6 (802.11ax)", ("802.11ax", "wi-fi 6", "wifi 6", "wifi6"), 3),
                  _e("wifi6e", "Wi-Fi 6E", ("wi-fi 6e", "wifi 6e", "wifi6e"), 4),
                  _e("wifi7", "Wi-Fi 7 (802.11be)", ("802.11be", "wi-fi 7", "wifi 7", "wifi7"), 5),
              )),
    Attribute("wifi_speed", "Скорость Wi-Fi (суммарная)", "number", "bitrate", "mbps", min_value=100, max_value=50000,
              description="Суммарная канальная скорость по всем диапазонам (AX3000 = 3000 Мбит/с)"),
    Attribute("wifi_bands", "Диапазоны Wi-Fi", "enum", is_multi=True,
              description="2,4 / 5 / 6 ГГц",
              values=(
                  _e("band24", "2,4 ГГц", ("2.4 ггц", "2,4 ггц", "2.4ghz", "2.4 ghz", "2,4ghz", "2.4г")),
                  _e("band5", "5 ГГц", ("5 ггц", "5ghz", "5 ghz")),
                  _e("band6", "6 ГГц", ("6 ггц", "6ghz", "6 ghz")),
              )),
    Attribute("lte_modem", "Встроенный 4G/LTE-модем", "boolean",
              description="Слот SIM-карты и модем мобильной сети"),
    Attribute("poe_powered", "Питание по PoE", "boolean",
              description="Устройство получает питание по витой паре (PoE)"),

    # ---------------- видеонаблюдение: аналог ----------------
    Attribute("analog_format", "Аналоговые форматы", "enum", is_multi=True,
              description="Форматы видеосигнала по коаксиалу: AHD, HD-TVI, HD-CVI, CVBS",
              values=(
                  _e("ahd", "AHD", ("ahd",)),
                  _e("tvi", "HD-TVI", ("tvi", "hd-tvi", "hdtvi")),
                  _e("cvi", "HD-CVI", ("cvi", "hd-cvi", "hdcvi")),
                  _e("cvbs", "CVBS (аналог PAL)", ("cvbs", "960h", "pal")),
              )),

    # ---------------- PoE-устройства ----------------
    Attribute("poe_device", "Тип PoE-устройства", "enum",
              description="Инжектор (добавляет питание), сплиттер (отделяет питание), удлинитель",
              values=(
                  _e("injector", "PoE-инжектор", ("инжектор", "injector", "poe-инжектор")),
                  _e("splitter", "PoE-сплиттер", ("сплиттер", "splitter", "разветвитель питания")),
                  _e("extender", "PoE-удлинитель", ("удлинитель", "extender", "экстендер", "репитер", "повторитель")),
              )),
    Attribute("poe_out_power", "Мощность PoE на порт", "number", "power", "w", min_value=1, max_value=120,
              description="Максимальная мощность, отдаваемая в один порт"),

    # ---------------- электропитание ----------------
    Attribute("output_current", "Выходной ток", "number", "current", "a", min_value=0.1, max_value=100,
              description="Максимальный ток нагрузки блока питания"),
    Attribute("psu_outputs", "Число выходов", "integer", min_value=1, max_value=32,
              description="Число каналов (выходов) питания"),
    Attribute("psu_battery", "Резервное питание (АКБ)", "boolean",
              description="Блок рассчитан на аккумулятор: питание при отключении сети"),
)


def _ca(attr, required=False, criterion=None, weight=None, critical=False, compat="ignore",
        applies_if=None, absent_means=None) -> CategoryAttribute:
    return CategoryAttribute(attr, required, criterion, weight, critical, compat, applies_if, absent_means)


CATEGORIES: tuple[Category, ...] = (
    Category("net", "Сетевое оборудование"),
    Category("cctv", "Видеонаблюдение"),
    Category("storage", "Накопители"),
    Category("cable", "Кабельная продукция"),

    Category("net.sfp", "Оптический модуль SFP", "net", (
        _ca("sfp_form",      True,  None,      None, True,  "equal"),
        _ca("data_rate",     True,  None,      None, True,  "equal"),
        _ca("fiber_mode",    True,  None,      None, True,  "equal"),
        _ca("wavelength_tx", True,  None,      None, True,  "equal"),
        _ca("wavelength_rx", False, None,      None, True,  "equal", applies_if=("bidi", True)),
        _ca("bidi",          False, None,      None, True,  "equal", absent_means=False),
        _ca("connector",     True,  None,      None, True,  "equal"),
        _ca("reach",         True,  "benefit", 0.40, True,  "gte"),
        _ca("vendor_coding", False, None,      None, True,  "equal"),
        _ca("ddm",           False, "benefit", 0.30, False, "gte"),
        _ca("temp_range",    False, "benefit", 0.30, False, "gte"),
    )),
    Category("net.switch", "Коммутатор", "net", (
        _ca("ports_rj45",        True,  "benefit", 0.20, True,  "gte"),
        _ca("ports_sfp",         False, "benefit", 0.05, True,  "gte"),
        _ca("port_speed_max",    True,  "benefit", 0.15, True,  "gte"),
        _ca("uplink_speed",      False, "benefit", 0.10, False, "gte"),
        _ca("poe_ports",         False, "benefit", 0.15, True,  "gte"),
        _ca("poe_standard",      False, "benefit", 0.05, True,  "gte"),
        _ca("poe_budget",        False, "benefit", 0.15, True,  "gte"),
        _ca("managed",           False, "benefit", 0.05, True,  "gte"),
        _ca("form_factor_net",   False, None,      None, False, "equal"),
        _ca("mtbf",              False, "benefit", 0.05, False, "ignore"),
        _ca("power_consumption", False, "cost",    0.05, False, "ignore"),
    )),
    Category("cctv.ip_camera", "IP-камера", "cctv", (
        _ca("resolution_mp",     True,  "benefit", 0.30, True,  "gte"),
        _ca("focal_length",      True,  None,      None, True,  "equal"),
        _ca("ir_range",          False, "benefit", 0.20, False, "gte"),
        _ca("camera_form",       False, None,      None, False, "equal"),
        _ca("video_codec",       False, "benefit", 0.15, True,  "superset"),
        _ca("ip_rating",         False, "benefit", 0.15, True,  "gte"),
        _ca("poe_standard",      False, None,      None, True,  "equal"),
        _ca("power_consumption", False, "cost",    0.10, False, "ignore"),
        _ca("supply_voltage",    False, None,      None, False, "equal"),
        _ca("onvif",             False, "benefit", 0.10, True,  "gte"),
    )),
    Category("cctv.nvr", "Сетевой видеорегистратор", "cctv", (
        _ca("channels",          True,  "benefit", 0.35, True,  "gte"),
        _ca("incoming_bitrate",  True,  "benefit", 0.25, True,  "gte"),
        _ca("hdd_bays",          False, "benefit", 0.20, True,  "gte"),
        _ca("hdd_max_capacity",  False, "benefit", 0.10, True,  "gte"),
        _ca("poe_ports",         False, "benefit", 0.10, True,  "gte"),
        _ca("video_codec",       False, None,      None, True,  "superset"),
        _ca("onvif",             False, None,      None, True,  "gte"),
    )),
    Category("storage.hdd", "Жёсткий диск", "storage", (
        _ca("capacity",           True,  "benefit", 0.60, True,  "gte"),
        _ca("disk_interface",     True,  None,      None, True,  "equal"),
        _ca("disk_form",          True,  None,      None, True,  "equal"),
        _ca("rpm",                False, "benefit", 0.15, False, "gte"),
        _ca("surveillance_class", False, "benefit", 0.25, True,  "gte"),
    )),
    Category("cable.twisted_pair", "Кабель витая пара", "cable", (
        _ca("cable_cat",   True,  "benefit", 0.40, True,  "gte"),
        _ca("conductor",   True,  "benefit", 0.60, True,  "gte"),
        _ca("shielding",   False, None,      None, True,  "gte"),
        _ca("pack_length", True,  None,      None, False, "ignore"),
    )),

    # --------------------------------------------------- расширение каталога: товары монтажника
    Category("power", "Электропитание"),
    Category("net.wifi", "Wi-Fi роутер / точка доступа", "net", (
        _ca("wifi_role",      True,  None,      None, True,  "equal"),
        _ca("wifi_standard",  True,  "benefit", 0.30, True,  "gte"),
        _ca("wifi_speed",     False, "benefit", 0.25, False, "gte"),
        _ca("wifi_bands",     False, None,      None, True,  "superset"),
        _ca("ports_rj45",     False, "benefit", 0.15, False, "gte"),
        _ca("port_speed_max", False, "benefit", 0.20, True,  "gte"),
        _ca("lte_modem",      False, "benefit", 0.10, True,  "gte", absent_means=False),
        _ca("poe_powered",    False, None,      None, True,  "gte"),
        _ca("ip_rating",      False, None,      None, True,  "gte"),
    )),
    Category("net.poe", "PoE-инжектор / сплиттер / удлинитель", "net", (
        _ca("poe_device",     True,  None,      None, True,  "equal"),
        _ca("poe_standard",   False, "benefit", 0.30, True,  "gte"),
        _ca("port_speed_max", False, "benefit", 0.30, True,  "gte"),
        _ca("poe_out_power",  False, "benefit", 0.40, True,  "gte"),
        _ca("poe_ports",      False, None,      None, True,  "gte"),
        _ca("supply_voltage", False, None,      None, True,  "equal", applies_if=("poe_device", "splitter")),
    )),
    Category("net.media_converter", "Медиаконвертер", "net", (
        _ca("data_rate",      True,  None,      None, True,  "equal"),
        _ca("fiber_mode",     True,  None,      None, True,  "equal"),
        _ca("connector",      False, None,      None, True,  "equal"),
        _ca("wavelength_tx",  False, None,      None, True,  "equal"),
        _ca("bidi",           False, None,      None, True,  "equal", absent_means=False),
        _ca("reach",          False, "benefit", 0.60, True,  "gte"),
        _ca("ports_rj45",     False, "benefit", 0.20, False, "gte"),
        _ca("temp_range",     False, "benefit", 0.20, False, "gte"),
    )),
    Category("cctv.analog_camera", "Аналоговая камера (AHD/TVI/CVI)", "cctv", (
        _ca("analog_format",  True,  None,      None, True,  "superset"),
        _ca("resolution_mp",  True,  "benefit", 0.45, True,  "gte"),
        _ca("focal_length",   True,  None,      None, True,  "equal"),
        _ca("ir_range",       False, "benefit", 0.30, False, "gte"),
        _ca("camera_form",    False, None,      None, False, "equal"),
        _ca("ip_rating",      False, "benefit", 0.25, True,  "gte"),
        _ca("supply_voltage", False, None,      None, False, "equal"),
    )),
    Category("cctv.dvr", "Аналоговый / гибридный видеорегистратор", "cctv", (
        _ca("channels",         True,  "benefit", 0.35, True,  "gte"),
        _ca("analog_format",    False, None,      None, True,  "superset"),
        _ca("resolution_mp",    False, "benefit", 0.25, True,  "gte"),
        _ca("hdd_bays",         False, "benefit", 0.20, True,  "gte"),
        _ca("hdd_max_capacity", False, "benefit", 0.10, False, "gte"),
        _ca("video_codec",      False, "benefit", 0.10, False, "superset"),
    )),
    Category("power.psu", "Блок питания", "power", (
        _ca("supply_voltage", True,  None,      None, True,  "equal"),
        _ca("output_current", True,  "benefit", 0.50, True,  "gte"),
        _ca("psu_outputs",    False, "benefit", 0.25, True,  "gte"),
        _ca("psu_battery",    False, "benefit", 0.25, True,  "gte", absent_means=False),
    )),
)

# Уровень производителя — критерий «хороший фабричный Китай против noname».
# Присваивается вручную экспертом и хранится в brand.tier; источник оценки обязателен.
BRAND_TIERS: tuple[EnumValue, ...] = (
    _e("noname", "Без бренда / неизвестный производитель", ord=0),
    _e("factory", "Фабричный производитель (собственный завод, стабильные ревизии)", ord=1),
    _e("a_brand", "A-бренд (оригинальный производитель оборудования)", ord=2),
)

_ATTR_BY_CODE = {a.code: a for a in ATTRIBUTES}
_CAT_BY_CODE = {c.code: c for c in CATEGORIES}
_UNIT_BY_CODE = {u.code: u for u in UNITS}


def attribute(code: str) -> Attribute:
    return _ATTR_BY_CODE[code]


def category(code: str) -> Category:
    return _CAT_BY_CODE[code]


def unit(code: str) -> Unit:
    return _UNIT_BY_CODE[code]


def brand_tier_ord(code: str | None) -> int | None:
    for t in BRAND_TIERS:
        if t.code == code:
            return t.ord
    return None


def validate_dictionary() -> list[str]:
    """Проверка целостности словаря. Возвращает список ошибок (пустой — всё в порядке)."""
    errors: list[str] = []
    dims_with_base: dict[str, int] = {}
    for u in UNITS:
        if u.is_base:
            dims_with_base[u.dimension] = dims_with_base.get(u.dimension, 0) + 1
    for dim in {u.dimension for u in UNITS}:
        if dims_with_base.get(dim) != 1:
            errors.append(f"у измерения {dim} должна быть ровно одна базовая единица")

    seen_codes: set[str] = set()
    for a in ATTRIBUTES:
        if a.code in seen_codes:
            errors.append(f"атрибут {a.code} объявлен дважды")
        seen_codes.add(a.code)
        if a.data_type not in DATA_TYPES:
            errors.append(f"{a.code}: неизвестный тип {a.data_type}")
        if a.data_type == "number" and (a.dimension is None or a.display_unit is None):
            errors.append(f"{a.code}: у числового атрибута нужны dimension и display_unit")
        if a.display_unit is not None:
            u = _UNIT_BY_CODE.get(a.display_unit)
            if u is None or u.dimension != a.dimension:
                errors.append(f"{a.code}: display_unit {a.display_unit} не из измерения {a.dimension}")
        if a.data_type == "enum" and not a.values:
            errors.append(f"{a.code}: у перечисления нет значений")
        if a.data_type != "enum" and a.values:
            errors.append(f"{a.code}: значения есть только у enum")

    for c in CATEGORIES:
        if c.parent is not None and c.parent not in _CAT_BY_CODE:
            errors.append(f"{c.code}: нет родителя {c.parent}")
        weights = [ca.weight for ca in c.attributes if ca.weight is not None]
        if weights and abs(sum(weights) - 1.0) > 1e-6:
            errors.append(f"{c.code}: сумма весов {sum(weights):.3f} != 1")
        for ca in c.attributes:
            a = _ATTR_BY_CODE.get(ca.attribute)
            if a is None:
                errors.append(f"{c.code}: нет атрибута {ca.attribute}")
                continue
            if ca.compat not in COMPAT_RULES:
                errors.append(f"{c.code}.{ca.attribute}: неизвестное правило {ca.compat}")
            if ca.criterion is not None and ca.criterion not in CRITERIA:
                errors.append(f"{c.code}.{ca.attribute}: неизвестный критерий {ca.criterion}")
            if (ca.criterion is None) != (ca.weight is None):
                errors.append(f"{c.code}.{ca.attribute}: criterion и weight задаются вместе")
            if ca.critical and ca.compat == "ignore":
                errors.append(f"{c.code}.{ca.attribute}: критичный атрибут не может иметь compat=ignore")
            ordered = a.data_type in ("number", "integer", "boolean") or (
                a.data_type == "enum" and all(v.ord is not None for v in a.values))
            if ca.compat in ("gte", "lte") and not ordered:
                errors.append(f"{c.code}.{ca.attribute}: для {ca.compat} нужен порядок значений (ord)")
            if ca.criterion is not None and not ordered:
                errors.append(f"{c.code}.{ca.attribute}: критерий TOPSIS требует упорядоченных значений")
            if ca.applies_if is not None and c.attr(ca.applies_if[0]) is None:
                errors.append(f"{c.code}.{ca.attribute}: условие ссылается на атрибут вне категории")
            if ca.absent_means is not None and ca.required:
                errors.append(f"{c.code}.{ca.attribute}: absent_means не имеет смысла для обязательного атрибута")
            if ca.compat == "superset" and not a.is_multi:
                errors.append(f"{c.code}.{ca.attribute}: superset применим только к множественным атрибутам")
    return errors
