-- =====================================================================
-- SearchFast v2 — схема базы данных
-- СУБД: PostgreSQL 16+, расширение pgvector (векторы). Нечёткое сравнение
-- артикулов выполняется в Python (pg_trgm не обязателен). BM25-индекс строится в сервисе поиска из таблицы
-- search_document (см. design/PIPELINE.md, раздел 4).
--
-- Слои:
--   1. Справочники        — категории, единицы, атрибуты (схема ТТХ)
--   2. Загрузка (staging) — партии импорта и сырые строки прайсов
--   3. Каталог            — товары поставщиков → единый товар, предложения
--   4. Извлечение ТТХ     — запуски экстрактора и извлечённые значения
--   5. Поиск              — документы для BM25, эмбеддинги
--   6. Подбор аналогов    — запросы, вердикты совместимости, TOPSIS/Парето, отчёты
--   7. Эксперименты       — эталонная разметка и результаты прогонов
--
-- Справочники (слой 1) генерируются из searchfast/dictionary.py:
--   python -X utf8 tools/gen_seed.py > design/seed.sql
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS vector;

-- =====================================================================
-- 1. СПРАВОЧНИКИ
-- =====================================================================

CREATE TABLE supplier (
    id              serial PRIMARY KEY,
    code            text NOT NULL UNIQUE,               -- 'komtek', 'ksk', 'distrib_a'
    name            text NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('distributor', 'wholesale', 'retail')),
    feed_type       text NOT NULL CHECK (feed_type IN ('csv', 'xlsx', 'json', 'yml', 'api', 'html')),
    feed_config     jsonb NOT NULL DEFAULT '{}',        -- маппинг колонок, URL, расписание
    city            text,
    -- критерий «надёжность поставщика» для TOPSIS; источник оценки обязателен
    reliability     numeric(4, 3) CHECK (reliability BETWEEN 0 AND 1),
    reliability_src text,
    is_active       boolean NOT NULL DEFAULT true,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE category (
    id          serial PRIMARY KEY,
    parent_id   int REFERENCES category (id),
    code        text NOT NULL UNIQUE,                   -- 'net.switch', 'cctv.ip_camera'
    name_ru     text NOT NULL
);

-- Единицы измерения. Все числа хранятся в базовой единице измерения (dimension).
CREATE TABLE unit (
    code        text PRIMARY KEY,                       -- 'mbps', 'gbps', 'w', 'v', 'tb'
    name_ru     text NOT NULL,                          -- 'Мбит/с'
    dimension   text NOT NULL,                          -- 'bitrate', 'power', 'voltage'
    to_base     numeric NOT NULL,                       -- множитель к базовой единице
    is_base     boolean NOT NULL DEFAULT false,
    aliases     text[] NOT NULL DEFAULT '{}'            -- {'Мбит/с','Mbps','Мб/с'}
);
CREATE UNIQUE INDEX unit_one_base_per_dimension ON unit (dimension) WHERE is_base;

-- Схема ТТХ: какие характеристики вообще существуют
CREATE TABLE attribute (
    id          serial PRIMARY KEY,
    code        text NOT NULL UNIQUE,                   -- 'poe_budget', 'ports_rj45'
    name_ru     text NOT NULL,
    data_type   text NOT NULL CHECK (data_type IN ('number', 'integer', 'boolean', 'enum', 'text')),
    dimension   text,                                   -- для чисел: 'power', 'bitrate'...
    display_unit text REFERENCES unit (code),           -- в чём показывать пользователю
    is_multi    boolean NOT NULL DEFAULT false,         -- несколько значений (стандарты PoE)
    min_value   numeric,                                -- проверка правдоподобия
    max_value   numeric,
    description text                                    -- подсказка для LLM-экстрактора
);

