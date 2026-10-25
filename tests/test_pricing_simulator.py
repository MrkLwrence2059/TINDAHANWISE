from decimal import Decimal
import re

import pytest

import app as app_module
from translations import TRANSLATIONS, t
from test_requested_updates import store, add_product, snapshot, rendered


COKE = {
    'action': 'simulate', 'workflow': 'bulk', 'product_name': 'Coke', 'purchase_type': 'case',
    'total_purchase_cost': '800', 'sellable_units': '12', 'sale_unit': 'piece',
    'profit_mode': 'markup', 'markup_percent': '15', 'rounding_step': '1',
}


@pytest.mark.parametrize('lang', ['en', 'tl'])
@pytest.mark.parametrize('cost', ['800', '800.00', '₱800', '₱ 800.00'])
def test_pricing_coke_exact_decimal_estimate(store, lang, cost):
    client, conn = store
    add_product(client, conn)
    before = snapshot(conn)
    with client.session_transaction() as session:
        session['lang'] = lang
    response = client.post('/pricing-simulator/estimate', data={**COKE, 'total_purchase_cost': cost})
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    result = response.json['result']
    assert response.json['error'] is None
    assert result['cost_per_unit'] == '₱ 66.67'
    assert Decimal(result['cost_value']) != Decimal('66.67')
    assert result['exact_price'] == '₱ 76.67'
    assert result['suggested_price'] == '₱ 77.00'
    assert result['suggested_value'] == '77.00'
    assert result['my_price_value'] == '77'
    assert result['break_even_price'] == '₱ 66.67'
    assert result['expected_quantity'] == '12'
    assert result['suggested'] == result['manual']
    assert result['manual'] == {
        'price': '₱ 77.00', 'profit_per_unit': '₱ 10.33', 'margin': '13.4%',
        'revenue': '₱ 924.00', 'cogs': '₱ 800.00', 'profit': '₱ 124.00',
        'loss_per_unit': '₱ 0.00', 'total_loss': '₱ 0.00', 'status': 'profit', 'warning': '',
    }
    assert snapshot(conn) == before


@pytest.mark.parametrize('lang', ['en', 'tl'])
@pytest.mark.parametrize('total,expected', [('800', '66.67'), ('16000', '1333.33')])
def test_pricing_apply_cost_prefill_is_display_rounded(store, lang, total, expected):
    client, conn = store
    add_product(client, conn)
    with client.session_transaction() as session:
        session['lang'] = lang
    response = client.post('/pricing-simulator', data={**COKE, 'total_purchase_cost': total})
    field = re.search(r'<input\b[^>]*\bid="bulk-new-cost"[^>]*>', response.get_data(as_text=True))
    assert field is not None
    assert f'value="{expected}"' in field.group()


@pytest.mark.parametrize('lang', ['en', 'tl'])
@pytest.mark.parametrize('price,status,loss,total,margin', [
    ('60', 'loss', '₱ 6.67', '₱ 80.00', '-11.1%'),
    ('0', 'loss', '₱ 66.67', '₱ 800.00', '—'),
])
def test_pricing_visible_loss_and_zero_price(store, lang, price, status, loss, total, margin):
    client, _ = store
    with client.session_transaction() as session:
        session['lang'] = lang
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data={**COKE, 'selling_price': price})
    result = contexts[-1]['result']
    column = result['manual']
    assert column['status'] == status
    assert column['loss_per_unit'] == loss
    assert column['total_loss'] == total
    assert column['margin'] == margin
    assert result['suggested']['profit'] == '₱ 124.00'
    assert column['warning'] == t('bulk_loss_message', lang).format(unit=t('pricing_unit_piece', lang), loss=loss, total=total)
    main = response.get_data(as_text=True).split('<main', 1)[1].split('</main>', 1)[0]
    assert column['warning'] in main
    assert 'role="alert"' in main
    assert '⚠' in main


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_pricing_break_even(store, lang):
    client, _ = store
    with client.session_transaction() as session:
        session['lang'] = lang
    data = {**COKE, 'total_purchase_cost': '120', 'selling_price': '10'}
    result = client.post('/pricing-simulator/estimate', data=data).json['result']
    assert result['manual']['status'] == 'break_even'
    assert result['manual']['profit'] == '₱ 0.00'
    assert result['manual']['margin'] == '0.0%'
    assert result['manual']['warning'] == t('bulk_break_even_message', lang)


