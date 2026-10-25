PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT,
    unit TEXT NOT NULL,
    cost_price INTEGER NOT NULL CHECK(cost_price >= 0),
    selling_price INTEGER NOT NULL CHECK(selling_price >= 0),
    stock_quantity QUANTITY_TEXT NOT NULL CHECK(CAST(stock_quantity AS REAL) >= 0),
    minimum_stock QUANTITY_TEXT NOT NULL CHECK(CAST(minimum_stock AS REAL) >= 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(name COLLATE NOCASE)
);

CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_number TEXT NOT NULL UNIQUE,
    total_amount INTEGER NOT NULL CHECK(total_amount >= 0),
    amount_received INTEGER NOT NULL CHECK(amount_received >= 0),
    change_amount INTEGER NOT NULL CHECK(change_amount >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sale_number_sequences (
    sale_date TEXT PRIMARY KEY,
    last_serial INTEGER NOT NULL CHECK(last_serial >= 0)
);

-- Retain each day's highest number, including when its sales are later deleted.
INSERT INTO sale_number_sequences (sale_date, last_serial)
SELECT substr(transaction_number, 6, 8), MAX(CAST(substr(transaction_number, 15) AS INTEGER))
FROM sales
WHERE transaction_number LIKE 'SALE-________-%'
GROUP BY substr(transaction_number, 6, 8)
ON CONFLICT(sale_date) DO UPDATE
SET last_serial = MAX(sale_number_sequences.last_serial, excluded.last_serial);

CREATE TABLE IF NOT EXISTS sale_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    product_name_snapshot TEXT NOT NULL,
    quantity QUANTITY_TEXT NOT NULL CHECK(CAST(quantity AS REAL) > 0),
    cost_total INTEGER CHECK(cost_total >= 0),
    unit_snapshot TEXT,
    unit_cost_snapshot INTEGER NOT NULL CHECK(unit_cost_snapshot >= 0),
    unit_price_snapshot INTEGER NOT NULL CHECK(unit_price_snapshot >= 0),
    subtotal INTEGER NOT NULL CHECK(subtotal >= 0)
);

CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    change_quantity QUANTITY_TEXT NOT NULL,
    reason TEXT NOT NULL CHECK(reason IN ('initial', 'sale', 'restock', 'adjustment')),
    reference_sale_id INTEGER REFERENCES sales(id),
    note TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_products_name ON products(name);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);
CREATE INDEX IF NOT EXISTS idx_sales_created_at ON sales(created_at);
CREATE INDEX IF NOT EXISTS idx_sale_items_sale_id ON sale_items(sale_id);
CREATE INDEX IF NOT EXISTS idx_sale_items_product_id ON sale_items(product_id);
CREATE INDEX IF NOT EXISTS idx_stock_movements_product_id ON stock_movements(product_id);
