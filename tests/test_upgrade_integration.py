"""Integration checks on disposable databases, including real CSRF transport."""
from contextlib import closing
from decimal import Decimal
from html.parser import HTMLParser

import pytest

import database
import ledger
import seed_demo
import store
from quantities import unit_cost_from_milli


@pytest.fixture
def upgraded_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_PATH', str(tmp_path / 'upgrade.db'))
    database.initialize_db()
    with closing(database.get_db_connection()) as conn:
        yield conn


def snapshot(conn):
    tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {name: [tuple(row) for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid')]
            for name in tables}


def test_demo_seed_exact_and_idempotent_with_high_ids(upgraded_db):
    conn = upgraded_db
    with conn:
        conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('products', 1000)")
    seed_demo.seed_demo_data()
    products = conn.execute('SELECT * FROM products ORDER BY id').fetchall()
    assert [row['id'] for row in products] == [1001, 1002, 1003, 1004]
    assert [row['stock_quantity'] for row in products] == list(map(Decimal, ['14', '19', '10', '25']))
    assert tuple(conn.execute('SELECT total_amount, amount_received, change_amount FROM sales').fetchone()) == (5300, 6000, 700)
    assert conn.execute('SELECT SUM(cost_total) FROM sale_items').fetchone()[0] == 3700
    assert conn.execute('SELECT SUM(cost_total) FROM batch_allocations').fetchone()[0] == 3700
    for row in products:
        quantity = conn.execute('SELECT SUM(remaining_milli) FROM purchase_batches WHERE product_id=?', (row['id'],)).fetchone()[0]
        assert Decimal(quantity) / 1000 == row['stock_quantity']
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    before = snapshot(conn)
    seed_demo.seed_demo_data()
    assert snapshot(conn) == before


def test_demo_seed_failure_rolls_back_and_closes_connection(upgraded_db, monkeypatch):
    original = ledger.consume
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError('injected failure')
        return original(*args, **kwargs)

    monkeypatch.setattr(ledger, 'consume', fail_second)
    before = snapshot(upgraded_db)
    with pytest.raises(RuntimeError, match='injected failure'):
        seed_demo.seed_demo_data()
    assert snapshot(upgraded_db) == before
    with upgraded_db:
        upgraded_db.execute('BEGIN IMMEDIATE')


@pytest.mark.parametrize('cost,milli,expected', [(260000, 25000, 10400), (260000, 50000, 5200),
                                               (100, 3000, 33), (101, 2000, 51), (100, 0, None)])
def test_display_unit_cost_uses_decimal_rounding(cost, milli, expected):
    assert unit_cost_from_milli(cost, milli) == expected


def test_legacy_movement_is_reconciled_once_and_unexplained_mismatch_rejected(upgraded_db):
    conn = upgraded_db
    store.save_product(conn, dict(action='add_product', name='Rice', unit='kg', cost_price='10',
                                  selling_price='20', stock_quantity='2', minimum_stock='0'))
    product = conn.execute('SELECT * FROM products').fetchone()

    def sale():
        row = store.product_by_id(conn, product['id'])
        cart = {str(row['id']): store.cart_entry(row, Decimal('.5'))}
        store.checkout(conn, cart, '100')
        return conn.execute('SELECT * FROM sale_items ORDER BY id DESC LIMIT 1').fetchone()

    def remove(item):
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            ledger.restore_item(conn, item, database.current_time_string())
            conn.execute("DELETE FROM stock_movements WHERE reference_sale_id=? AND reason='sale'", (item['sale_id'],))
            conn.execute('UPDATE stock_movements SET reference_sale_id=NULL WHERE reference_sale_id=?', (item['sale_id'],))
            conn.execute('DELETE FROM sales WHERE id=?', (item['sale_id'],))

    item = sale()
    with conn:
        conn.execute('UPDATE products SET stock_quantity=? WHERE id=?', (Decimal('2.5'), product['id']))
        movement = conn.execute("INSERT INTO stock_movements(product_id,change_quantity,reason,created_at) VALUES (?,?,'restock',?)",
                                (product['id'], Decimal(1), database.current_time_string())).lastrowid
    remove(item)
    linked = conn.execute('SELECT * FROM purchase_batches WHERE source_movement_id=?', (movement,)).fetchone()
    assert linked['note'] == 'legacy_stock_movement'
    assert linked['remaining_milli'] == 1000
    assert linked['remaining_cost'] == 1000
    remove(sale())
    assert conn.execute('SELECT COUNT(*) FROM purchase_batches WHERE source_movement_id=?', (movement,)).fetchone()[0] == 1
    assert store.product_by_id(conn, product['id'])['stock_quantity'] == Decimal(3)
    item = sale()
    with conn:
        conn.execute('UPDATE products SET stock_quantity=? WHERE id=?', (Decimal('3.5'), product['id']))
    before = snapshot(conn)
    with pytest.raises(ValueError, match='batch_stock_mismatch'):
        remove(item)
    assert snapshot(conn) == before


class PostForms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.current = {} if attrs.get('method', '').lower() == 'post' else None
            if self.current is not None:
                self.forms.append(self.current)
        if tag == 'input' and self.current is not None:
            self.current[attrs.get('name')] = attrs.get('value')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.current = None


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_receipt_correction_and_fractional_sale_with_csrf(upgraded_db, monkeypatch, lang):
    from app import app
    monkeypatch.setitem(app.config, 'TESTING', True)
    monkeypatch.setitem(app.config, 'CSRF_ENABLED', True)
    client = app.test_client()
    client.get('/set_language/' + lang)
    client.get('/products')
    with client.session_transaction() as saved:
        token = saved['_csrf_token']

    def post(path, **data):
        response = client.post(path, data=dict(csrf_token=token, **data), follow_redirects=True)
        assert response.status_code == 200
        return response

    post('/products', action='add_product', name='Rice', unit='kg', cost_price='52',
         selling_price='60', stock_quantity='0', minimum_stock='1')
    pid = str(upgraded_db.execute('SELECT id FROM products').fetchone()[0])
    post('/inventory', action='restock', product_id=pid, quantity='50', purchase_cost='₱2,600',
         weight_mode='estimated', purchased_on=database.today_local_date_string())
    batch = upgraded_db.execute('SELECT * FROM purchase_batches').fetchone()
    assert batch['status'] == 'estimated'
    assert batch['remaining_milli'] == 0
    post('/inventory', action='correct_batch', product_id=pid, batch_id=str(batch['id']),
         actual_weight='50', loss_quantity='0', reason='Verified scale measurement')
    assert store.product_by_id(upgraded_db, pid)['stock_quantity'] == Decimal(50)
    for path in ('/', '/products', '/inventory', '/benta', '/pricing-simulator', '/analytics'):
        response = client.get(path, follow_redirects=True)
        assert response.status_code == 200
        parser = PostForms()
        parser.feed(response.get_data(as_text=True))
        assert all(form.get('csrf_token') == token for form in parser.forms)
    post('/benta', action='add_to_cart', product_id=pid, quantity='1.5')
    with client.session_transaction() as saved:
        form_token = saved['sale_form_token']
    before = snapshot(upgraded_db)
    assert client.post('/benta', data=dict(action='submit_sale', form_token=form_token,
                                         amount_received='₱1,200')).status_code == 400
    assert snapshot(upgraded_db) == before
    post('/benta', action='submit_sale', form_token=form_token, amount_received='₱1,200')
    assert store.product_by_id(upgraded_db, pid)['stock_quantity'] == Decimal('48.5')
    sale = upgraded_db.execute('SELECT * FROM sales').fetchone()
    assert sale['total_amount'] == 9000
    assert sale['change_amount'] == 111000
    assert upgraded_db.execute('SELECT cost_total FROM sale_items').fetchone()[0] == 7800
    assert upgraded_db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