@pytest.mark.parametrize('step,expected', [('.25', '₱ 76.75'), ('.50', '₱ 77.00'), ('1', '₱ 77.00')])
def test_pricing_round_up_steps(store, step, expected):
    client, _ = store
    result = client.post('/pricing-simulator/estimate', data={**COKE, 'rounding_step': step}).json['result']
    assert result['exact_price'] == '₱ 76.67'
    assert result['suggested_price'] == expected


@pytest.mark.parametrize('markup,expected', [('10', '₱ 74.00'), ('15', '₱ 77.00'), ('20', '₱ 80.00'), ('25', '₱ 84.00'), ('12.5', '₱ 75.00')])
def test_pricing_markup_buttons_and_custom(store, markup, expected):
    client, _ = store
    result = client.post('/pricing-simulator/estimate', data={**COKE, 'markup_percent': markup}).json['result']
    assert result['suggested_price'] == expected


@pytest.mark.parametrize('unit,quantity', [('kg', '0.125'), ('liter', '0.125')])
def test_pricing_25kg_sack_and_decimal_units(store, unit, quantity):
    client, _ = store
    data = {**COKE, 'total_purchase_cost': '1,200', 'sellable_units': '25', 'sale_unit': unit,
            'purchase_type': 'sack', 'expected_quantity': quantity, 'profit_mode': 'fixed', 'fixed_profit': '₱5.10', 'rounding_step': '.25'}
    result = client.post('/pricing-simulator/estimate', data=data).json['result']
    assert result['cost_per_unit'] == '₱ 48.00'
    assert result['exact_price'] == '₱ 53.10'
    assert result['suggested_price'] == '₱ 53.25'
    assert result['manual']['cogs'] == '₱ 6.00'
    assert result['manual']['revenue'] == '₱ 6.66'
    assert result['manual']['profit'] == '₱ 0.66'
    assert result['expected_quantity'] == quantity


def test_pricing_zero_cost_zero_forecast_and_blank_defaults(store):
    client, _ = store
    data = {**COKE, 'total_purchase_cost': '0', 'selling_price': '', 'expected_quantity': ''}
    result = client.post('/pricing-simulator/estimate', data=data).json['result']
    assert result['manual']['status'] == 'break_even'
    assert result['manual']['margin'] == '—'
    assert result['suggested_price'] == '₱ 0.00'
    assert result['expected_quantity'] == '12'
    result = client.post('/pricing-simulator/estimate', data={**COKE, 'expected_quantity': '0'}).json['result']
    assert result['manual']['cogs'] == result['manual']['revenue'] == result['manual']['profit'] == '₱ 0.00'


def test_pricing_live_cost_survives_invalid_later_step(store):
    client, _ = store
    response = client.post('/pricing-simulator/estimate', data={**COKE, 'markup_percent': ''})
    assert response.status_code == 422
    assert response.json['cost_per_unit'] == '₱ 66.67'
    assert response.json['result'] is None
    assert response.json['error'] == t('bulk_invalid_profit', 'en')
    response = client.post('/pricing-simulator/estimate', data={})
    assert response.status_code == 422
    assert response.json['cost_per_unit'] is None


def test_pricing_estimate_arithmetic_has_no_float_values():
    from ast import parse, walk, Call, Name, Constant
    import inspect

    tree = parse(inspect.getsource(app_module.pricing_estimate))
    assert not any(isinstance(node, Constant) and isinstance(node.value, float) for node in walk(tree))
    assert not any(isinstance(node, Call) and isinstance(node.func, Name) and node.func.id == 'float' for node in walk(tree))


