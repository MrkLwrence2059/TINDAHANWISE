from contextlib import contextmanager
from datetime import timedelta
import xml.etree.ElementTree as ET

import pytest
from flask import template_rendered

import app as app_module
import database
from translations import TRANSLATIONS, t


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = str(tmp_path / 'updates.db')
    monkeypatch.setattr(database, 'DB_PATH', path)
    monkeypatch.setattr(app_module, 'DB_PATH', path)
    database.initialize_db()
    conn = database.get_db_connection()
    yield app_module.app.test_client(), conn
    conn.close()


@contextmanager
def rendered():
    contexts = []

    def capture(sender, template, context, **extra):
        contexts.append(context)

    template_rendered.connect(capture, app_module.app)
    try:
        yield contexts
    finally:
        template_rendered.disconnect(capture, app_module.app)


def add_product(client, conn, name='Rice', category='Groceries'):
    client.post('/products', data={
        'action': 'add_product', 'name': name, 'category': category, 'unit': 'piece',
        'cost_price': '25', 'selling_price': '35', 'stock_quantity': '20', 'minimum_stock': '3',
    })
    return conn.execute('SELECT id FROM products WHERE name = ?', (name,)).fetchone()[0]


def record_sale(client, conn, items):
    for product_id, quantity in items:
        client.post('/benta', data={'action': 'add_to_cart', 'product_id': product_id, 'quantity': quantity})
    with client.session_transaction() as session:
        token = session['sale_form_token']
    response = client.post('/benta', data={'action': 'submit_sale', 'form_token': token, 'amount_received': '1000'})
    assert response.status_code == 302
    with client.session_transaction() as session:
        assert session['cart'] == {}
    return conn.execute('SELECT * FROM sales ORDER BY id DESC LIMIT 1').fetchone()


def snapshot(conn):
    return {table: [tuple(row) for row in conn.execute(f'SELECT * FROM {table} ORDER BY id')]
            for table in ('products', 'sales', 'sale_items', 'stock_movements')}


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_category_plain_text_custom_and_optional(store, lang):
    client, conn = store
    with client.session_transaction() as session:
        session['lang'] = lang
    add_product(client, conn, category='Local Treats')
    html = client.get('/products').get_data(as_text=True)
    assert '<input type="text" name="category">' in html
    assert '<input type="text" name="category" value="Local Treats">' in html
    assert 'data-category-select' not in html
    assert 'data-custom-category' not in html
    assert 'category-help' not in html
    assert '<datalist' not in html
    for name, category in [('Coffee', 'Beverages'), ('Uncategorized', '')]:
        product_id = add_product(client, conn, name, category)
        assert conn.execute('SELECT category FROM products WHERE id = ?', (product_id,)).fetchone()[0] == (category or None)


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_pricing_labels_and_calculation(store, lang):
    client, conn = store
    with client.session_transaction() as session:
        session['lang'] = lang
    html = client.get('/pricing-simulator').get_data(as_text=True)
    assert f'<html lang="{lang}">' in html
    for name in ('total_purchase_cost', 'sellable_units', 'selling_price', 'expected_quantity'):
        assert f'name="{name}"' in html
    assert 'id="pricing-guide"' not in html
    add_product(client, conn)
    before = snapshot(conn)
    with rendered() as contexts:
        client.post('/pricing-simulator', data={
            'action': 'simulate', 'total_purchase_cost': '80', 'sellable_units': '10',
            'selling_price': '12', 'expected_quantity': '10',
        })
    result = contexts[-1]['result']
    assert result['cost_per_unit'] == '₱ 8.00'
    assert result['manual']['profit_per_unit'] == '₱ 4.00'
    assert result['manual']['revenue'] == '₱ 120.00'
    assert result['manual']['cogs'] == '₱ 80.00'
    assert result['manual']['profit'] == '₱ 40.00'
    assert result['manual']['margin'] == '33.3%'
    assert snapshot(conn) == before


