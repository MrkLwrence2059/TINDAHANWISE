CREATE TABLE IF NOT EXISTS purchase_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK(status IN ('estimated', 'verified', 'opening', 'adjustment', 'return')),
    supplier TEXT NOT NULL DEFAULT '',
    purchased_on TEXT NOT NULL,
    created_at TEXT NOT NULL,
    unit_snapshot TEXT NOT NULL,
    original_weight_milli INTEGER NOT NULL CHECK(original_weight_milli > 0),
    actual_weight_milli INTEGER CHECK(actual_weight_milli > 0),
    loss_milli INTEGER NOT NULL DEFAULT 0 CHECK(loss_milli >= 0),
    received_milli INTEGER NOT NULL CHECK(received_milli >= 0),
    remaining_milli INTEGER NOT NULL CHECK(remaining_milli >= 0 AND remaining_milli <= received_milli),
    purchase_cost INTEGER NOT NULL CHECK(purchase_cost >= 0),
    delivery_cost INTEGER NOT NULL DEFAULT 0 CHECK(delivery_cost >= 0),
    transport_cost INTEGER NOT NULL DEFAULT 0 CHECK(transport_cost >= 0),
    loading_cost INTEGER NOT NULL DEFAULT 0 CHECK(loading_cost >= 0),
    other_cost INTEGER NOT NULL DEFAULT 0 CHECK(other_cost >= 0),
    remaining_cost INTEGER NOT NULL CHECK(remaining_cost >= 0),
    basis_milli INTEGER NOT NULL CHECK(basis_milli >= 0),
    basis_cost INTEGER NOT NULL CHECK(basis_cost >= 0),
    note TEXT NOT NULL DEFAULT '',
    source_movement_id INTEGER UNIQUE REFERENCES stock_movements(id) ON DELETE SET NULL,
    CHECK(status != 'estimated' OR (received_milli = 0 AND remaining_milli = 0)),
    CHECK(remaining_cost <= purchase_cost + delivery_cost + transport_cost + loading_cost + other_cost)
);
CREATE INDEX IF NOT EXISTS idx_batches_fifo ON purchase_batches(product_id, purchased_on, id);
CREATE TABLE IF NOT EXISTS checkout_receipts (
    token_hash TEXT PRIMARY KEY,
    sale_id INTEGER REFERENCES sales(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batch_allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES purchase_batches(id),
    sale_item_id INTEGER REFERENCES sale_items(id) ON DELETE CASCADE,
    movement_id INTEGER REFERENCES stock_movements(id) ON DELETE CASCADE,
    quantity_milli INTEGER NOT NULL CHECK(quantity_milli > 0),
    cost_total INTEGER NOT NULL CHECK(cost_total >= 0),
    CHECK(sale_item_id IS NOT NULL OR movement_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_allocations_sale ON batch_allocations(sale_item_id);
CREATE INDEX IF NOT EXISTS idx_allocations_batch ON batch_allocations(batch_id);
CREATE TABLE IF NOT EXISTS batch_corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES purchase_batches(id) ON DELETE CASCADE,
    previous_actual_milli INTEGER,
    actual_milli INTEGER NOT NULL,
    previous_loss_milli INTEGER NOT NULL,
    loss_milli INTEGER NOT NULL,
    previous_remaining_milli INTEGER NOT NULL,
    remaining_milli INTEGER NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