@pytest.mark.parametrize('offer_cost,confirm_cost,expected_cost', [(False, False, 2500), (False, True, 2500), (True, False, 2500), (True, True, 6667)])
def test_pricing_apply_review_isolated_and_optional_cost(store, offer_cost, confirm_cost, expected_cost):
    client, conn = store
    product = add_product(client, conn, 'Coke')
    other = add_product(client, conn, 'Rice')
    before = snapshot(conn)
    preview = {'action': 'preview_price', 'product_id': product, 'new_price': '₱77',
               'new_cost_price': '66.666666666666666666666666666666666666666666666667'}
    if offer_cost:
        preview['update_cost'] = 'on'
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data=preview)
    confirmation = contexts[-1]['confirmation']
    assert response.status_code == 200
    assert snapshot(conn) == before
    assert confirmation['name'] == 'Coke'
    assert confirmation['old_price'] == '₱ 35.00'
    assert confirmation['new_price'] == '₱ 77.00'
    assert confirmation['message'] in response.get_data(as_text=True)
    save = {'action': 'apply_price', 'confirmation_token': confirmation['token'], 'confirm_apply': 'on',
            'product_id': other, 'new_price': '1', 'new_cost_price': '0'}
    if confirm_cost:
        save['update_cost'] = 'on'
    assert client.post('/pricing-simulator', data=save).status_code == 302
    assert tuple(conn.execute('SELECT selling_price,cost_price,stock_quantity FROM products WHERE id=?', (product,)).fetchone()) == (7700, expected_cost, 20)
    after = snapshot(conn)
    assert [row for row in after['products'] if row[0] == other] == [row for row in before['products'] if row[0] == other]
    for table in ('sales', 'sale_items', 'stock_movements'):
        assert after[table] == before[table]
    client.post('/pricing-simulator', data=save)
    assert snapshot(conn) == after


@pytest.mark.parametrize('change', ['price', 'cost', 'archive', 'delete', 'cancel', 'token', 'missing_confirmation'])
def test_pricing_stale_or_unconfirmed_save_changes_nothing(store, change):
    client, conn = store
    product = add_product(client, conn)
    with rendered() as contexts:
        client.post('/pricing-simulator', data={'action': 'preview_price', 'product_id': product, 'new_price': '77'})
    token = contexts[-1]['confirmation']['token']
    if change == 'price':
        conn.execute('UPDATE products SET selling_price=3600 WHERE id=?', (product,))
    elif change == 'cost':
        conn.execute('UPDATE products SET cost_price=2600 WHERE id=?', (product,))
    elif change == 'archive':
        conn.execute('UPDATE products SET is_active=0 WHERE id=?', (product,))
    elif change == 'delete':
        client.post(f'/products/{product}/delete', data={'confirm_delete': 'yes'})
    elif change == 'cancel':
        client.get('/pricing-simulator')
    conn.commit()
    before = snapshot(conn)
    data = {'action': 'apply_price', 'confirmation_token': 'wrong' if change == 'token' else token}
    if change != 'missing_confirmation':
        data['confirm_apply'] = 'on'
    client.post('/pricing-simulator', data=data)
    assert snapshot(conn) == before


@pytest.mark.parametrize('changes', [
    {'product_id': ''}, {'product_id': 'invalid'}, {'product_id': '9' * 100}, {'product_id': '99999'},
    {'new_price': ''}, {'new_price': 'NaN'}, {'new_price': '-1'}, {'new_price': 'Infinity'},
    {'update_cost': 'on', 'new_cost_price': ''}, {'update_cost': 'on', 'new_cost_price': '-1'},
])
def test_pricing_invalid_apply_preview_is_safe(store, changes):
    client, conn = store
    product = add_product(client, conn)
    before = snapshot(conn)
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data={'action': 'preview_price', 'product_id': product, 'new_price': '77', **changes})
    assert response.status_code == 200
    assert contexts[-1]['confirmation'] is None
    assert contexts[-1]['pricing_error']
    assert snapshot(conn) == before