CREATE TABLE attribute_enum_value (
    attribute_id int  NOT NULL REFERENCES attribute (id) ON DELETE CASCADE,
    code         text NOT NULL,                         -- '802.3at'
    label_ru     text NOT NULL,
    synonyms     text[] NOT NULL DEFAULT '{}',          -- {'PoE+','POE+','at'}
    ord          int,                                   -- порядок «лучше/хуже» для TOPSIS
    PRIMARY KEY (attribute_id, code)
);

-- Какие атрибуты относятся к категории и как они участвуют в сравнении
CREATE TABLE category_attribute (
    category_id    int NOT NULL REFERENCES category (id) ON DELETE CASCADE,
    attribute_id   int NOT NULL REFERENCES attribute (id) ON DELETE CASCADE,
    is_required    boolean NOT NULL DEFAULT false,      -- без него карточка неполная
    is_filterable  boolean NOT NULL DEFAULT true,       -- можно задать в запросе
    -- критерий TOPSIS: benefit — чем больше, тем лучше; cost — чем меньше, тем лучше
    criterion      text CHECK (criterion IN ('benefit', 'cost')),
    default_weight numeric(5, 4) CHECK (default_weight >= 0),
    -- подбор аналогов: без выполнения критичного правила аналог несовместим
    is_critical    boolean NOT NULL DEFAULT false,
    compat_rule    text NOT NULL DEFAULT 'ignore'
                   CHECK (compat_rule IN ('equal', 'gte', 'lte', 'superset', 'ignore')),
    applies_if     jsonb,                               -- {"attribute":"bidi","value":true}
    absent_means   jsonb,                               -- значение, если в описании не указано
    PRIMARY KEY (category_id, attribute_id),
    CHECK (NOT is_critical OR compat_rule <> 'ignore')
);

CREATE TABLE brand (
    id          serial PRIMARY KEY,
    name        text NOT NULL UNIQUE,                   -- 'TP-Link'
    aliases     text[] NOT NULL DEFAULT '{}',           -- {'TPLINK','TP Link','ТП-Линк'}
    -- «хороший фабричный Китай против noname»: экспертная оценка, источник обязателен
    tier        text CHECK (tier IN ('noname', 'factory', 'a_brand')),
    tier_source text,
    CHECK (tier IS NULL OR tier_source IS NOT NULL)
);

-- =====================================================================
-- 2. ЗАГРУЗКА (STAGING)
-- =====================================================================

CREATE TABLE import_batch (
    id           bigserial PRIMARY KEY,
    supplier_id  int NOT NULL REFERENCES supplier (id),
    source_uri   text NOT NULL,                         -- путь к файлу или URL API
    file_sha256  text,                                  -- повторный файл не грузим дважды
    status       text NOT NULL DEFAULT 'running'
                 CHECK (status IN ('running', 'done', 'failed', 'skipped')),
    rows_total   int,
    rows_new     int,
    rows_changed int,
    rows_failed  int,
    rows_unchanged int,
    rows_removed int,                                   -- предложения, пропавшие из прайса
    warning      text,                                  -- например, «подозрительно мало строк»
    error        text,
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz
);

-- Строка прайса как есть. Нужна для воспроизводимости и переизвлечения.
CREATE TABLE raw_item (
    id             bigserial PRIMARY KEY,
    batch_id       bigint NOT NULL REFERENCES import_batch (id),
    supplier_id    int NOT NULL REFERENCES supplier (id),
    supplier_sku   text NOT NULL,                       -- артикул поставщика
    payload        jsonb NOT NULL,                      -- исходная строка целиком
    content_hash   text NOT NULL,                       -- sha256 нормализованного payload
    received_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (supplier_id, supplier_sku, content_hash)
);

-- =====================================================================
-- 3. КАТАЛОГ
-- =====================================================================

