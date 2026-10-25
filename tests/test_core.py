import pytest

import app as app_module
import database


@pytest.fixture
def reset_db(tmp_path, monkeypatch):
    db_path = tmp_path / 'tindahanwise.db'
    monkeypatch.setattr(database, 'DB_PATH', str(db_path))
    monkeypatch.setattr(app_module, 'DB_PATH', str(db_path))
    database.initialize_db()
    yield


def test_money_and_stock_helpers(reset_db):
    assert database.parse_money_input('12.35') == 1235
    assert database.parse_money_input('-1') is None
    assert database.format_money(1235) == '₱ 12.35'
    assert database.get_stock_status(0, 3) == 'out_of_stock'
    assert database.get_stock_status(3, 3) == 'low_stock'
    assert database.get_stock_status(10, 3) == 'in_stock'


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_products_tutorial_is_translated_and_keeps_add_form(reset_db, lang):
    from translations import TRANSLATIONS

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['lang'] = lang
    response = client.get('/products')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '<details class="panel product-guide" id="product-guide" open>' not in html
    guide = html.split('<details class="panel product-guide" id="product-guide">', 1)[1].split('</details>', 1)[0]
    guide_keys = {key for key in TRANSLATIONS['en'] if key.startswith('product_guide_')}
    assert guide_keys == {key for key in TRANSLATIONS['tl'] if key.startswith('product_guide_')}
    for key in guide_keys:
        assert TRANSLATIONS[lang][key] in guide
    for key in ['product_name', 'category', 'unit', 'cost_price', 'selling_price', 'current_stock', 'minimum_stock']:
        assert f'<dt>{TRANSLATIONS[lang][key]}</dt>' in guide
    assert guide.count('<li>') == 3
    assert 'name="action" value="add_product"' in html
    for field in ['name', 'category', 'unit', 'cost_price', 'selling_price', 'stock_quantity', 'minimum_stock']:
        assert f'name="{field}"' in html


def test_add_product_persists(reset_db):
    client = app_module.app.test_client()
    response = client.post(
        '/products',
        data={
            'action': 'add_product',
            'name': 'Rice',
            'category': 'Groceries',
            'unit': 'kg',
            'cost_price': '25.00',
            'selling_price': '35.00',
            'stock_quantity': '20',
            'minimum_stock': '3',
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    rows = database.get_db_connection().execute('SELECT * FROM products WHERE name = ?', ('Rice',)).fetchall()
    assert len(rows) == 1
    assert rows[0]['stock_quantity'] == 20
    assert rows[0]['minimum_stock'] == 3


def test_valid_sale_reduces_stock_and_creates_transaction(reset_db):
    conn = database.get_db_connection()
    product_id = conn.execute(
        'INSERT INTO products (name, category, unit, cost_price, selling_price, stock_quantity, minimum_stock, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)',
        ('Rice', 'Groceries', 'kg', 2500, 3500, 10, 2, '2026-10-10 09:00:00', '2026-10-10 09:00:00'),
    ).lastrowid
    conn.commit()

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['cart'] = {
            str(product_id): {
                'quantity': 2,
                'product': {
                    'id': product_id,
                    'name': 'Rice',
                    'unit': 'kg',
                    'selling_price': 3500,
                    'cost_price': 2500,
                    'stock_quantity': 10,
                    'minimum_stock': 2,
                },
            }
        }
        session['sale_form_token'] = 'abc123'

    response = client.post(
        '/benta',
        data={'action': 'submit_sale', 'form_token': 'abc123', 'amount_received': '80.00'},
        follow_redirects=True,
    )

    assert response.status_code == 200
    sales = conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0]
    assert sales == 1
    assert conn.execute('SELECT stock_quantity FROM products WHERE id = ?', (product_id,)).fetchone()[0] == 8


def test_consecutive_sales_get_unique_transaction_numbers(reset_db):
    client = app_module.app.test_client()
    client.post('/products', data={
        'action': 'add_product', 'name': 'Coffee', 'unit': 'sachet',
        'cost_price': '5.00', 'selling_price': '10.00',
        'stock_quantity': '10', 'minimum_stock': '2',
    })
    conn = database.get_db_connection()
    try:
        product_id = conn.execute('SELECT id FROM products WHERE name = ?', ('Coffee',)).fetchone()['id']
        for _ in range(2):
            client.post('/benta', data={
                'action': 'add_to_cart', 'product_id': product_id, 'quantity': '1',
            })
            with client.session_transaction() as session:
                token = session['sale_form_token']
            response = client.post('/benta', data={
                'action': 'submit_sale', 'form_token': token, 'amount_received': '20.00',
            }, follow_redirects=True)
            assert response.status_code == 200
            with client.session_transaction() as session:
                assert session['cart'] == {}

        transactions = conn.execute('SELECT transaction_number FROM sales ORDER BY id').fetchall()
        assert len(transactions) == 2
        assert transactions[0]['transaction_number'] != transactions[1]['transaction_number']
        assert conn.execute('SELECT COUNT(*) FROM sale_items').fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM stock_movements WHERE reason = 'sale'").fetchone()[0] == 2
        assert conn.execute('SELECT stock_quantity FROM products WHERE id = ?', (product_id,)).fetchone()[0] == 8
    finally:
        conn.close()


def test_invalid_sale_rollback(reset_db):
    conn = database.get_db_connection()
    product_id = conn.execute(
        'INSERT INTO products (name, category, unit, cost_price, selling_price, stock_quantity, minimum_stock, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)',
        ('Soap', 'Household', 'bar', 800, 1300, 2, 1, '2026-10-10 09:00:00', '2026-10-10 09:00:00'),
    ).lastrowid
    conn.commit()

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['cart'] = {
            str(product_id): {'quantity': 3, 'product': {'id': product_id, 'name': 'Soap', 'unit': 'bar', 'selling_price': 1300, 'cost_price': 800, 'stock_quantity': 2, 'minimum_stock': 1}}
        }
        session['sale_form_token'] = 'bad-sale'

    response = client.post('/benta', data={'action': 'submit_sale', 'form_token': 'bad-sale', 'amount_received': '5000'}, follow_redirects=True)

    assert response.status_code == 200
    assert conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0] == 0
    assert conn.execute('SELECT stock_quantity FROM products WHERE id = ?', (product_id,)).fetchone()[0] == 2