def test_pricing_product_prefill_metadata_and_active_filter(store):
    client, conn = store
    product = add_product(client, conn, '<Coke>')
    archived = add_product(client, conn, 'Archived')
    conn.execute("UPDATE products SET unit='bottles' WHERE id=?", (product,))
    conn.execute('UPDATE products SET is_active=0 WHERE id=?', (archived,))
    conn.commit()
    before = snapshot(conn)
    with rendered() as contexts:
        response = client.get('/pricing-simulator')
    options = contexts[-1]['product_options']
    assert options == [{'id': str(product), 'name': '<Coke>', 'unit': 'bottle', 'stored_unit': 'bottles',
                        'cost_value': '25', 'price_value': '35', 'cost': '₱ 25.00', 'price': '₱ 35.00'}]
    assert '<Coke>' not in response.get_data(as_text=True).split('<main', 1)[1].split('</main>', 1)[0]
    assert snapshot(conn) == before


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_pricing_html_fallback_matches_live_coke_estimate(store, lang):
    client, conn = store
    with client.session_transaction() as session:
        session['lang'] = lang
    before = snapshot(conn)
    live = client.post('/pricing-simulator/estimate', data=COKE).json['result']
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data=COKE)
    assert contexts[-1]['result'] == live
    main = response.get_data(as_text=True).split('<main', 1)[1].split('</main>', 1)[0]
    for expected in ('₱ 66.67', '₱ 76.67', '₱ 77.00', '₱ 10.33', '13.4%', '₱ 924.00', '₱ 800.00', '₱ 124.00'):
        assert expected in main
    assert snapshot(conn) == before


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_pricing_apply_centavos_round_only_at_save_and_translate_confirmation(store, lang):
    client, conn = store
    product = add_product(client, conn, 'Coke')
    with client.session_transaction() as session:
        session['lang'] = lang
    before = snapshot(conn)
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data={
            'action': 'preview_price', 'product_id': product, 'new_price': '₱77.005',
            'update_cost': 'on', 'new_cost_price': '66.665',
        })
    confirmation = contexts[-1]['confirmation']
    message = t('bulk_confirm_message', lang).format(product='Coke', old='₱ 35.00', new='₱ 77.01')
    assert confirmation['message'] == message
    assert message in response.get_data(as_text=True)
    assert snapshot(conn) == before
    client.post('/pricing-simulator', data={
        'action': 'apply_price', 'confirmation_token': confirmation['token'],
        'confirm_apply': 'on', 'update_cost': 'on',
    })
    assert tuple(conn.execute('SELECT selling_price,cost_price FROM products WHERE id=?', (product,)).fetchone()) == (7701, 6667)


@pytest.mark.parametrize('unit', ['piece', 'bottle', 'pack', 'sachet', 'other'])
@pytest.mark.parametrize('field', ['sellable_units', 'expected_quantity'])
def test_pricing_discrete_unit_fields_reject_fraction(store, unit, field):
    client, _ = store
    response = client.post('/pricing-simulator/estimate', data={**COKE, 'sale_unit': unit, field: '1.5'})
    assert response.status_code == 422
    assert response.json['error']


@pytest.mark.parametrize('unit', ['kg', 'liter'])
@pytest.mark.parametrize('field', ['sellable_units', 'expected_quantity'])
def test_pricing_decimal_units_reject_four_places(store, unit, field):
    client, _ = store
    response = client.post('/pricing-simulator/estimate', data={**COKE, 'sale_unit': unit, field: '1.0001'})
    assert response.status_code == 422
    assert response.json['error']


@pytest.mark.parametrize('step', ['.25', '.50', '1'])
def test_pricing_exact_step_does_not_round_up_again(store, step):
    client, _ = store
    result = client.post('/pricing-simulator/estimate', data={**COKE, 'markup_percent': '20', 'rounding_step': step}).json['result']
    assert result['suggested_price'] == result['exact_price'] == '₱ 80.00'


def test_pricing_translation_keys_match():
    keys = {key for key in TRANSLATIONS['en'] if key.startswith('bulk_')}
    assert keys
    assert keys == {key for key in TRANSLATIONS['tl'] if key.startswith('bulk_')}
    for key in keys:
        assert TRANSLATIONS['en'][key].strip()
        assert TRANSLATIONS['tl'][key].strip()