@pytest.mark.parametrize('lang', ['en', 'tl'])
@pytest.mark.parametrize('mode', [None, 'markup', 'fixed'])
def test_pricing_three_steps_without_tutorial_or_shortcuts(store, lang, mode):
    client, conn = store
    with client.session_transaction() as session:
        session['lang'] = lang
    add_product(client, conn)
    if mode is None:
        response = client.get('/pricing-simulator')
    else:
        response = client.post('/pricing-simulator', data={
            'action': 'simulate', 'profit_mode': mode, 'sale_unit': 'bottle',
            'total_purchase_cost': '170', 'sellable_units': '12',
            'fixed_profit': '5', 'selling_price': '20',
        })
    assert response.status_code == 200
    main = response.get_data(as_text=True).split('<main', 1)[1].split('</main>', 1)[0]
    assert 'id="pricing-guide"' not in main
    assert 'class="pricing-examples"' not in main
    assert 'name="action" value="preview_price"' in main
    assert 'name="action" value="apply_price"' not in main
    for name in ('product_name', 'existing_product_id', 'purchase_type', 'profit_mode',
                 'markup_percent', 'fixed_profit', 'rounding_step', 'selling_price', 'expected_quantity'):
        assert f'name="{name}"' in main
    for unit in ('kg', 'bottle', 'piece', 'pack', 'liter', 'sachet', 'other'):
        assert f'value="{unit}"' in main
    if mode:
        assert '₱ 20.00' in main


@pytest.mark.parametrize('lang', ['en', 'tl'])
@pytest.mark.parametrize('unit,cost,units,profit,price,total_profit', [
    ('kg', '3000', '75', '10', '₱ 50.00', '₱ 750.00'),
    ('bottle', '170', '12', '5', '₱ 20.00', '₱ 70.00'),
    ('liter', '100', '2.5', '10', '₱ 50.00', '₱ 25.00'),
    ('piece', '80', '10', '0', '₱ 8.00', '₱ 0.00'),
])
def test_pricing_suggest_and_adjust(store, lang, unit, cost, units, profit, price, total_profit):
    client, conn = store
    with client.session_transaction() as session:
        session['lang'] = lang
    add_product(client, conn)
    before = snapshot(conn)
    data = {'action': 'simulate', 'profit_mode': 'fixed', 'sale_unit': unit,
            'total_purchase_cost': cost, 'sellable_units': units, 'fixed_profit': profit}
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data=data)
    result = contexts[-1]['result']
    assert result['suggested_price'] == price
    assert result['manual']['price'] == price
    assert result['manual']['profit'] == total_profit
    assert price in response.get_data(as_text=True).split('<main', 1)[1]
    data.update(selling_price='20', expected_quantity='1')
    with rendered() as contexts:
        client.post('/pricing-simulator', data=data)
    assert contexts[-1]['result']['manual']['price'] == '₱ 20.00'
    assert contexts[-1]['result']['suggested_price'] == price
    assert snapshot(conn) == before


@pytest.mark.parametrize('changes', [
    {'total_purchase_cost': 'NaN'}, {'total_purchase_cost': 'Infinity'},
    {'sellable_units': '0'}, {'sellable_units': 'no'}, {'sellable_units': '-1'},
    {'sellable_units': 'Infinity'}, {'sellable_units': '1e99999'},
    {'fixed_profit': ''}, {'fixed_profit': '-5'}, {'fixed_profit': 'NaN'},
    {'expected_quantity': '-1'}, {'expected_quantity': 'NaN'},
    {'sale_unit': 'sack'}, {'sale_unit': 'bottle', 'sellable_units': '2.5'},
    {'sale_unit': 'piece', 'expected_quantity': '0.5'},
    {'selling_price': 'nonsense'}, {'selling_price': 'Infinity'},
    {'total_purchase_cost': ''}, {'total_purchase_cost': '-1'}, {'total_purchase_cost': '1,2'},
    {'sellable_units': ''}, {'sellable_units': '1.0001'}, {'expected_quantity': '0.0001'},
    {'profit_mode': 'markup', 'markup_percent': ''}, {'profit_mode': 'markup', 'markup_percent': '-1'},
    {'rounding_step': '0'}, {'rounding_step': '.01'}, {'rounding_step': 'NaN'},
    {'selling_price': '-1'}, {'total_purchase_cost': '1000000001'}, {'profit_mode': 'invalid'},
    {'sale_unit': 'sachet', 'sellable_units': '2.5'}, {'sale_unit': 'pack', 'sellable_units': '2.5'},
    {'sale_unit': 'other', 'sellable_units': '2.5'}, {'total_purchase_cost': '9' * 100},
    {'sale_unit': 'liter', 'expected_quantity': '1.0001'}, {'sale_unit': 'liter', 'sellable_units': '1.0001'},
    {'sale_unit': 'bottle', 'expected_quantity': '0.5'}, {'sale_unit': 'pack', 'expected_quantity': '0.5'},
    {'sale_unit': 'sachet', 'expected_quantity': '0.5'},
])
def test_pricing_invalid_inputs_do_not_change_records(store, changes):
    client, conn = store
    add_product(client, conn)
    before = snapshot(conn)
    data = {'action': 'simulate', 'profit_mode': 'fixed', 'sale_unit': 'kg',
            'total_purchase_cost': '3000', 'sellable_units': '75', 'fixed_profit': '10'}
    data.update(changes)
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data=data)
    assert response.status_code == 200
    assert contexts[-1]['result'] is None
    assert contexts[-1]['pricing_error']
    assert contexts[-1]['pricing_error'] in response.get_data(as_text=True).split('<main')[1].split('</main>')[0]
    preview = client.post('/pricing-simulator/estimate', data=data)
    assert preview.status_code == 422
    assert preview.json['error'] == contexts[-1]['pricing_error']
    assert preview.json['result'] is None
    assert snapshot(conn) == before


