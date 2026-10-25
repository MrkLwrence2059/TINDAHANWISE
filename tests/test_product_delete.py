import pytest

import app as app_module
import database
from translations import t


@pytest.fixture
def product_setup(tmp_path, monkeypatch):
    db_path = str(tmp_path / 'delete-tests.db')
    monkeypatch.setattr(database, 'DB_PATH', db_path)
    monkeypatch.setattr(app_module, 'DB_PATH', db_path)
    client = app_module.app.test_client()
    client.post('/products', data={
        'action': 'add_product', 'name': 'Accidental Rice', 'unit': 'kg',
        'cost_price': '25', 'selling_price': '35',
        'stock_quantity': '20', 'minimum_stock': '3',
    })
    conn = database.get_db_connection()
    product_id = conn.execute('SELECT id FROM products').fetchone()['id']
    yield client, conn, product_id
    conn.close()


def snapshot(conn):
    return {
        table: [tuple(row) for row in conn.execute(f'SELECT * FROM {table} ORDER BY id')]
        for table in ('products', 'stock_movements', 'sales', 'sale_items')
    }


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_delete_confirmation_is_translated_and_cancel_keeps_product(product_setup, lang):
    client, conn, product_id = product_setup
    with client.session_transaction() as session:
        session['lang'] = lang
    before = snapshot(conn)
    url = f'/products/{product_id}/delete'
    listing = client.get('/products').get_data(as_text=True)
    assert f'href="{url}"' in listing
    response = client.get(url)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f'<h1>{t("delete_product", lang)}</h1>' in html
    assert f'<p>{t("delete_product_warning", lang)}</p>' in html
    assert 'Accidental Rice' in html
    assert f'>{t("cancel", lang)}</a>' in html
    assert 'name="confirm_delete" value="yes"' in html
    client.get('/products')
    assert snapshot(conn) == before


@pytest.mark.parametrize('archived', [False, True])
def test_delete_removes_unsold_product_movements_and_cart(product_setup, archived):
    client, conn, product_id = product_setup
    if archived:
        client.post('/products', data={'action': 'archive_product', 'product_id': product_id})
    conn.execute(
        "INSERT INTO stock_movements (product_id, change_quantity, reason, created_at) VALUES (?, 2, 'restock', ?)",
        (product_id, '2026-10-11 09:00:00'),
    )
    conn.commit()
    with client.session_transaction() as session:
        session['cart'] = {str(product_id): {'quantity': 1}, '999': {'quantity': 2}}
    response = client.post(f'/products/{product_id}/delete', data={'confirm_delete': 'yes'})
    assert response.status_code == 302
    assert conn.execute('SELECT COUNT(*) FROM products').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM stock_movements').fetchone()[0] == 0
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    with client.session_transaction() as session:
        assert session['cart'] == {'999': {'quantity': 2}}
        assert ('success', t('product_deleted', 'en')) in session['_flashes']
    client.post('/products', data={
        'action': 'add_product', 'name': 'Accidental Rice', 'unit': 'kg',
        'cost_price': '25', 'selling_price': '35',
        'stock_quantity': '0', 'minimum_stock': '3',
    })
    assert conn.execute('SELECT COUNT(*) FROM products').fetchone()[0] == 1


def test_delete_requires_confirmation(product_setup):
    client, conn, product_id = product_setup
    before = snapshot(conn)
    response = client.post(f'/products/{product_id}/delete')
    assert response.status_code == 302
    assert snapshot(conn) == before
    with client.session_transaction() as session:
        assert ('error', t('please_confirm', 'en')) in session['_flashes']


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_delete_blocks_sold_products_and_preserves_history(product_setup, lang):
    client, conn, product_id = product_setup
    client.post('/benta', data={'action': 'add_to_cart', 'product_id': product_id, 'quantity': '1'})
    with client.session_transaction() as session:
        token = session['sale_form_token']
        session['lang'] = lang
    client.post('/benta', data={'action': 'submit_sale', 'form_token': token, 'amount_received': '35'})
    assert conn.execute('SELECT COUNT(*) FROM sales').fetchone()[0] == 1
    before = snapshot(conn)
    url = f'/products/{product_id}/delete'
    html = client.get(url).get_data(as_text=True)
    assert f'<p>{t("product_delete_has_sales", lang)}</p>' in html
    assert 'name="confirm_delete"' not in html
    response = client.post(url, data={'confirm_delete': 'yes'})
    assert response.status_code == 302
    assert snapshot(conn) == before
    with client.session_transaction() as session:
        assert ('error', t('product_delete_has_sales', lang)) in session['_flashes']


def test_delete_failure_rolls_back_stock_history(product_setup):
    client, conn, product_id = product_setup
    conn.execute("CREATE TRIGGER prevent_delete BEFORE DELETE ON products BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    conn.commit()
    before = snapshot(conn)
    response = client.post(f'/products/{product_id}/delete', data={'confirm_delete': 'yes'})
    assert response.status_code == 302
    assert snapshot(conn) == before
    with client.session_transaction() as session:
        assert ('error', t('product_delete_failed', 'en')) in session['_flashes']


@pytest.mark.parametrize('method', ['get', 'post'])
def test_delete_missing_product_is_handled(product_setup, method):
    client, conn, product_id = product_setup
    before = snapshot(conn)
    response = client.open(f'/products/{product_id + 1}/delete', method=method.upper(), data={'confirm_delete': 'yes'})
    assert response.status_code == 302
    assert snapshot(conn) == before
    with client.session_transaction() as session:
        assert ('error', t('product_not_found', 'en')) in session['_flashes']
