"""FIFO quantity/cost ledger. Call mutations inside a write transaction."""
from decimal import Decimal

from quantities import from_milli, line_total, round_cents, to_milli


def add_batch(conn, product, quantity, cost, now, *, status='verified', original=None,
              actual=None, loss=0, expenses=(0, 0, 0, 0), supplier='', purchased_on=None, note=''):
    milli = to_milli(quantity)
    original_milli = to_milli(original if original is not None else quantity)
    actual_milli = to_milli(actual) if actual is not None else None
    total_cost = cost + sum(expenses)
    return conn.execute(
        'INSERT INTO purchase_batches (product_id, status, supplier, purchased_on, created_at, '
        'unit_snapshot, original_weight_milli, actual_weight_milli, loss_milli, received_milli, '
        'remaining_milli, purchase_cost, delivery_cost, transport_cost, loading_cost, other_cost, '
        'remaining_cost, basis_milli, basis_cost, note) VALUES (' + ','.join(['?'] * 20) + ')',
        (product['id'], status, supplier, purchased_on or now[:10], now, product['unit'],
         original_milli, actual_milli, to_milli(loss), milli, milli, cost, *expenses,
         total_cost, milli, total_cost, note),
    ).lastrowid


def ensure_batches(conn, product):
    """Support imported stock without inventing historical purchase receipts."""
    rows = conn.execute('SELECT COUNT(*) AS n, COALESCE(SUM(remaining_milli), 0) AS remaining '
                        'FROM purchase_batches WHERE product_id = ?', (product['id'],)).fetchone()
    stock = to_milli(product['stock_quantity'])
    if not rows['n'] and stock:
        add_batch(conn, product, product['stock_quantity'],
                  line_total(product['cost_price'], product['stock_quantity']), product['created_at'],
                  status='opening', note='legacy_opening_balance')
    elif rows['remaining'] != stock:
        raise ValueError('batch_stock_mismatch')


def consume(conn, product_id, quantity, *, sale_item_id=None, movement_id=None):
    needed = to_milli(quantity)
    batches = conn.execute('SELECT * FROM purchase_batches WHERE product_id = ? '
                           "AND status != 'estimated' AND remaining_milli > 0 "
                           'ORDER BY purchased_on, id', (product_id,)).fetchall()
    if sum(batch['remaining_milli'] for batch in batches) < needed:
        raise ValueError('insufficient_stock')
    cost_total = 0
    for batch in batches:
        take = min(needed, batch['remaining_milli'])
        used = batch['basis_milli'] - batch['remaining_milli']
        rounded_cost = round_cents(Decimal(batch['basis_cost']) * (used + take) / batch['basis_milli'])
        cost = rounded_cost - (batch['basis_cost'] - batch['remaining_cost'])
        conn.execute('UPDATE purchase_batches SET remaining_milli = remaining_milli - ?, '
                     'remaining_cost = remaining_cost - ? WHERE id = ?', (take, cost, batch['id']))
        conn.execute('INSERT INTO batch_allocations (batch_id, sale_item_id, movement_id, quantity_milli, cost_total) '
                     'VALUES (?, ?, ?, ?, ?)', (batch['id'], sale_item_id, movement_id, take, cost))
        cost_total += cost
        needed -= take
        if not needed:
            break
    return cost_total


def restore_item(conn, item, now):
    product = conn.execute('SELECT * FROM products WHERE id = ?', (item['product_id'],)).fetchone()
    remaining = conn.execute('SELECT COALESCE(SUM(remaining_milli), 0) FROM purchase_batches '
                             'WHERE product_id = ?', (product['id'],)).fetchone()[0]
    difference = to_milli(product['stock_quantity']) - remaining
    if difference > 0:
        # Legacy integrations recorded positive movements without purchase batches or notes.
        # Reconcile only a fully explained difference, linking each source exactly once.
        movements = conn.execute(
            "SELECT m.* FROM stock_movements m WHERE m.product_id = ? AND m.note IS NULL "
            "AND m.reason IN ('restock', 'adjustment') AND CAST(m.change_quantity AS NUMERIC) > 0 "
            'AND NOT EXISTS (SELECT 1 FROM purchase_batches b WHERE b.source_movement_id = m.id)',
            (product['id'],),
        ).fetchall()
        if movements and sum(to_milli(m['change_quantity']) for m in movements) == difference:
            for movement in movements:
                batch_id = add_batch(conn, product, movement['change_quantity'],
                                     line_total(product['cost_price'], movement['change_quantity']),
                                     movement['created_at'], status='adjustment', note='legacy_stock_movement')
                conn.execute('UPDATE purchase_batches SET source_movement_id = ? WHERE id = ?',
                             (movement['id'], batch_id))
    ensure_batches(conn, product)
    allocations = conn.execute('SELECT * FROM batch_allocations WHERE sale_item_id = ?', (item['id'],)).fetchall()
    if allocations:
        for allocation in allocations:
            conn.execute('UPDATE purchase_batches SET remaining_milli = remaining_milli + ?, '
                         'remaining_cost = remaining_cost + ?, basis_milli = remaining_milli + ?, '
                         'basis_cost = remaining_cost + ? WHERE id = ?',
                         (allocation['quantity_milli'], allocation['cost_total'], allocation['quantity_milli'],
                          allocation['cost_total'], allocation['batch_id']))
    else:
        # Pre-migration sales have only their saved historical unit cost, not a purchase provenance.
        cost = item['cost_total'] if item['cost_total'] is not None else line_total(item['unit_cost_snapshot'], item['quantity'])
        add_batch(conn, product, item['quantity'], cost, now, status='return', note='legacy_sale_return')
    conn.execute('UPDATE products SET stock_quantity = ?, updated_at = ? WHERE id = ?',
                 (product['stock_quantity'] + item['quantity'], now, product['id']))


def correct_weight(conn, batch, actual, loss, note, now):
    actual_milli, loss_milli = to_milli(actual), to_milli(loss)
    sellable = actual_milli - loss_milli
    consumed = batch['received_milli'] - batch['remaining_milli']
    if sellable <= 0 or sellable < consumed:
        raise ValueError('weight_below_consumed')
    remaining = sellable - consumed
    if remaining == 0 and batch['remaining_cost']:
        raise ValueError('weight_cost_remaining')
    conn.execute('INSERT INTO batch_corrections (batch_id, previous_actual_milli, actual_milli, '
                 'previous_loss_milli, loss_milli, previous_remaining_milli, remaining_milli, note, created_at) '
                 'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                 (batch['id'], batch['actual_weight_milli'], actual_milli, batch['loss_milli'], loss_milli,
                  batch['remaining_milli'], remaining, note, now))
    conn.execute("UPDATE purchase_batches SET status = 'verified', actual_weight_milli = ?, loss_milli = ?, "
                 'received_milli = ?, remaining_milli = ?, basis_milli = ?, basis_cost = remaining_cost WHERE id = ?',
                 (actual_milli, loss_milli, sellable, remaining, remaining, batch['id']))
    return from_milli(remaining - batch['remaining_milli'])