@pytest.mark.parametrize('selling,quantity,profit', [('20', '12', '₱ 70.00'), ('0', '12', '₱ -170.00'), ('10', '0', '₱ 0.00')])
def test_pricing_custom_profit_and_loss(store, selling, quantity, profit):
    client, _ = store
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data={
            'action': 'simulate', 'price_mode': 'custom', 'sale_unit': 'bottle',
            'total_purchase_cost': '170', 'sellable_units': '12',
            'selling_price': selling, 'expected_quantity': quantity,
        })
    result = contexts[-1]['result']
    assert result['cost_per_unit'] == '₱ 14.17'
    assert result['manual']['profit'] == profit
    assert (result['manual']['status'] == 'loss') == (selling != '20')
    if result['manual']['status'] == 'loss':
        assert 'role="alert"' in response.get_data(as_text=True).split('<main')[1]
        assert result['manual']['warning'] in response.get_data(as_text=True)
    if selling == '0':
        assert result['manual']['margin'] == '—'


@pytest.mark.parametrize('example', ['rice', 'coke'])
def test_pricing_old_example_links_start_blank_without_saving(store, example):
    client, conn = store
    before = snapshot(conn)
    with rendered() as contexts:
        html = client.get('/pricing-simulator?example=' + example).get_data(as_text=True)
    assert contexts[-1]['result'] is None
    assert contexts[-1]['live_cost'] is None
    assert 'class="pricing-examples"' not in html
    assert snapshot(conn) == before


def test_pricing_fractional_kg_and_empty_catalog(store):
    client, conn = store
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data={
            'action': 'simulate', 'price_mode': 'custom', 'sale_unit': 'kg',
            'total_purchase_cost': '3000', 'sellable_units': '75',
            'selling_price': '50', 'expected_quantity': '0.5',
        })
    result = contexts[-1]['result']
    assert result['manual']['revenue'] == '₱ 25.00'
    assert result['manual']['cogs'] == '₱ 20.00'
    assert result['manual']['profit'] == '₱ 5.00'
    assert 'name="action" value="apply_price"' not in response.get_data(as_text=True)
    assert conn.execute('SELECT COUNT(*) FROM products').fetchone()[0] == 0


def test_language_flag_links_and_assets(store):
    client, _ = store
    for lang in ('en', 'tl'):
        client.get(f'/set_language/{lang}')
        html = client.get('/products').get_data(as_text=True)
        assert f'<html lang="{lang}">' in html
        for filename, label in [('us.svg', 'English (United States)'), ('ph.svg', 'Filipino (Pilipinas)')]:
            assert html.count(f'/static/images/{filename}') == 2
            assert html.count(f'aria-label="{label}"') == 2
            response = client.get(f'/static/images/{filename}')
            assert response.status_code == 200
            assert response.mimetype == 'image/svg+xml'
            assert ET.fromstring(response.data).tag == '{http://www.w3.org/2000/svg}svg'
        assert html.count('aria-current="true"') == 2
        assert '>EN</a>' not in html
        assert '>TL</a>' not in html


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_sale_delete_confirmation_and_cancel(store, lang):
    client, conn = store
    product = add_product(client, conn)
    sale = record_sale(client, conn, [(product, 2)])
    with client.session_transaction() as session:
        session['lang'] = lang
    before = snapshot(conn)
    url = f'/sales/{sale["id"]}/delete'
    assert f'href="{url}"' in client.get('/dashboard').get_data(as_text=True)
    html = client.get(url).get_data(as_text=True)
    assert sale['transaction_number'] in html
    assert f'<p>{t("delete_sale_warning", lang)}</p>' in html
    assert f'>{t("cancel", lang)}</a>' in html
    client.get('/dashboard')
    assert snapshot(conn) == before
    client.post(url)
    assert snapshot(conn) == before