def test_pricing_simulator_form(reset_db):
    client = app_module.app.test_client()
    response = client.post(
        '/pricing-simulator',
        data={
            'action': 'simulate',
            'total_purchase_cost': '1500',
            'sellable_units': '3',
            'selling_price': '800',
            'expected_quantity': '10',
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '₱ 8,000.00' in html
    assert '₱ 5,000.00' in html
    assert '₱ 3,000.00' in html


def test_snapshot_profit_uses_historical_values(reset_db):
    conn = database.get_db_connection()
    product_id = conn.execute(
        'INSERT INTO products (name, category, unit, cost_price, selling_price, stock_quantity, minimum_stock, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)',
        ('Pasta', 'Groceries', 'pack', 2000, 2800, 5, 1, '2026-10-10 09:00:00', '2026-10-10 09:00:00'),
    ).lastrowid
    conn.execute(
        'INSERT INTO sales (transaction_number, total_amount, amount_received, change_amount, created_at) VALUES (?, ?, ?, ?, ?)',
        ('SALE-20261010-0001', 5600, 5600, 0, '2026-10-10 09:00:00'),
    )
    sale_id = conn.execute('SELECT id FROM sales WHERE transaction_number = ?', ('SALE-20261010-0001',)).fetchone()['id']
    conn.execute(
        'INSERT INTO sale_items (sale_id, product_id, product_name_snapshot, quantity, unit_cost_snapshot, unit_price_snapshot, subtotal) VALUES (?, ?, ?, ?, ?, ?, ?)',
        (sale_id, product_id, 'Pasta', 2, 2000, 2800, 5600),
    )
    conn.execute('UPDATE products SET cost_price = 3000, selling_price = 4000, updated_at = ? WHERE id = ?', ('2026-10-10 10:00:00', product_id))
    conn.commit()

    profit = conn.execute(
        'SELECT COALESCE(SUM((unit_price_snapshot - unit_cost_snapshot) * quantity), 0) AS total FROM sale_items WHERE product_id = ?',
        (product_id,),
    ).fetchone()['total']
    assert profit == 1600


def test_low_stock_boundary(reset_db):
    assert database.get_stock_status(2, 2) == 'low_stock'
    assert database.get_stock_status(0, 2) == 'out_of_stock'
    assert database.get_stock_status(3, 2) == 'in_stock'


def test_product_archive_and_restore(reset_db):
    conn = database.get_db_connection()
    product_id = conn.execute(
        'INSERT INTO products (name, category, unit, cost_price, selling_price, stock_quantity, minimum_stock, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        ('Biscuits', 'Snacks', 'pack', 900, 1500, 5, 2, 1, '2026-10-10 09:00:00', '2026-10-10 09:00:00'),
    ).lastrowid
    conn.commit()

    client = app_module.app.test_client()
    response = client.post('/products', data={'action': 'archive_product', 'product_id': product_id}, follow_redirects=True)
    assert response.status_code == 200
    assert conn.execute('SELECT is_active FROM products WHERE id = ?', (product_id,)).fetchone()['is_active'] == 0

    restore = client.post('/products', data={'action': 'restore_product', 'product_id': product_id}, follow_redirects=True)
    assert restore.status_code == 200
    assert conn.execute('SELECT is_active FROM products WHERE id = ?', (product_id,)).fetchone()['is_active'] == 1