-- Единый товар (одна модель производителя), к нему сводятся позиции поставщиков
CREATE TABLE product (
    id              bigserial PRIMARY KEY,
    category_id     int NOT NULL REFERENCES category (id),
    brand_id        int REFERENCES brand (id),
    mpn             text,                               -- артикул производителя как есть
    mpn_norm        text,                               -- upper, без пробелов/дефисов, кириллица→латиница
    model_name      text,
    canonical_title text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX product_brand_mpn_uq ON product (brand_id, mpn_norm) WHERE mpn_norm IS NOT NULL;
CREATE INDEX product_mpn_idx ON product (mpn_norm);

-- Позиция у конкретного поставщика (последнее состояние)
CREATE TABLE supplier_item (
    id                bigserial PRIMARY KEY,
    supplier_id       int NOT NULL REFERENCES supplier (id),
    supplier_sku      text NOT NULL,
    last_raw_item_id  bigint REFERENCES raw_item (id),
    content_hash      text NOT NULL,                    -- изменился → переизвлекаем ТТХ
    title             text NOT NULL,                    -- очищенное название
    description       text,                             -- очищенное описание
    brand_raw         text,
    mpn_raw           text,
    ean               text,
    supplier_category text,                             -- категория в терминах поставщика
    category_id       int REFERENCES category (id),
    category_method   text CHECK (category_method IN ('mapping', 'rules', 'knn', 'llm', 'manual')),
    product_id        bigint REFERENCES product (id),
    match_method      text CHECK (match_method IN ('ean', 'mpn', 'fuzzy', 'embedding', 'manual')),
    match_score       real,
    match_status      text NOT NULL DEFAULT 'pending'
                      CHECK (match_status IN ('pending', 'matched', 'new_product', 'needs_review')),
    first_seen        timestamptz NOT NULL DEFAULT now(),
    last_seen         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (supplier_id, supplier_sku)
);
CREATE INDEX supplier_item_product_idx ON supplier_item (product_id);
CREATE INDEX supplier_item_review_idx  ON supplier_item (match_status) WHERE match_status = 'needs_review';

-- Предложение: цена и наличие позиции поставщика
CREATE TABLE offer (
    id               bigserial PRIMARY KEY,
    supplier_item_id bigint NOT NULL UNIQUE REFERENCES supplier_item (id) ON DELETE CASCADE,
    price            numeric(12, 2) NOT NULL CHECK (price > 0),
    currency         char(3) NOT NULL DEFAULT 'RUB',
    price_kind       text NOT NULL DEFAULT 'wholesale'
                     CHECK (price_kind IN ('retail', 'wholesale', 'dealer')),
    stock_qty        int,                               -- NULL = неизвестно (не 0!)
    stock_status     text NOT NULL DEFAULT 'unknown'
                     CHECK (stock_status IN ('in_stock', 'low', 'on_order', 'out_of_stock', 'unknown')),
    pack_size        int NOT NULL DEFAULT 1,            -- бухта 305 м, упаковка 100 шт
    min_order_qty    int NOT NULL DEFAULT 1,
    warranty_months  int,                               -- критерий «надёжность»
    lead_time_days   int,
    checked_at       timestamptz NOT NULL,              -- когда цена подтверждена
    url              text,                              -- карточка товара у поставщика
    is_active        boolean NOT NULL DEFAULT true
);
CREATE INDEX offer_fresh_idx ON offer (checked_at) WHERE is_active;

CREATE TABLE offer_history (
    id           bigserial PRIMARY KEY,
    offer_id     bigint NOT NULL REFERENCES offer (id) ON DELETE CASCADE,
    price        numeric(12, 2),
    stock_status text,
    stock_qty    int,
    recorded_at  timestamptz NOT NULL DEFAULT now()
);

-- =====================================================================
-- 4. ИЗВЛЕЧЕНИЕ ТТХ
-- =====================================================================

-- Один запуск экстрактора = одна конфигурация (метод, модель, версия промпта).
-- Позволяет сравнивать методы в главе 3 на одних и тех же позициях.
CREATE TABLE extraction_run (
    id             serial PRIMARY KEY,
    method         text NOT NULL CHECK (method IN ('feed', 'rules', 'ner', 'llm', 'cascade')),
    model_name     text,                                -- 'qwen2.5-7b-instruct', NULL для rules
    prompt_version text,
    params         jsonb NOT NULL DEFAULT '{}',
    started_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz,
    items_total    int,
    tokens_in      bigint,
    tokens_out     bigint,
    notes          text
);

-- Каждое извлечённое значение с доказательством (цитатой из текста)
CREATE TABLE attribute_extraction (
    id               bigserial PRIMARY KEY,
    run_id           int NOT NULL REFERENCES extraction_run (id) ON DELETE CASCADE,
    supplier_item_id bigint NOT NULL REFERENCES supplier_item (id) ON DELETE CASCADE,
    content_hash     text NOT NULL,                     -- для какой версии текста получено
    attribute_id     int NOT NULL REFERENCES attribute (id),
    value_num        numeric,                           -- в базовой единице
    value_bool       boolean,
    value_enum       text,
    value_text       text,
    value_raw        text NOT NULL,                     -- '1000 Мбит/с' как в тексте
    unit_raw         text,
    evidence         text,                              -- цитата-обоснование
    span_start       int,
    span_end         int,
    confidence       real CHECK (confidence BETWEEN 0 AND 1),
    validation       text NOT NULL DEFAULT 'ok'
                     CHECK (validation IN ('ok', 'unknown_attribute', 'no_evidence', 'value_mismatch',
                                           'bad_unit', 'bad_type', 'bad_enum', 'out_of_range')),
    created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX attr_extr_item_idx ON attribute_extraction (supplier_item_id, attribute_id);
CREATE INDEX attr_extr_run_idx  ON attribute_extraction (run_id);

-- Итоговое значение ТТХ товара после слияния данных всех поставщиков
CREATE TABLE product_attribute (
    id             bigserial PRIMARY KEY,
    product_id     bigint NOT NULL REFERENCES product (id) ON DELETE CASCADE,
    attribute_id   int NOT NULL REFERENCES attribute (id),
    value_num      numeric,
    value_bool     boolean,
    value_enum     text,
    value_text     text,
    confidence     real,
    sources_count  int NOT NULL DEFAULT 1,              -- сколько поставщиков подтвердили
    has_conflict   boolean NOT NULL DEFAULT false,      -- поставщики расходятся
    is_verified    boolean NOT NULL DEFAULT false,      -- проверено человеком
    best_extraction_id bigint REFERENCES attribute_extraction (id) ON DELETE SET NULL,
    updated_at     timestamptz NOT NULL DEFAULT now()
);
-- одно значение на атрибут; для is_multi — одно на каждое значение enum
CREATE UNIQUE INDEX product_attr_uq
    ON product_attribute (product_id, attribute_id, coalesce(value_enum, ''));
CREATE INDEX product_attr_filter_num  ON product_attribute (attribute_id, value_num);
CREATE INDEX product_attr_filter_enum ON product_attribute (attribute_id, value_enum);

-- =====================================================================
-- 5. ПОИСК
-- =====================================================================

-- Текст товара для индексации: название + бренд + артикулы + ТТХ словами
CREATE TABLE search_document (
    product_id   bigint PRIMARY KEY REFERENCES product (id) ON DELETE CASCADE,
    title        text NOT NULL,
    body         text NOT NULL,                         -- 'Коммутатор, 8×RJ45 1 Гбит/с, PoE+ 120 Вт...'
    sku_tokens   text NOT NULL,                         -- все артикулы поставщиков и производителя
    text_hash    text NOT NULL,                         -- изменился → пересчитать эмбеддинг
    tsv          tsvector GENERATED ALWAYS AS (
                     setweight(to_tsvector('simple', coalesce(sku_tokens, '')), 'A') ||
                     setweight(to_tsvector('russian', coalesce(title, '')), 'B') ||
                     setweight(to_tsvector('russian', coalesce(body, '')), 'C')
                 ) STORED,
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX search_document_tsv  ON search_document USING gin (tsv);

-- Размерность не фиксирована в колонке, чтобы сравнивать несколько моделей.
-- HNSW-индекс создаётся отдельно под каждую модель (частичный индекс с приведением типа).
CREATE TABLE product_embedding (
    product_id  bigint NOT NULL REFERENCES product (id) ON DELETE CASCADE,
    model_name  text NOT NULL,                          -- 'bge-m3', 'multilingual-e5-large'
    text_hash   text NOT NULL,
    embedding   vector NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (product_id, model_name)
);
CREATE INDEX product_embedding_bge_m3 ON product_embedding
    USING hnsw ((embedding::vector(1024)) vector_cosine_ops)
    WHERE model_name = 'bge-m3';

-- Журнал запросов: замеры скорости по этапам и попадания в кэш
CREATE TABLE search_log (
    id           bigserial PRIMARY KEY,
    query        text NOT NULL,
    mode         text NOT NULL,                         -- 'bm25' | 'dense' | 'hybrid' | 'hybrid_rerank'
    filters      jsonb,
    result_ids   bigint[],
    timings_ms   jsonb,                                 -- {"parse":2,"bm25":8,"dense":15,"rerank":120}
    cache_hit    boolean NOT NULL DEFAULT false,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- =====================================================================
-- 6. ПОДБОР АНАЛОГОВ И СРАВНЕНИЕ (TOPSIS / ПАРЕТО)
-- =====================================================================

-- Запрос «найди аналог»: по артикулу (оригинал есть в каталоге) или по
-- введённым вручную ТТХ (оригинала в каталоге нет)
CREATE TABLE analog_request (
    id                  bigserial PRIMARY KEY,
    query               text NOT NULL,                  -- 'GLC-LH-SMD' или текст задачи
    original_product_id bigint REFERENCES product (id),
    original_attrs      jsonb NOT NULL,                 -- ТТХ оригинала на момент запроса
    category_id         int NOT NULL REFERENCES category (id),
    group_weights       jsonb NOT NULL,                 -- {"price":0.35,"tech":0.30,...}
    missing_policy      text NOT NULL DEFAULT 'worst',
    timings_ms          jsonb,
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE analog_candidate (
    request_id    bigint NOT NULL REFERENCES analog_request (id) ON DELETE CASCADE,
    product_id    bigint NOT NULL REFERENCES product (id),
    status        text NOT NULL CHECK (status IN ('compatible', 'needs_check', 'incompatible')),
    checks        jsonb NOT NULL,                       -- [{"code","rule","status","message"}, ...]
    offer_id      bigint REFERENCES offer (id),
    closeness     double precision,
    rank          int,
    dominated_by  bigint[],
    imputed       text[],                               -- критерии, заполненные худшим значением
    PRIMARY KEY (request_id, product_id)
);

CREATE TABLE comparison_session (
    id          bigserial PRIMARY KEY,
    category_id int NOT NULL REFERENCES category (id),
    query       text,
    method      text NOT NULL CHECK (method IN ('topsis', 'pareto', 'pareto_topsis')),
    -- [{"code":"price","criterion":"cost","weight":0.4}, ...]
    criteria    jsonb NOT NULL,
    missing_policy text NOT NULL DEFAULT 'worst'
                CHECK (missing_policy IN ('worst', 'exclude_item', 'exclude_criterion')),
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE comparison_item (
    session_id     bigint NOT NULL REFERENCES comparison_session (id) ON DELETE CASCADE,
    product_id     bigint NOT NULL REFERENCES product (id),
    offer_id       bigint REFERENCES offer (id),        -- лучшее предложение на момент расчёта
    raw_values     jsonb NOT NULL,                      -- исходные значения критериев
    norm_values    jsonb NOT NULL,                      -- взвешенные нормализованные
    dist_ideal     double precision,                    -- D+
    dist_anti      double precision,                    -- D-
    closeness      double precision,                    -- C* = D- / (D+ + D-)
    is_pareto      boolean,
    rank           int,
    PRIMARY KEY (session_id, product_id)
);

CREATE TABLE comparison_report (
    id            bigserial PRIMARY KEY,
    session_id    bigint NOT NULL REFERENCES comparison_session (id) ON DELETE CASCADE,
    model_name    text NOT NULL,
    prompt_version text NOT NULL,
    text          text NOT NULL,
    numbers_check boolean,                              -- все числа отчёта совпали с расчётом
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- =====================================================================
-- 7. ЭКСПЕРИМЕНТЫ (глава 3)
-- =====================================================================

CREATE TABLE eval_query (
    id          serial PRIMARY KEY,
    text        text NOT NULL,
    query_type  text NOT NULL CHECK (query_type IN ('sku', 'exact_spec', 'semantic', 'typo', 'mixed')),
    category_id int REFERENCES category (id),
    split       text NOT NULL DEFAULT 'test' CHECK (split IN ('dev', 'test')),
    notes       text
);

-- Оценки релевантности: 0 нерелевантно, 1 частично, 2 подходит, 3 точное совпадение
CREATE TABLE eval_qrel (
    query_id   int NOT NULL REFERENCES eval_query (id) ON DELETE CASCADE,
    product_id bigint NOT NULL REFERENCES product (id),
    relevance  smallint NOT NULL CHECK (relevance BETWEEN 0 AND 3),
    annotator  text NOT NULL,
    PRIMARY KEY (query_id, product_id, annotator)
);

-- Эталон совместимости: эксперт подтверждает или отвергает пару «оригинал — аналог»
CREATE TABLE eval_analog_gold (
    original_product_id  bigint NOT NULL REFERENCES product (id),
    candidate_product_id bigint NOT NULL REFERENCES product (id),
    is_compatible        boolean NOT NULL,
    reason               text,
    annotator            text NOT NULL,
    PRIMARY KEY (original_product_id, candidate_product_id, annotator)
);

-- Эталонные ТТХ, размеченные вручную, для оценки экстрактора
CREATE TABLE extraction_gold (
    supplier_item_id bigint NOT NULL REFERENCES supplier_item (id) ON DELETE CASCADE,
    content_hash     text NOT NULL,
    attribute_id     int NOT NULL REFERENCES attribute (id),
    value_num        numeric,
    value_bool       boolean,
    value_enum       text,
    value_text       text,
    is_absent        boolean NOT NULL DEFAULT false,    -- в тексте этого атрибута нет
    annotator        text NOT NULL,
    PRIMARY KEY (supplier_item_id, attribute_id, annotator)
);

CREATE TABLE eval_run (
    id          serial PRIMARY KEY,
    kind        text NOT NULL CHECK (kind IN ('search', 'extraction', 'analog', 'latency')),
    system      text NOT NULL,                          -- 'legacy_rules', 'bm25', 'dense', 'hybrid', 'hybrid_rerank'
    config      jsonb NOT NULL DEFAULT '{}',
    code_rev    text,                                   -- git-коммит
    hardware    text,                                   -- 'Ryzen 5 5600, 32GB, без GPU'
    started_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE eval_run_result (
    run_id     int NOT NULL REFERENCES eval_run (id) ON DELETE CASCADE,
    query_id   int NOT NULL REFERENCES eval_query (id),
    rank       int NOT NULL,
    product_id bigint NOT NULL REFERENCES product (id),
    score      double precision,
    PRIMARY KEY (run_id, query_id, rank)
);

CREATE TABLE eval_metric (
    run_id     int NOT NULL REFERENCES eval_run (id) ON DELETE CASCADE,
    metric     text NOT NULL,                           -- 'ndcg', 'mrr', 'precision', 'recall', 'f1', 'p95_ms'
    k          int NOT NULL DEFAULT 0,                  -- 0, если k неприменимо
    segment    text NOT NULL DEFAULT 'all',             -- тип запроса или код атрибута
    value      double precision NOT NULL,
    ci_low     double precision,                        -- 95% доверительный интервал (bootstrap)
    ci_high    double precision,
    PRIMARY KEY (run_id, metric, k, segment)
);
