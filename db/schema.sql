-- Схема БД прототипа управленческой аналитики EXPIM (SQLite).
-- Деньги хранятся в копейках (INTEGER), чтобы не было ошибок округления float.
-- Даты — ISO-строки YYYY-MM-DD (в SQLite они корректно сравниваются как строки).

PRAGMA foreign_keys = ON;

-- ───────────── Справочники ─────────────

CREATE TABLE IF NOT EXISTS marketplaces (
    id    INTEGER PRIMARY KEY,
    code  TEXT NOT NULL UNIQUE,          -- 'ozon', 'wb'
    name  TEXT NOT NULL
);

-- Единый товар компании (наш SKU), не зависит от площадки.
CREATE TABLE IF NOT EXISTS products (
    id    INTEGER PRIMARY KEY,
    sku   TEXT NOT NULL UNIQUE,
    name  TEXT NOT NULL
);

-- Карточка товара на площадке: у одного товара на Ozon и WB разные идентификаторы.
CREATE TABLE IF NOT EXISTS marketplace_offers (
    id              INTEGER PRIMARY KEY,
    product_id      INTEGER NOT NULL REFERENCES products(id),
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    external_sku    TEXT NOT NULL,       -- offer_id / sku Ozon, nm_id WB
    UNIQUE (marketplace_id, external_sku)
);

-- ───────────── Сырой слой ─────────────
-- Каждая запись API хранится как пришла. По хешу видно, что запись изменилась задним числом.
CREATE TABLE IF NOT EXISTS raw_events (
    id              INTEGER PRIMARY KEY,
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    endpoint        TEXT NOT NULL,       -- 'postings', 'transactions', 'report_detail', ...
    external_id     TEXT NOT NULL,
    payload         TEXT NOT NULL,       -- JSON как есть
    payload_hash    TEXT NOT NULL,
    first_seen_at   TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (marketplace_id, endpoint, external_id)
);

-- Журнал загрузок: контроль полноты (сколько пришло, сколько новых, сколько изменилось).
CREATE TABLE IF NOT EXISTS sync_runs (
    id              INTEGER PRIMARY KEY,
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    received        INTEGER NOT NULL DEFAULT 0,
    inserted        INTEGER NOT NULL DEFAULT 0,
    changed         INTEGER NOT NULL DEFAULT 0,
    unchanged       INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'running'   -- running / ok / error
);

-- ───────────── Ядро учёта ─────────────

-- Поступления (партии). Каждая партия — свой слой FIFO.
CREATE TABLE IF NOT EXISTS purchases (
    id              INTEGER PRIMARY KEY,
    product_id      INTEGER NOT NULL REFERENCES products(id),
    purchase_date   TEXT NOT NULL,
    qty             INTEGER NOT NULL CHECK (qty > 0),
    unit_cost_kop   INTEGER NOT NULL CHECK (unit_cost_kop >= 0),
    source          TEXT NOT NULL DEFAULT 'manual',   -- 'erp', 'manual'
    external_id     TEXT,                              -- номер документа во внешней системе
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS sales (
    id              INTEGER PRIMARY KEY,
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    product_id      INTEGER NOT NULL REFERENCES products(id),
    sale_date       TEXT NOT NULL,
    qty             INTEGER NOT NULL CHECK (qty > 0),
    unit_price_kop  INTEGER NOT NULL CHECK (unit_price_kop >= 0),
    external_id     TEXT,            -- id операции на площадке; NULL у ручных
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (marketplace_id, external_id)   -- идемпотентная загрузка (upsert)
);

-- Возвраты. В прототипе хранятся, в FIFO пока не участвуют (см. README «Ограничения»).
CREATE TABLE IF NOT EXISTS returns (
    id              INTEGER PRIMARY KEY,
    sale_id         INTEGER NOT NULL REFERENCES sales(id),
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    return_date     TEXT NOT NULL,
    qty             INTEGER NOT NULL CHECK (qty > 0),
    external_id     TEXT,
    UNIQUE (marketplace_id, external_id)
);

-- Расходы площадки. Привязка к конкретной продаже или к товару на площадке за период.
CREATE TABLE IF NOT EXISTS expenses (
    id              INTEGER PRIMARY KEY,
    marketplace_id  INTEGER NOT NULL REFERENCES marketplaces(id),
    product_id      INTEGER REFERENCES products(id),
    sale_id         INTEGER REFERENCES sales(id) ON DELETE CASCADE,
    expense_date    TEXT NOT NULL,
    type            TEXT NOT NULL CHECK (type IN ('commission', 'logistics', 'ads', 'storage', 'other')),
    amount_kop      INTEGER NOT NULL CHECK (amount_kop >= 0),
    external_id     TEXT,
    UNIQUE (marketplace_id, external_id),
    CHECK (sale_id IS NOT NULL OR product_id IS NOT NULL)
);

-- Результат FIFO: какая партия и в каком количестве списана в каждую продажу.
-- Отсюда детализация «из чего сложилась себестоимость». Таблица производная:
-- при любом изменении данных товара она пересчитывается с нуля.
CREATE TABLE IF NOT EXISTS fifo_allocations (
    id              INTEGER PRIMARY KEY,
    sale_id         INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    purchase_id     INTEGER NOT NULL REFERENCES purchases(id),
    qty             INTEGER NOT NULL CHECK (qty > 0),
    unit_cost_kop   INTEGER NOT NULL,
    cost_kop        INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_sales_date         ON sales (sale_date);
CREATE INDEX IF NOT EXISTS ix_sales_product      ON sales (product_id, sale_date);
CREATE INDEX IF NOT EXISTS ix_purchases_product  ON purchases (product_id, purchase_date);
CREATE INDEX IF NOT EXISTS ix_expenses_sale      ON expenses (sale_id);
CREATE INDEX IF NOT EXISTS ix_expenses_date      ON expenses (expense_date);
CREATE INDEX IF NOT EXISTS ix_alloc_sale         ON fifo_allocations (sale_id);
CREATE INDEX IF NOT EXISTS ix_alloc_purchase     ON fifo_allocations (purchase_id);
