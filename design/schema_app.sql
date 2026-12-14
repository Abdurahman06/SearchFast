-- Пользователи клиентских приложений, избранное (список сравнения) и подписки.
-- Применяется идемпотентно поверх schema.sql (searchfast.app_store.ensure_schema).
-- Хранится минимум персональных данных: id Telegram, имя и username — только для приветствия.

CREATE TABLE IF NOT EXISTS app_user (
    id          bigint PRIMARY KEY,                    -- id пользователя Telegram
    first_name  text,
    username    text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    seen_at     timestamptz NOT NULL DEFAULT now()
);

-- Список сравнения пользователя (общий для бота и Mini App)
CREATE TABLE IF NOT EXISTS compare_item (
    user_id     bigint NOT NULL REFERENCES app_user (id) ON DELETE CASCADE,
    product_id  bigint NOT NULL REFERENCES product (id) ON DELETE CASCADE,
    added_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, product_id)
);

-- Подписка на изменение цены и наличия
CREATE TABLE IF NOT EXISTS subscription (
    id           bigserial PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES app_user (id) ON DELETE CASCADE,
    product_id   bigint NOT NULL REFERENCES product (id) ON DELETE CASCADE,
    kind         text NOT NULL CHECK (kind IN ('price_drop', 'in_stock', 'any_change')),
    target_price numeric(12, 2),                       -- уведомить, когда цена ≤ target (NULL — любое снижение)
    last_price   numeric(12, 2),                       -- состояние на момент последнего уведомления
    last_stock   text,
    is_active    boolean NOT NULL DEFAULT true,
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, product_id, kind)
);

-- Уведомления к отправке; бот забирает их через API и подтверждает доставку
CREATE TABLE IF NOT EXISTS notification (
    id              bigserial PRIMARY KEY,
    subscription_id bigint REFERENCES subscription (id) ON DELETE CASCADE,
    user_id         bigint NOT NULL,
    product_id      bigint NOT NULL,
    text            text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    sent_at         timestamptz
);
CREATE INDEX IF NOT EXISTS notification_pending_idx ON notification (created_at) WHERE sent_at IS NULL;

-- Данные уведомления, кроме текста (например, параметры комплекта: бот присылает смету файлом)
ALTER TABLE notification ADD COLUMN IF NOT EXISTS payload jsonb;
ALTER TABLE notification ALTER COLUMN subscription_id DROP NOT NULL;
