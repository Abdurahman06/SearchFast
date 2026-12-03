"""Гибридный поиск: BM25 (точные слова и артикулы) + векторный поиск (смысл) +
слияние RRF + необязательное переранжирование cross-encoder.

Режимы (для экспериментов главы 3):
    bm25           — только лексический поиск
    dense          — только векторный (pgvector, косинусное расстояние)
    hybrid         — RRF-слияние bm25 и dense
    hybrid_rerank  — hybrid + cross-encoder по top-N

Все режимы применяют одинаковое понимание запроса: точное совпадение артикула и
словарь понятий предметной области (expand=True). Абляция: expand=False.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import Any

from .analogs import _ordinal
from .db import load_items
from .dictionary import attribute, category
from .extract_rules import as_dict, extract
from .text import clean_text, mpn_norm
from .units import format_value

DEFAULT_MODEL = "intfloat/multilingual-e5-small"
DEFAULT_RERANKER = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
RRF_K = 60

# ------------------------------------------------------------------ словарь понятий
# Как специалисты называют вещи «своими словами» → термины каталога.
# Это знание предметной области; пополняется по ошибкам на эталонных запросах.
CONCEPTS: tuple[tuple[str, str], ...] = (
    (r"запита\w*|питани\w* по (?:сетево\w* |витой |одному )?(?:кабел\w*|пар\w*)|по витой паре питани\w*", "PoE"),
    (r"оптик\w*|по волокн\w*|оптическ\w* лини\w*", "SFP оптический модуль трансивер"),
    (r"одно волокно|одной жил\w*|одному волокн\w*", "BiDi WDM"),
    (r"запис\w* (?:с|для) камер\w*|для видеонаблюдени\w*|под регистратор\w*", "видеонаблюдение"),
    (r"свич\w*|свитч\w*|хаб\w*", "коммутатор"),
    (r"регистратор\w*", "видеорегистратор NVR"),
    (r"терабайт\w*|тер\w*байт", "ТБ"),
    (r"гигабит\w*", "1000 Мбит/с гигабитный"),
    (r"циск\w*", "Cisco"),
    (r"витух\w*|лан[- ]кабел\w*|сетев\w* кабел\w*|интернет[- ]кабел\w*|кабел\w* (?:для|под) интернет\w*", "витая пара"),
    (r"на улиц\w*|уличн\w*|наружн\w*", "уличная IP67 IP66 внешний"),
    (r"вай-?фай\w*|вифи|wifi", "Wi-Fi"),
    (r"сим-?карт\w*|мобильн\w* интернет\w*|(?<![\w])4г(?![\w])", "4G LTE SIM"),
    (r"аналогов\w* камер\w*|коаксиал\w*", "AHD TVI CVI"),
    (r"(?:блок|источник)\w* питани\w* (?:для|на) камер\w*|питани\w* камер\w*", "блок питания 12 В"),
)


# Категория запроса: первое по порядку упоминание (в «диск для записи с камер» главное слово — «диск»)
QUERY_CATEGORY: tuple[tuple[str, str], ...] = (
    (r"ж[её]стк\w* диск\w*|(?<![\w])диск\w*|(?<![\w])hdd|накопител\w*", "storage.hdd"),
    (r"коммутатор\w*|(?<![\w])switch", "net.switch"),
    (r"(?<![\w])sfp\+?|трансивер\w*|оптическ\w* модул\w*", "net.sfp"),
    (r"видеорегистратор\w*|(?<![\w])nvr", "cctv.nvr"),
    (r"(?<![\w])(?:xvr|dvr)(?![\w])", "cctv.dvr"),
    (r"камер\w*", "cctv.ip_camera"),
    (r"роутер\w*|маршрутизатор\w*|точк\w* доступа|(?<![\w])mesh|wi-?fi|вай-?фай\w*|радиомост\w*", "net.wifi"),
    (r"инжектор\w*|сплиттер\w*|(?<![\w])poe[- ]?удлинител\w*|удлинител\w* poe|экстендер\w*", "net.poe"),
    (r"медиа-?конвертер\w*", "net.media_converter"),
    (r"блок\w* питани\w*|источник\w* питани\w*|(?<![\w])ббп(?![\w])", "power.psu"),
    (r"витая пара|витой пар\w*|(?<![\w])utp|(?<![\w])ftp|кабел\w*", "cable.twisted_pair"),
)


# ------------------------------------------------------------------ запрос вне ассортимента
# Слова предметной области (с начала слова: «камер» в «двухкамерный» не считается),
# бренды — в том числе русской транслитерацией и с опечатками.
DOMAIN_RE = re.compile(r"(?<![а-яёa-z0-9])(" + "|".join([
    r"к[оa]м+утатор\w*", r"св[иі]т?ч\w*", r"switch", r"хаб\w*", r"порт\w*", r"гигабит\w*", r"ethernet", r"lan",
    r"poe", r"пое", r"рое", r"запита\w*", r"sfp\+?", r"сфп", r"трансивер\w*", r"оптик\w*", r"оптическ\w*", r"волокн\w*",
    r"медиаконвертер\w*", r"ip[- ]?камер\w*", r"камер\w*", r"видеокамер\w*", r"видеонаблюд\w*", r"ведеонаблюд\w*",
    r"регистр\w*", r"видео ?регистр\w*", r"nvr", r"dvr", r"xvr", r"onvif", r"ж[её]с?т?к\w* диск\w*", r"жоск\w* диск\w*",
    r"диск\w*", r"hdd", r"накопител\w*", r"хранилищ\w*", r"nas", r"витая", r"витой", r"витух\w*", r"утп", r"utp", r"ftp",
    r"фтп", r"cat ?5e?", r"cat ?6a?", r"кат\.? ?5", r"rj-?45", r"бухт\w*", r"локальн\w* сет\w*", r"сетев\w* кабел\w*",
    r"tp-?link", r"тп-?линк", r"d-?link", r"mikrotik", r"микротик", r"mercusys", r"tenda", r"netis", r"cudy", r"keenetic",
    r"snr", r"osnovo", r"ip-?com", r"ruijie", r"reyee", r"dahua", r"дахуа", r"hikvision", r"хиквиж?н", r"хикви[жз]ен",
    r"hiwatch", r"хайвот?ч", r"trassir", r"трассир", r"activecam", r"seagate", r"сиге[йи]?т", r"skyhawk", r"скайхок",
    r"ironwolf", r"barracuda", r"western digital", r"wd", r"purple", r"пурпл", r"toshiba", r"тошиба",
    r"lanmaster", r"cabeus", r"rexant", r"netlan", r"exegate",
    r"роутер\w*", r"маршрутизатор\w*", r"точк\w* доступа", r"wi-?fi", r"вай-?фай\w*", r"mesh", r"радиомост\w*",
    r"инжектор\w*", r"сплиттер\w*", r"удлинител\w* poe", r"экстендер\w*", r"ahd", r"tvi", r"cvi", r"hdcvi",
    r"блок\w* питани\w*", r"ббп", r"бастион", r"ubiquiti", r"unifi", r"юбиквити", r"tp-?link", r"zyxel", r"asus",
    r"xiaomi роутер", r"huawei роутер", r"ps-?link", r"polyvision", r"optimus",
]) + r")(?![а-яёa-z])", re.IGNORECASE)
DENSE_IN_DOMAIN = 0.85     # подобран на 100 эталонных и 30 посторонних запросах (data/eval/ood_queries.json)


def in_domain(q: str) -> bool:
    return bool(DOMAIN_RE.search(q))


_ANALOG_RE = re.compile(r"(?<![\w])(?:ahd|tvi|cvi|hdcvi|cvbs)(?![\w])|аналогов\w*|гибридн\w*|4\s?в\s?1|коаксиал\w*", re.IGNORECASE)


def query_category(q: str) -> str | None:
    best: tuple[int, str] | None = None
    for pat, cat in QUERY_CATEGORY:
        m = re.search(pat, q, re.IGNORECASE)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), cat)
    cat = best[1] if best else None
    # «камера AHD», «регистратор гибридный» — аналоговое видеонаблюдение, а не IP
    if cat in ("cctv.ip_camera", "cctv.nvr") and _ANALOG_RE.search(q) and not re.search(r"(?<![\w])ip(?![\w])", q, re.I):
        cat = "cctv.analog_camera" if cat == "cctv.ip_camera" else "cctv.dvr"
    # «блок питания для камеры», «инжектор для точки доступа» — главное слово стоит первым, но
    # «камера … блок питания» — тоже ищут блок питания: решает самое раннее упоминание (выше)
    return cat


def understand_query(q: str) -> tuple[str | None, dict]:
    """Запрос → (категория, требования к ТТХ). Использует тот же экстрактор, что и для каталога."""
    cat = query_category(q)
    return cat, (as_dict(extract(q, cat)) if cat else {})


def _attr_match(code: str, want, have) -> float:
    """1 — совпало; 0.5 — «не хуже» для числовых; 0 — неизвестно; −1 — противоречит."""
    if have is None:
        return 0.0
    a = attribute(code)
    if isinstance(want, tuple) or isinstance(have, tuple):
        w = set(want) if isinstance(want, tuple) else {want}
        h = set(have) if isinstance(have, tuple) else {have}
        return 1.0 if w <= h else -1.0
    if isinstance(want, float) and isinstance(have, float):
        if abs(want - have) <= 0.005 * max(abs(want), abs(have), 1e-9):
            return 1.0
        return 0.5 if have > want else -1.0
    if want == have:
        return 1.0
    try:
        return 0.5 if _ordinal(a, have) > _ordinal(a, want) else -1.0
    except (ValueError, TypeError):
        return -1.0


def expand_query(q: str) -> tuple[str, list[str]]:
    added: list[str] = []
    for pat, terms in CONCEPTS:
        if re.search(pat, q, re.IGNORECASE):
            added.append(terms)
    return (q + " " + " ".join(added)).strip(), added


# ------------------------------------------------------------------ токенизация для BM25

_stemmers: dict[str, Any] = {}


def _stem(word: str) -> str:
    if not _stemmers:
        import snowballstemmer
        _stemmers["ru"] = snowballstemmer.stemmer("russian")
        _stemmers["en"] = snowballstemmer.stemmer("english")
    if any(ch.isdigit() for ch in word):
        return word
    lang = "ru" if re.search(r"[а-я]", word) else "en"
    return _stemmers[lang].stemWord(word)


_TOKEN_RE = re.compile(r"[0-9a-zа-я]+(?:[.,][0-9]+)?", re.IGNORECASE)
_CODE_RE = re.compile(r"[0-9a-zа-я][0-9a-zа-я\-/._+]*[0-9][0-9a-zа-я\-/._+]*", re.IGNORECASE)


def tokenize(text: str) -> list[str]:
    """Слова → основы (стемминг), числа как есть; артикулы дополнительно целиком
    в нормализованном виде («TL-SG1008P» → «tlsg1008p»), чтобы «tlsg1008p» и
    «TL-SG1008P» совпадали."""
    t = clean_text(text).lower().replace("ё", "е")
    tokens = [_stem(w) for w in _TOKEN_RE.findall(t) if len(w) > 1 or w.isdigit()]
    for code in _CODE_RE.findall(t):
        norm = mpn_norm(code).lower()
        if len(norm) >= 4 and re.search(r"[a-z]", norm):
            tokens.append(norm)
    return tokens


class BM25:
    """Okapi BM25: score(q,d) = Σ IDF(t)·tf·(k1+1) / (tf + k1·(1 − b + b·|d|/avgdl))."""

    def __init__(self, docs: dict[int, list[str]], k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = {i: Counter(toks) for i, toks in docs.items()}
        self.len = {i: len(toks) for i, toks in docs.items()}
        self.avgdl = sum(self.len.values()) / max(len(docs), 1)
        df: Counter = Counter()
        for c in self.tf.values():
            df.update(c.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.postings: dict[str, list[int]] = {}
        for i, c in self.tf.items():
            for t in c:
                self.postings.setdefault(t, []).append(i)

    def search(self, query_tokens: list[str], k: int) -> list[tuple[int, float]]:
        scores: Counter = Counter()
        for t in set(query_tokens):
            idf = self.idf.get(t)
            if idf is None:
                continue
            for i in self.postings[t]:
                tf = self.tf[i][t]
                denom = tf + self.k1 * (1 - self.b + self.b * self.len[i] / self.avgdl)
                scores[i] += idf * tf * (self.k1 + 1) / denom
        return scores.most_common(k)


# ------------------------------------------------------------------ документы

def render_document(title: str, brand: str | None, mpn: str | None, cat_code: str, attrs: dict) -> str:
    """Текст товара для индексации: название + категория + ТТХ словами."""
    parts = [title, category(cat_code).name_ru]
    if brand:
        parts.append(f"бренд {brand}")
    if mpn:
        parts.append(f"артикул {mpn}")
    for code, v in attrs.items():
        a = attribute(code)
        if isinstance(v, bool):
            val = "да" if v else "нет"
        elif isinstance(v, (int, float)):
            val = f"{int(v)}" if a.data_type == "integer" else format_value(code, float(v))
        else:
            codes = v if isinstance(v, tuple) else (v,)
            val = ", ".join((a.enum(c).label_ru if a.enum(c) else c) for c in codes)
        parts.append(f"{a.name_ru}: {val}")
    return ". ".join(parts)


@dataclass
class Hit:
    product_id: int
    title: str
    score: float
    ranks: dict[str, int] = field(default_factory=dict)
    exact_sku: bool = False


@dataclass
class SearchResult:
    query: str
    mode: str
    hits: list[Hit]
    timings_ms: dict[str, float]
    expansions: list[str]
    category: str | None = None
    constraints: dict = field(default_factory=dict)
    out_of_domain: bool = False


class SearchEngine:
    def __init__(self, conn, model_name: str = DEFAULT_MODEL, reranker_name: str | None = DEFAULT_RERANKER,
                 dense: bool = True):
        self.conn = conn
        self.model_name = model_name
        self.reranker_name = reranker_name
        self.use_dense = dense
        self._model = None
        self._reranker = None
        self._qcache: OrderedDict[str, list[float]] = OrderedDict()
        self.docs: dict[int, str] = {}
        self.titles: dict[int, str] = {}
        self.items: dict[int, Any] = {}
        self.sku: dict[str, set[int]] = {}
        self.bm25: BM25 | None = None
        self.dim: int | None = None

    # ---------------- модели (ленивая загрузка)
    @property
    def model(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self.model_name, device="cpu")
        return self._model

    @property
    def reranker(self):
        if self._reranker is None and self.reranker_name:
            from sentence_transformers import CrossEncoder
            self._reranker = CrossEncoder(self.reranker_name, device="cpu")
        return self._reranker

    def _prefix(self, kind: str) -> str:
        return f"{kind}: " if "e5" in self.model_name.lower() else ""

    # ---------------- построение индекса
    def build(self) -> dict[str, float]:
        """Пересобирает search_document, досчитывает эмбеддинги изменившихся
        документов, строит BM25 в памяти. Возвращает тайминги."""
        t0 = time.perf_counter()
        items, mpns = load_items(self.conn)
        rows = []
        for it in items:
            pid = int(it.id[1:])
            mpn = self.conn.execute("SELECT mpn FROM product WHERE id = %s", (pid,)).fetchone()[0]
            skus = {mpn_norm(mpn)} if mpn else set()
            skus |= {mpn_norm(s) for (s,) in self.conn.execute(
                "SELECT mpn_raw FROM supplier_item WHERE product_id = %s AND mpn_raw IS NOT NULL", (pid,)).fetchall()}
            skus.discard("")
            body = render_document(it.title, it.brand, mpn, it.category, it.attrs)
            rows.append((pid, it.title, body, " ".join(sorted(skus)), hashlib.sha256(body.encode()).hexdigest()))
            self.docs[pid], self.titles[pid], self.items[pid] = body, it.title, it
            for s in skus:
                self.sku.setdefault(s, set()).add(pid)
        with self.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO search_document (product_id, title, body, sku_tokens, text_hash) VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT (product_id) DO UPDATE SET title = EXCLUDED.title, body = EXCLUDED.body,
                   sku_tokens = EXCLUDED.sku_tokens, text_hash = EXCLUDED.text_hash, updated_at = now()""", rows)
        t1 = time.perf_counter()
        self.bm25 = BM25({pid: tokenize(body) for pid, body in self.docs.items()})
        t2 = time.perf_counter()
        n_emb = self._index_embeddings() if self.use_dense else 0
        self.conn.execute("SET hnsw.ef_search = 100")   # точность HNSW-поиска (параметр для экспериментов)
        self.conn.commit()
        t3 = time.perf_counter()
        return {"documents": len(rows), "docs_ms": (t1 - t0) * 1000, "bm25_ms": (t2 - t1) * 1000,
                "embeddings_new": n_emb, "embeddings_ms": (t3 - t2) * 1000}

    def _index_embeddings(self) -> int:
        todo = self.conn.execute(
            """SELECT d.product_id, d.body, d.text_hash FROM search_document d
               LEFT JOIN product_embedding e ON e.product_id = d.product_id AND e.model_name = %s
               WHERE e.text_hash IS DISTINCT FROM d.text_hash""", (self.model_name,)).fetchall()
        if todo:
            vecs = self.model.encode([self._prefix("passage") + b for _, b, _ in todo], batch_size=32,
                                     normalize_embeddings=True, show_progress_bar=False)
            with self.conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO product_embedding (product_id, model_name, text_hash, embedding)
                       VALUES (%s, %s, %s, %s::vector)
                       ON CONFLICT (product_id, model_name) DO UPDATE SET text_hash = EXCLUDED.text_hash,
                       embedding = EXCLUDED.embedding, created_at = now()""",
                    [(pid, self.model_name, h, _vec(v)) for (pid, _, h), v in zip(todo, vecs)])
        self.dim = self.conn.execute("SELECT vector_dims(embedding) FROM product_embedding WHERE model_name = %s "
                                     "LIMIT 1", (self.model_name,)).fetchone()[0]
        idx = "product_embedding_" + re.sub(r"\W+", "_", self.model_name.lower())[-40:]
        self.conn.execute(f"""CREATE INDEX IF NOT EXISTS {idx} ON product_embedding
                              USING hnsw ((embedding::vector({self.dim})) vector_cosine_ops)
                              WHERE model_name = '{self.model_name.replace("'", "''")}'""")
        return len(todo)

    # ---------------- поиск
    def _embed_query(self, q: str) -> list[float]:
        if q in self._qcache:
            self._qcache.move_to_end(q)
            return self._qcache[q]
        v = self.model.encode([self._prefix("query") + q], normalize_embeddings=True, show_progress_bar=False)[0]
        self._qcache[q] = list(map(float, v))
        if len(self._qcache) > 1000:
            self._qcache.popitem(last=False)
        return self._qcache[q]

    def _dense(self, q: str, k: int) -> list[tuple[int, float]]:
        vec = _vec(self._embed_query(q))
        rows = self.conn.execute(
            f"""SELECT product_id, 1 - (embedding::vector({self.dim}) <=> %s::vector({self.dim})) AS sim
                FROM product_embedding WHERE model_name = %s
                ORDER BY embedding::vector({self.dim}) <=> %s::vector({self.dim}) LIMIT %s""",
            (vec, self.model_name, vec, k)).fetchall()
        return [(int(p), float(s)) for p, s in rows]

    def _structured(self, cat: str, want: dict, k: int) -> list[tuple[int, float]]:
        """Третий канал: товары категории по совпадению извлечённых ТТХ с требованиями запроса."""
        scored = []
        for pid, it in self.items.items():
            if it.category != cat:
                continue
            matches = [_attr_match(code, v, it.attrs.get(code)) for code, v in want.items()]
            if any(m < 0 for m in matches):
                continue            # противоречит требованию запроса — канал ТТХ за него не голосует
            scored.append((pid, sum(matches)))
        scored.sort(key=lambda x: -x[1])
        return [(p, s) for p, s in scored if s >= 0][:k]

    def search(self, query: str, mode: str = "hybrid", k: int = 10, depth: int = 100,
               rerank_depth: int = 15, expand: bool = True, structured: bool = True,
               sku_boost: bool = True, domain_check: bool = True) -> SearchResult:
        if self.bm25 is None:
            raise RuntimeError("сначала вызовите build()")
        timings: dict[str, float] = {}
        t = time.perf_counter()
        q, added = expand_query(query) if expand else (query, [])
        exact = set()
        for code in (_CODE_RE.findall(query) if sku_boost else []):
            exact |= self.sku.get(mpn_norm(code), set())
        cat, want = understand_query(q) if structured and mode != "bm25_plain" else (None, {})
        timings["parse"] = (time.perf_counter() - t) * 1000

        lists: dict[str, list[tuple[int, float]]] = {}
        if mode in ("bm25", "hybrid", "hybrid_rerank"):
            t = time.perf_counter()
            lists["bm25"] = self.bm25.search(tokenize(q), depth)
            timings["bm25"] = (time.perf_counter() - t) * 1000
        if mode in ("dense", "hybrid", "hybrid_rerank") and self.use_dense:
            t = time.perf_counter()
            lists["dense"] = self._dense(q, depth)
            timings["dense"] = (time.perf_counter() - t) * 1000
        if mode in ("hybrid", "hybrid_rerank") and cat:
            t = time.perf_counter()
            lists["attrs"] = self._structured(cat, want, depth)
            timings["attrs"] = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        ranks: dict[int, dict[str, int]] = {}
        for name, lst in lists.items():
            for r, (pid, _) in enumerate(lst, start=1):
                ranks.setdefault(pid, {})[name] = r
        if len(lists) == 1:
            name = next(iter(lists))
            fused = [(pid, s) for pid, s in lists[name]]
        else:
            fused = sorted(((pid, sum(1 / (RRF_K + r) for r in rk.values())) for pid, rk in ranks.items()),
                           key=lambda x: -x[1])
        timings["fusion"] = (time.perf_counter() - t) * 1000

        # запрос вне ассортимента: нет артикула, нет слов предметной области и нейросеть не видит близких товаров
        if domain_check and not exact and not in_domain(q) and self.use_dense:
            top = lists["dense"][0][1] if lists.get("dense") else self._dense(q, 1)[0][1]
            if top < DENSE_IN_DOMAIN:
                timings["total"] = sum(timings.values())
                return SearchResult(query, mode, [], timings, added, cat, want, out_of_domain=True)

        if mode == "hybrid_rerank" and self.reranker is not None and fused:
            t = time.perf_counter()
            head = fused[:rerank_depth]
            scores = self.reranker.predict([(query, self.docs[pid]) for pid, _ in head], show_progress_bar=False)
            reranked = sorted(zip([pid for pid, _ in head], map(float, scores)), key=lambda x: -x[1])
            fused = reranked + fused[rerank_depth:]
            timings["rerank"] = (time.perf_counter() - t) * 1000

        # точное совпадение артикула всегда первым — так ведёт себя любой специалист
        if exact:
            fused = [(pid, 1e9) for pid in sorted(exact)] + [(p, s) for p, s in fused if p not in exact]
        hits = [Hit(pid, self.titles.get(pid, ""), s, ranks.get(pid, {}), pid in exact) for pid, s in fused[:k]]
        timings["total"] = sum(timings.values())
        return SearchResult(query, mode, hits, timings, added, cat, want)


def _vec(v) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in v) + "]"