def test_delete_sale_restores_all_stock_preserves_other_sales_and_reports(store):
    client, conn = store
    rice = add_product(client, conn)
    coffee = add_product(client, conn, 'Coffee')
    sale = record_sale(client, conn, [(rice, 2), (coffee, 3)])
    kept_sale = record_sale(client, conn, [(rice, 1)])
    kept_items = [tuple(row) for row in conn.execute('SELECT * FROM sale_items WHERE sale_id = ?', (kept_sale['id'],))]
    client.post('/products', data={'action': 'archive_product', 'product_id': coffee})
    conn.execute('UPDATE products SET stock_quantity = stock_quantity + 4 WHERE id = ?', (rice,))
    conn.execute("INSERT INTO stock_movements (product_id, change_quantity, reason, created_at) VALUES (?, 4, 'restock', ?)", (rice, database.current_time_string()))
    conn.commit()
    url = f'/sales/{sale["id"]}/delete'
    response = client.post(url, data={'confirm_delete': 'yes'})
    assert response.status_code == 302
    assert conn.execute('SELECT stock_quantity FROM products WHERE id = ?', (rice,)).fetchone()[0] == 23
    assert tuple(conn.execute('SELECT stock_quantity, is_active FROM products WHERE id = ?', (coffee,)).fetchone()) == (20, 0)
    assert conn.execute('SELECT * FROM sales WHERE id = ?', (sale['id'],)).fetchone() is None
    assert conn.execute('SELECT * FROM sale_items WHERE sale_id = ?', (sale['id'],)).fetchall() == []
    assert conn.execute('SELECT * FROM stock_movements WHERE reference_sale_id = ?', (sale['id'],)).fetchall() == []
    assert [tuple(row) for row in conn.execute('SELECT * FROM sale_items WHERE sale_id = ?', (kept_sale['id'],))] == kept_items
    assert conn.execute("SELECT COUNT(*) FROM stock_movements WHERE reason = 'restock'").fetchone()[0] == 1
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    after = snapshot(conn)
    client.post(url, data={'confirm_delete': 'yes'})
    assert snapshot(conn) == after
    with rendered() as contexts:
        client.get('/analytics?range=today')
    assert contexts[-1]['total_sales'] == 3500
    assert contexts[-1]['estimated_profit'] == 1000
    assert contexts[-1]['transaction_count'] == 1
    with rendered() as contexts:
        client.get('/dashboard')
    assert contexts[-1]['today_sales'] == 3500
    assert contexts[-1]['today_profit'] == 1000
    assert [row['id'] for row in contexts[-1]['recent_sales']] == [kept_sale['id']]


def test_sale_delete_rolls_back_on_failure(store):
    client, conn = store
    product = add_product(client, conn)
    sale = record_sale(client, conn, [(product, 2)])
    conn.execute("CREATE TRIGGER prevent_sale_delete BEFORE DELETE ON sales BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    conn.commit()
    before = snapshot(conn)
    client.post(f'/sales/{sale["id"]}/delete', data={'confirm_delete': 'yes'})
    assert snapshot(conn) == before
    with client.session_transaction() as session:
        assert ('error', t('sale_delete_failed', 'en')) in session['_flashes']


def test_transaction_numbers_survive_deleting_middle_latest_and_all_sales(store):
    client, conn = store
    product = add_product(client, conn)
    sales = [record_sale(client, conn, [(product, 1)]) for _ in range(3)]
    numbers = {sale['transaction_number'] for sale in sales}
    for sale in (sales[1], sales[2], sales[0]):
        client.post(f'/sales/{sale["id"]}/delete', data={'confirm_delete': 'yes'})
        new_sale = record_sale(client, conn, [(product, 1)])
        assert new_sale['transaction_number'] not in numbers
        numbers.add(new_sale['transaction_number'])
    for row in conn.execute('SELECT id FROM sales').fetchall():
        client.post(f'/sales/{row["id"]}/delete', data={'confirm_delete': 'yes'})
    assert conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0] == 0
    new_sale = record_sale(client, conn, [(product, 1)])
    assert new_sale['transaction_number'] not in numbers


def test_legacy_sale_number_is_reserved_before_deletion(store):
    client, conn = store
    today = database.now_manila().strftime('%Y%m%d')
    number = f'SALE-{today}-0042'
    sale_id = conn.execute('INSERT INTO sales (transaction_number, total_amount, amount_received, change_amount, created_at) VALUES (?, 0, 0, 0, ?)', (number, database.current_time_string())).lastrowid
    conn.commit()
    client.post(f'/sales/{sale_id}/delete', data={'confirm_delete': 'yes'})
    product = add_product(client, conn)
    sale = record_sale(client, conn, [(product, 1)])
    assert sale['transaction_number'] == f'SALE-{today}-0043'


