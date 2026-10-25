"""Exact FIFO service regressions; never import app or open the application DB."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

import database
import ledger
import store
from quantities import (from_milli, line_total, parse_id, parse_money,
                        parse_quantity, quantity_step, quantity_text, to_milli)

ROOT = Path(__file__).resolve().parents[1]
NOW = '2026-10-17 12:00:00'


def connect(path):
    conn = sqlite3.connect(path, timeout=10, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    path = tmp_path / 'fifo.db'
    conn = connect(path)
    conn.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8'))
    conn.executescript((ROOT / 'ledger.sql').read_text(encoding='utf-8'))
    monkeypatch.setattr(database, 'DB_PATH', str(path))
    monkeypatch.setattr(store, 'current_time_string', lambda: NOW)
    yield conn, path
    conn.close()


def product(conn, **changes):
    form = dict(action='add_product', name='Rice', unit='kg', cost_price='10',
                selling_price='30', stock_quantity='0', minimum_stock='0')
    form.update(changes)
    assert store.save_product(conn, form) == 'product_added'
    return conn.execute('SELECT MAX(id) FROM products').fetchone()[0]


def restock(conn, pid, quantity='1', cost='10', **changes):
    form = dict(action='restock', product_id=str(pid), quantity=quantity,
                purchase_cost=cost, purchased_on='2026-10-01')
    form.update(changes)
    result = store.change_inventory(conn, form)
    assert result == ('estimated_batch_saved' if form.get('weight_mode') == 'estimated' else 'restock_success')
    return conn.execute('SELECT MAX(id) FROM purchase_batches').fetchone()[0]


def cart(conn, pid, quantity):
    return {str(pid): store.cart_entry(store.product_by_id(conn, pid), Decimal(quantity))}


def sell(conn, pid, quantity, token=None):
    store.checkout(conn, cart(conn, pid, quantity), '1000000', submission_token=token)
    return conn.execute('SELECT * FROM sale_items ORDER BY id DESC LIMIT 1').fetchone()


def batch(conn, bid):
    return conn.execute('SELECT * FROM purchase_batches WHERE id=?', (bid,)).fetchone()


def correct(conn, pid, bid, actual, loss='0'):
    return store.change_inventory(conn, dict(action='correct_batch', product_id=str(pid),
        batch_id=str(bid), actual_weight=actual, loss_quantity=loss, reason='Scale verification'))


def adjust(conn, pid, stock):
    return store.change_inventory(conn, dict(action='adjust', product_id=str(pid),
                                            new_stock=stock, reason='Physical count'))


def void_sale(conn, item):
    # Exercise the ledger primitive in the same transaction as removal of the sale.
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        ledger.restore_item(conn, item, NOW)
        conn.execute("DELETE FROM stock_movements WHERE reference_sale_id=? AND reason='sale'", (item['sale_id'],))
        conn.execute('UPDATE stock_movements SET reference_sale_id=NULL WHERE reference_sale_id=?', (item['sale_id'],))
        conn.execute('DELETE FROM sales WHERE id=?', (item['sale_id'],))


def assert_stock(conn, pid, expected):
    actual = store.product_by_id(conn, pid)['stock_quantity']
    assert isinstance(actual, Decimal)
    assert actual == Decimal(expected)
    remaining = conn.execute('SELECT COALESCE(SUM(remaining_milli),0) FROM purchase_batches WHERE product_id=?', (pid,)).fetchone()[0]
    assert from_milli(remaining) == actual
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def snapshot(conn):
    names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {name: [tuple(row) for row in conn.execute('SELECT * FROM "' + name + '" ORDER BY rowid')] for name in names}


@pytest.mark.parametrize('unit', ['kg', 'KG', 'kilo', 'kilograms', 'liter', 'litres', 'L'])
def test_fractional_units_and_exact_roundtrip(unit):
    assert quantity_step(unit) == '0.001'
    assert parse_quantity('.125', unit) == Decimal('0.125')
    assert from_milli(to_milli(Decimal('123456789.123'))) == Decimal('123456789.123')
    assert quantity_text(Decimal('2.500')) == '2.5'


@pytest.mark.parametrize('value', ['', '0', '-1', '+1', 'NaN', 'Infinity', '1e2', '1,000',
                                  '0.0001', '1.2345', '1000000001', '９', None, True, '1' * 41])
def test_invalid_positive_quantity(value):
    with pytest.raises(ValueError, match='^invalid_quantity$'):
        parse_quantity(value, 'kg', positive=True)


@pytest.mark.parametrize('unit', ['piece', 'sachet', 'bottle', 'pack', 'box'])
def test_countable_units_reject_fractional_quantities(unit):
    assert parse_quantity('2.000', unit) == 2
    assert quantity_step(unit) == '1'
    with pytest.raises(ValueError, match='invalid_quantity'):
        parse_quantity('.5', unit)


@pytest.mark.parametrize('value', ['', '0', '-1', '+1', '1.0', '1e2', ' 1', '1 ', '１２', None, True, '1' * 19])
def test_malformed_identifiers(value):
    with pytest.raises(ValueError, match='^invalid_identifier$'):
        parse_id(value)


@pytest.mark.parametrize('value', ['', '-1', 'NaN', 'Infinity', '1e2', '1,00', '1,000,00',
                                  '1.2.3', '1000000001', '１２', None, True, '1' * 81])
def test_malformed_money(value):
    assert parse_money(value) is None


def test_centavo_rounding_and_quantity_boundaries():
    assert parse_money('₱ 1,234.565') == 123457
    assert parse_money('.005') == 1
    assert parse_money('0') == 0
    assert parse_quantity('1000000000', 'kg') == Decimal('1000000000')
    assert line_total(1, Decimal('.5')) == 1
    with pytest.raises(ValueError, match='invalid_money'):
        line_total(100000000001, Decimal(1))
    with pytest.raises(ValueError, match='invalid_quantity'):
        to_milli(Decimal('.0001'))


def test_fractional_stock_stays_exact_across_repeated_sales(inventory):
    conn, _ = inventory
    pid = product(conn, stock_quantity='1', minimum_stock='.125')
    costs = [sell(conn, pid, '.1')['cost_total'] for _ in range(10)]
    assert costs == [100] * 10
    assert_stock(conn, pid, '0')
    assert conn.execute('SELECT SUM(total_amount) FROM sales').fetchone()[0] == 3000
    assert store.profit_total(conn, '2026-10-17') == 2000
    assert conn.execute('SELECT SUM(remaining_cost) FROM purchase_batches').fetchone()[0] == 0
    assert sum((row[0] for row in conn.execute('SELECT change_quantity FROM stock_movements')), Decimal(0)) == 0


def test_fifo_spans_purchase_dates_and_includes_each_expense_once(inventory):
    conn, _ = inventory
    pid = product(conn)
    later = restock(conn, pid, '2', '20', delivery_cost='1', transport_cost='2', loading_cost='3', other_cost='4', purchased_on='2026-10-02')
    earlier = restock(conn, pid, '1', '10', delivery_cost='2', purchased_on='2026-10-01')
    item = sell(conn, pid, '1.5')
    assert item['cost_total'] == 1950
    assert item['unit_cost_snapshot'] == 1300
    assert item['subtotal'] == 4500
    allocations = conn.execute('SELECT batch_id,quantity_milli,cost_total FROM batch_allocations ORDER BY id').fetchall()
    assert [tuple(row) for row in allocations] == [(earlier, 1000, 1200), (later, 500, 750)]
    assert batch(conn, earlier)['remaining_cost'] == 0
    assert batch(conn, later)['remaining_cost'] == 2250
    assert_stock(conn, pid, '1.5')
    assert sell(conn, pid, '1.5')['cost_total'] == 2250
    assert conn.execute('SELECT SUM(cost_total) FROM sale_items').fetchone()[0] == 4200
    assert_stock(conn, pid, '0')


def test_fifo_ties_use_batch_id_and_cumulative_rounding_conserves_cents(inventory):
    conn, _ = inventory
    pid = product(conn)
    first = restock(conn, pid, '.003', '.01')
    second = restock(conn, pid, '.001', '.02')
    assert [sell(conn, pid, '.001')['cost_total'] for _ in range(4)] == [0, 1, 0, 2]
    assert [row[0] for row in conn.execute('SELECT batch_id FROM batch_allocations ORDER BY id')] == [first, first, first, second]
    assert_stock(conn, pid, '0')
    assert conn.execute('SELECT SUM(remaining_cost) FROM purchase_batches').fetchone()[0] == 0


def test_estimate_cannot_be_sold_until_verified(inventory):
    conn, _ = inventory
    pid = product(conn)
    bid = restock(conn, pid, '25', '2600', weight_mode='estimated', delivery_cost='100')
    assert_stock(conn, pid, '0')
    assert batch(conn, bid)['status'] == 'estimated'
    assert batch(conn, bid)['actual_weight_milli'] is None
    assert batch(conn, bid)['remaining_cost'] == 270000
    before = snapshot(conn)
    with pytest.raises(ValueError, match='not_enough_stock'):
        sell(conn, pid, '.001')
    assert snapshot(conn) == before
    assert correct(conn, pid, bid, '50.125', '.125') == 'batch_corrected'
    assert_stock(conn, pid, '50')
    assert batch(conn, bid)['original_weight_milli'] == 25000
    assert batch(conn, bid)['actual_weight_milli'] == 50125
    assert batch(conn, bid)['loss_milli'] == 125
    assert sell(conn, pid, '1')['cost_total'] == 5400
    assert conn.execute('SELECT COUNT(*) FROM batch_corrections').fetchone()[0] == 1


def test_correction_after_partial_sale_preserves_historical_cogs(inventory):
    conn, _ = inventory
    pid = product(conn)
    bid = restock(conn, pid, '10', '100')
    first = sell(conn, pid, '2')
    assert first['cost_total'] == 2000
    saved = tuple(first)
    assert correct(conn, pid, bid, '8.125', '.125') == 'batch_corrected'
    assert_stock(conn, pid, '6')
    assert tuple(conn.execute('SELECT * FROM sale_items WHERE id=?', (first['id'],)).fetchone()) == saved
    assert batch(conn, bid)['remaining_cost'] == 8000
    assert sell(conn, pid, '3')['cost_total'] == 4000
    assert sell(conn, pid, '3')['cost_total'] == 4000
    assert_stock(conn, pid, '0')
    assert conn.execute('SELECT SUM(cost_total) FROM sale_items').fetchone()[0] == 10000
    assert store.profit_total(conn, NOW[:10]) == 14000


@pytest.mark.parametrize('actual,error', [('1.999', 'weight_below_consumed'), ('2', 'weight_cost_remaining')])
def test_correction_rejects_consumed_weight_or_stranded_cost_atomically(inventory, actual, error):
    conn, _ = inventory
    pid = product(conn)
    bid = restock(conn, pid, '10', '100')
    sell(conn, pid, '2')
    before = snapshot(conn)
    with pytest.raises(ValueError, match=error):
        correct(conn, pid, bid, actual)
    assert snapshot(conn) == before


def test_zero_cost_allows_correction_to_zero_remaining_then_return(inventory):
    conn, _ = inventory
    pid = product(conn, cost_price='0', selling_price='0')
    bid = restock(conn, pid, '2', '0')
    item = sell(conn, pid, '1')
    correct(conn, pid, bid, '1')
    assert_stock(conn, pid, '0')
    assert batch(conn, bid)['remaining_cost'] == batch(conn, bid)['basis_milli'] == 0
    void_sale(conn, item)
    assert_stock(conn, pid, '1')
    assert sell(conn, pid, '1')['cost_total'] == 0
    assert_stock(conn, pid, '0')


def test_rounded_zero_remaining_cost_can_be_corrected_and_resold(inventory):
    conn, _ = inventory
    pid = product(conn)
    bid = restock(conn, pid, '2', '.01')
    item = sell(conn, pid, '1')
    assert item['cost_total'] == 1
    correct(conn, pid, bid, '1')
    assert_stock(conn, pid, '0')
    void_sale(conn, item)
    assert batch(conn, bid)['remaining_cost'] == 1
    assert sell(conn, pid, '1')['cost_total'] == 1


def test_return_after_correction_and_negative_adjustment_conserves_cost(inventory):
    conn, _ = inventory
    pid = product(conn)
    bid = restock(conn, pid, '10', '100')
    item = sell(conn, pid, '2')
    correct(conn, pid, bid, '8')
    adjust(conn, pid, '3')
    movement_cost = conn.execute('SELECT cost_total FROM batch_allocations WHERE movement_id IS NOT NULL').fetchone()[0]
    assert movement_cost == 4000
    void_sale(conn, item)
    assert_stock(conn, pid, '5')
    assert batch(conn, bid)['remaining_cost'] == 6000
    assert sell(conn, pid, '5')['cost_total'] == 6000
    assert_stock(conn, pid, '0')
    assert conn.execute('SELECT SUM(cost_total) FROM batch_allocations').fetchone()[0] == 10000


def test_positive_adjustment_is_separate_batch_and_sale_return_restores_original(inventory):
    conn, _ = inventory
    pid = product(conn)
    original = restock(conn, pid, '2', '40')
    item = sell(conn, pid, '1')
    adjust(conn, pid, '3')
    added = conn.execute("SELECT * FROM purchase_batches WHERE status='adjustment'").fetchone()
    assert added['remaining_cost'] == 2000
    void_sale(conn, item)
    assert_stock(conn, pid, '4')
    assert batch(conn, original)['remaining_cost'] == 4000
    assert batch(conn, added['id'])['remaining_cost'] == 2000
    assert sell(conn, pid, '4')['cost_total'] == 6000


def test_return_after_multiple_corrections_and_sales_keeps_each_historical_cost(inventory):
    conn, _ = inventory
    pid = product(conn)
    bid = restock(conn, pid, '10', '100')
    first = sell(conn, pid, '2')
    correct(conn, pid, bid, '8')
    second = sell(conn, pid, '3')
    correct(conn, pid, bid, '9')
    void_sale(conn, first)
    assert_stock(conn, pid, '6')
    assert batch(conn, bid)['remaining_cost'] == 6000
    assert conn.execute('SELECT cost_total FROM sale_items WHERE id=?', (second['id'],)).fetchone()[0] == 4000
    void_sale(conn, second)
    assert_stock(conn, pid, '9')
    assert batch(conn, bid)['remaining_cost'] == 10000
    assert sell(conn, pid, '9')['cost_total'] == 10000


def test_legacy_item_return_uses_saved_cost_not_current_product_cost(inventory):
    conn, _ = inventory
    pid = product(conn, stock_quantity='1', cost_price='10')
    with conn:
        sid = conn.execute("INSERT INTO sales(transaction_number,total_amount,amount_received,change_amount,created_at) VALUES('LEGACY',1000,1000,0,?)", (NOW,)).lastrowid
        iid = conn.execute('INSERT INTO sale_items(sale_id,product_id,product_name_snapshot,quantity,unit_cost_snapshot,unit_price_snapshot,subtotal) VALUES(?,?,?,?,?,?,?)', (sid,pid,'Old Rice',Decimal('.5'),1400,2000,1000)).lastrowid
    item = conn.execute('SELECT * FROM sale_items WHERE id=?', (iid,)).fetchone()
    void_sale(conn, item)
    returned = conn.execute("SELECT * FROM purchase_batches WHERE status='return'").fetchone()
    assert returned['remaining_cost'] == 700
    assert_stock(conn, pid, '1.5')
    assert sell(conn, pid, '1.5')['cost_total'] == 1700


def test_price_change_requires_new_quote_and_never_reprices_saved_sale(inventory):
    conn, _ = inventory
    pid = product(conn, stock_quantity='2')
    old_cart = cart(conn, pid, '.5')
    first = sell(conn, pid, '.5')
    with conn:
        conn.execute('UPDATE products SET selling_price=4000 WHERE id=?', (pid,))
    before = snapshot(conn)
    with pytest.raises(ValueError, match='cart_price_changed'):
        store.checkout(conn, old_cart, '100')
    assert snapshot(conn) == before
    second = sell(conn, pid, '.5')
    assert second['subtotal'] == 2000
    assert conn.execute('SELECT subtotal FROM sale_items WHERE id=?', (first['id'],)).fetchone()[0] == 1500
    assert_stock(conn, pid, '1')


def test_persistent_token_replay_rejected_even_after_sale_deleted(inventory):
    conn, path = inventory
    pid = product(conn, stock_quantity='2')
    item = sell(conn, pid, '.5', token='unique-submit-token')
    other = connect(path)
    try:
        before = snapshot(conn)
        with pytest.raises(ValueError, match='sale_invalid'):
            sell(other, pid, '.5', token='unique-submit-token')
        assert snapshot(conn) == before
        void_sale(conn, item)
        assert_stock(conn, pid, '2')
        assert conn.execute('SELECT sale_id FROM checkout_receipts').fetchone()[0] is None
        with pytest.raises(ValueError, match='sale_invalid'):
            sell(other, pid, '.5', token='unique-submit-token')
        assert_stock(conn, pid, '2')
    finally:
        other.close()


@pytest.mark.parametrize('same_token', [False, True])
def test_concurrent_checkout_serializes_stock_and_replay(inventory, same_token):
    conn, path = inventory
    pid = product(conn, stock_quantity='1')
    sale_cart = cart(conn, pid, '.75')
    ready = Barrier(2)

    def worker(index):
        own = connect(path)
        try:
            ready.wait(timeout=5)
            try:
                store.checkout(own, sale_cart, '100', submission_token='shared' if same_token else f'worker-{index}')
                return 'ok'
            except ValueError as exc:
                return str(exc)
        finally:
            own.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, range(2)))
    assert sorted(results) == sorted(['ok', 'sale_invalid' if same_token else 'not_enough_stock'])
    assert_stock(conn, pid, '.25')
    assert conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0] == 1
    assert conn.execute('SELECT COUNT(*) FROM checkout_receipts').fetchone()[0] == 1
    assert conn.execute('SELECT SUM(cost_total) FROM batch_allocations').fetchone()[0] == 750


@pytest.mark.parametrize('target', ['sale_items', 'batch_allocations', 'stock_movements'])
def test_checkout_trigger_failure_rolls_back_entire_transaction_and_token(inventory, target):
    conn, _ = inventory
    pid = product(conn, stock_quantity='1')
    conn.execute(f"CREATE TRIGGER fail_write BEFORE INSERT ON {target} BEGIN SELECT RAISE(ABORT, 'forced failure'); END")
    before = snapshot(conn)
    with pytest.raises(sqlite3.IntegrityError, match='forced failure'):
        sell(conn, pid, '.25', token='retry-after-rollback')
    assert snapshot(conn) == before
    conn.execute('DROP TRIGGER fail_write')
    assert sell(conn, pid, '.25', token='retry-after-rollback')['cost_total'] == 250
    assert_stock(conn, pid, '.75')


@pytest.mark.parametrize('operation,target', [('restock', 'stock_movements'), ('correct', 'stock_movements'), ('adjust', 'batch_allocations')])
def test_inventory_trigger_failure_rolls_back_every_ledger_write(inventory, operation, target):
    conn, _ = inventory
    pid = product(conn)
    bid = restock(conn, pid, '2', '20')
    conn.execute(f"CREATE TRIGGER fail_write BEFORE INSERT ON {target} BEGIN SELECT RAISE(ABORT, 'forced failure'); END")
    before = snapshot(conn)
    with pytest.raises(sqlite3.IntegrityError, match='forced failure'):
        if operation == 'restock':
            restock(conn, pid)
        elif operation == 'correct':
            correct(conn, pid, bid, '3')
        else:
            adjust(conn, pid, '1')
    assert snapshot(conn) == before


@pytest.mark.parametrize('field,value,error', [('quantity','.0001','invalid_quantity'), ('quantity','-1','invalid_quantity'),
    ('product_id','1.0','invalid_identifier'), ('purchase_cost','NaN','invalid_money'),
    ('delivery_cost','1,00','invalid_money'), ('loss_quantity','1','weight_below_consumed'),
    ('purchased_on','2026-02-30','invalid_purchase_date'), ('purchased_on','2099-01-01','invalid_purchase_date'),
    ('weight_mode','unknown','invalid_action')])
def test_invalid_restock_is_atomic(inventory, field, value, error):
    conn, _ = inventory
    pid = product(conn)
    before = snapshot(conn)
    form = dict(action='restock', product_id=str(pid), quantity='1', purchase_cost='10')
    form[field] = value
    with pytest.raises(ValueError, match=error):
        store.change_inventory(conn, form)
    assert snapshot(conn) == before


@pytest.mark.parametrize('mutation,error', [('quantity','invalid_quantity'), ('duplicate','sale_invalid'),
                                         ('identifier','invalid_identifier'), ('entry','sale_invalid'), ('payment','amount_below_total')])
def test_malformed_checkout_is_atomic(inventory, mutation, error):
    conn, _ = inventory
    pid = product(conn, stock_quantity='1')
    sale_cart = cart(conn, pid, '.5')
    amount = '100'
    if mutation == 'quantity':
        sale_cart[str(pid)]['quantity'] = '1e0'
    elif mutation == 'duplicate':
        sale_cart['0' + str(pid)] = dict(sale_cart[str(pid)])
    elif mutation == 'identifier':
        sale_cart['1.0'] = sale_cart.pop(str(pid))
    elif mutation == 'entry':
        sale_cart[str(pid)] = 'invalid'
    else:
        amount = 'NaN'
    before = snapshot(conn)
    with pytest.raises(ValueError, match=error):
        store.checkout(conn, sale_cart, amount, submission_token='bad-input')
    assert snapshot(conn) == before


def test_archived_names_are_reserved_and_archived_stock_cannot_be_sold(inventory):
    conn, _ = inventory
    pid = product(conn, stock_quantity='1')
    sale_cart = cart(conn, pid, '.5')
    assert store.save_product(conn, dict(action='archive_product', product_id=str(pid))) == 'product_archived'
    before = snapshot(conn)
    with pytest.raises(ValueError, match='archived_name_exists'):
        product(conn, name='rICE')
    with pytest.raises(ValueError, match='product_not_found'):
        store.checkout(conn, sale_cart, '100')
    assert snapshot(conn) == before
    assert store.save_product(conn, dict(action='restore_product', product_id=str(pid))) == 'product_restored'
    with pytest.raises(ValueError, match='product_exists'):
        product(conn, name='RICE')
    sell(conn, pid, '.5')
    assert_stock(conn, pid, '.5')


@pytest.mark.parametrize('history', ['sold_out', 'estimated', 'adjusted_to_zero'])
def test_unit_change_blocked_by_history_even_with_zero_stock(inventory, history):
    conn, _ = inventory
    pid = product(conn)
    if history == 'estimated':
        restock(conn, pid, weight_mode='estimated')
    else:
        restock(conn, pid)
        if history == 'sold_out':
            sell(conn, pid, '1')
        else:
            adjust(conn, pid, '0')
    assert_stock(conn, pid, '0')
    form = dict(action='edit_product', product_id=str(pid), name='Rice', unit='piece', cost_price='10', selling_price='30', minimum_stock='0')
    before = snapshot(conn)
    with pytest.raises(ValueError, match='unit_has_history'):
        store.save_product(conn, form)
    assert snapshot(conn) == before
    form['unit'] = 'kilograms'
    assert store.save_product(conn, form) == 'product_updated'
    assert conn.execute('SELECT unit_snapshot FROM purchase_batches').fetchone()[0] == 'kg'


def test_unused_product_can_change_unit_and_edit_cannot_overwrite_stock(inventory):
    conn, _ = inventory
    pid = product(conn)
    form = dict(action='edit_product', product_id=str(pid), name='Rice', unit='piece', cost_price='10', selling_price='30', minimum_stock='0', stock_quantity='999')
    assert store.save_product(conn, form) == 'product_updated'
    assert_stock(conn, pid, '0')
    assert store.product_by_id(conn, pid)['unit'] == 'piece'


def test_low_price_requires_explicit_confirmation(inventory):
    conn, _ = inventory
    before = snapshot(conn)
    with pytest.raises(ValueError, match='confirm_low_price'):
        product(conn, selling_price='5')
    assert snapshot(conn) == before
    pid = product(conn, selling_price='5', confirm_low_price='on')
    assert store.product_by_id(conn, pid)['selling_price'] == 500