def test_category_plain_text_preserves_and_edits_custom_name(store):
    client, conn = store
    product = add_product(client, conn, category='beverages')
    html = client.get('/products').get_data(as_text=True)
    assert html.count('<input type="text" name="category"') == 2
    assert '<input type="text" name="category" value="beverages">' in html
    client.post('/products', data={
        'action': 'edit_product', 'product_id': product, 'name': 'Rice',
        'category': 'Rice & Grains', 'unit': 'piece', 'cost_price': '25',
        'selling_price': '35', 'minimum_stock': '3',
    })
    assert conn.execute('SELECT category FROM products WHERE id = ?', (product,)).fetchone()[0] == 'Rice & Grains'
    assert 'value="Rice &amp; Grains"' in client.get('/products').get_data(as_text=True)


def test_apply_price_requires_confirmation_and_keeps_optional_cost(store):
    client, conn = store
    product = add_product(client, conn)
    data = {'action': 'apply_price', 'product_id': product, 'new_price': '40', 'new_cost_price': ''}
    before = snapshot(conn)
    client.post('/pricing-simulator', data=data)
    assert snapshot(conn) == before
    client.post('/pricing-simulator', data={**data, 'confirm_apply': 'on'})
    assert snapshot(conn) == before
    with rendered() as contexts:
        client.post('/pricing-simulator', data={**data, 'action': 'preview_price'})
    assert snapshot(conn) == before
    token = contexts[-1]['confirmation']['token']
    client.post('/pricing-simulator', data={'action': 'apply_price', 'confirmation_token': token, 'confirm_apply': 'on'})
    assert tuple(conn.execute('SELECT selling_price, cost_price, stock_quantity FROM products WHERE id = ?', (product,)).fetchone()) == (4000, 2500, 20)


@pytest.mark.parametrize('method', ['get', 'post'])
def test_missing_sale_does_not_change_data(store, method):
    client, conn = store
    add_product(client, conn)
    before = snapshot(conn)
    response = getattr(client, method)('/sales/9999/delete', data={'confirm_delete': 'yes'})
    assert response.status_code == 302
    assert snapshot(conn) == before
    with client.session_transaction() as session:
        assert ('error', t('sale_not_found', 'en')) in session['_flashes']


def test_delete_legacy_sale_without_sale_movements_keeps_adjustments(store):
    client, conn = store
    product = add_product(client, conn)
    sale = record_sale(client, conn, [(product, 2)])
    conn.execute("DELETE FROM stock_movements WHERE reason = 'sale'")
    conn.execute('UPDATE products SET stock_quantity = stock_quantity + 1 WHERE id = ?', (product,))
    movement_id = conn.execute("INSERT INTO stock_movements (product_id, change_quantity, reason, reference_sale_id, created_at) VALUES (?, 1, 'adjustment', ?, ?)", (product, sale['id'], database.current_time_string())).lastrowid
    conn.commit()
    client.post(f'/sales/{sale["id"]}/delete', data={'confirm_delete': 'yes'})
    assert conn.execute('SELECT stock_quantity FROM products WHERE id = ?', (product,)).fetchone()[0] == 21
    movement = conn.execute('SELECT * FROM stock_movements WHERE id = ?', (movement_id,)).fetchone()
    assert movement['change_quantity'] == 1
    assert movement['reference_sale_id'] is None


def test_daily_number_reservation_rolls_back_and_restarts_next_day(store, monkeypatch):
    _, conn = store
    now = database.now_manila()
    monkeypatch.setattr(database, 'now_manila', lambda: now)
    conn.execute('BEGIN IMMEDIATE')
    first = database.generate_transaction_number(conn)
    conn.rollback()
    conn.execute('BEGIN IMMEDIATE')
    assert database.generate_transaction_number(conn) == first
    conn.commit()
    assert first.endswith('-0001')
    conn.execute('BEGIN IMMEDIATE')
    assert database.generate_transaction_number(conn).endswith('-0002')
    conn.commit()
    monkeypatch.setattr(database, 'now_manila', lambda: now + timedelta(days=1))
    conn.execute('BEGIN IMMEDIATE')
    next_day = database.generate_transaction_number(conn)
    conn.commit()
    assert next_day.endswith('-0001')
    assert next_day != first

