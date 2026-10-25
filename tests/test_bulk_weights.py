from decimal import Decimal

import pytest
from flask import render_template

import app as app_module
from test_requested_updates import add_product, rendered, store
from translations import t


SACK = {
    'action': 'simulate', 'sale_unit': 'kg', 'total_purchase_cost': '2600',
    'weight_mode': 'estimated', 'estimated_weight': '25', 'custom_weight': '',
    'additional_expenses': '0', 'expected_loss': '0', 'profit_mode': 'markup',
    'markup_percent': '15', 'rounding_step': '0.25',
}


def estimate(**changes):
    return app_module.pricing_estimate({**SACK, **changes}, 'en')


def result(**changes):
    payload = estimate(**changes)
    assert payload['error'] is None, payload
    return payload['result']


@pytest.mark.parametrize('weight,cost,exact,rounded', [
    ('25', '104', '₱ 119.60', '₱ 119.75'),
    ('50', '52', '₱ 59.80', '₱ 60.00'),
])
def test_sack_cost_and_markup(weight, cost, exact, rounded):
    value = result(estimated_weight=weight)
    assert Decimal(value['cost_value']) == Decimal(cost)
    assert value['exact_price'] == exact
    assert value['suggested_price'] == rounded
    assert value['weight_mode'] == 'estimated'
    assert value['expected_quantity'] == weight
    assert value['manual']['cogs'] == '₱ 2,600.00'


def test_three_scenarios_are_alternatives_not_combined():
    value = result(custom_weight='40')
    scenarios = value['scenarios']
    assert [item['key'] for item in scenarios] == ['25', '50', 'custom']
    assert [item['cost_per_unit'] for item in scenarios] == ['₱ 104.00', '₱ 52.00', '₱ 65.00']
    assert [item['exact_price'] for item in scenarios] == ['₱ 119.60', '₱ 59.80', '₱ 74.75']
    assert all(item['provenance'] == 'estimated' for item in scenarios)
    assert value['sellable_quantity'] == '25'
    assert value['total_batch_cost'] == '₱ 2,600.00'


def test_unknown_custom_is_optional_unless_selected():
    value = result()
    custom = value['scenarios'][2]
    assert custom['weight'] is None
    assert custom['error'] == t('bulk_custom_scenario_help')
    assert 'cost_per_unit' not in custom
    assert estimate(estimated_weight='custom')['field_errors'].keys() == {'custom_weight'}
    assert result(estimated_weight='custom', custom_weight='32.125')['sellable_quantity'] == '32.125'


def test_margin_is_different_from_markup_and_rounds_up():
    value = result(estimated_weight='50', profit_mode='margin', margin_percent='25', rounding_step='.50')
    assert value['exact_price'] == '₱ 69.33'
    assert value['suggested_price'] == '₱ 69.50'
    assert value['manual']['margin'] == '25.2%'
    assert value['scenarios'][0]['exact_price'] == '₱ 138.67'
    markup = result(estimated_weight='50', markup_percent='25')
    assert markup['exact_price'] == '₱ 65.00'


@pytest.mark.parametrize('mode,extra', [
    ('markup', {'markup_percent': '0'}),
    ('margin', {'margin_percent': '0'}),
    ('fixed', {'fixed_profit': '0'}),
])
def test_zero_target_keeps_exact_multiple(mode, extra):
    value = result(profit_mode=mode, **extra)
    assert value['exact_price'] == value['suggested_price'] == '₱ 104.00'
    assert value['manual']['profit'] == '₱ 0.00'


def test_delivery_and_shrinkage_count_once_in_all_scenarios():
    value = result(additional_expenses='₱ 100.00', expected_loss='1', estimated_weight='50', custom_weight='28')
    assert value['total_batch_cost'] == '₱ 2,700.00'
    assert value['original_quantity'] == '50'
    assert value['sellable_quantity'] == '49'
    assert value['expected_loss'] == '1'
    assert value['cost_per_unit'] == '₱ 55.10'
    assert value['manual']['cogs'] == '₱ 2,700.00'
    assert [s['cost_per_unit'] for s in value['scenarios']] == ['₱ 112.50', '₱ 55.10', '₱ 100.00']
    assert result(additional_expenses='100')['cost_per_unit'] == '₱ 108.00'
    assert result(expected_loss='1')['cost_per_unit'] == '₱ 108.33'


def test_loss_can_invalidate_one_alternative_without_invalidating_selected():
    value = result(estimated_weight='50', expected_loss='25', custom_weight='20')
    assert value['sellable_quantity'] == '25'
    assert value['scenarios'][0]['error'] == t('bulk_invalid_loss')
    assert value['scenarios'][1]['error'] is None
    assert value['scenarios'][2]['error'] == t('bulk_invalid_loss')
    assert 'cost_per_unit' not in value['scenarios'][0]


def test_corrected_actual_overrides_stale_estimate_and_sellable_input():
    data = {'weight_mode': 'actual', 'estimated_weight': 'custom', 'custom_weight': 'bad',
            'sellable_units': '999', 'expected_loss': '0.125', 'additional_expenses': '100'}
    first = result(actual_weight='25.125', **data)
    corrected = result(actual_weight='50.125', **data)
    assert first['cost_per_unit'] == '₱ 108.00'
    assert corrected['cost_per_unit'] == '₱ 54.00'
    assert corrected['original_quantity'] == '50.125'
    assert corrected['sellable_quantity'] == corrected['expected_quantity'] == '50.000'
    assert corrected['weight_mode'] == 'actual'
    assert corrected['scenarios'] == []
    assert data['custom_weight'] == 'bad'


def test_actual_input_never_silently_overrides_estimated_mode():
    value = result(actual_weight='50')
    assert value['cost_per_unit'] == '₱ 104.00'
    assert value['weight_mode'] == 'estimated'


def test_fractional_forecast_and_manual_price_remain_independent():
    value = result(weight_mode='actual', actual_weight='50', expected_loss='.125',
                   expected_quantity='.125', selling_price='50')
    assert value['expected_quantity'] == '0.125'
    assert value['sellable_quantity'] == '49.875'
    assert value['manual']['revenue'] == '₱ 6.25'
    assert value['manual']['status'] == 'loss'


def test_zero_cost_and_forecast_remain_supported():
    value = result(total_purchase_cost='0', expected_quantity='0', selling_price='0', profit_mode='margin', margin_percent='25')
    assert value['suggested_price'] == value['manual']['profit'] == '₱ 0.00'
    assert value['manual']['margin'] == '—'


@pytest.mark.parametrize('text', ['', '0', '-1', 'NaN', 'Infinity', '1e3', '1,000', '1.0001', '1000000001', '９'])
@pytest.mark.parametrize('field,changes', [
    ('actual_weight', {'weight_mode': 'actual'}),
    ('custom_weight', {'estimated_weight': 'custom'}),
])
def test_invalid_weights_have_field_errors(text, field, changes):
    payload = estimate(**changes, **{field: text})
    assert payload['result'] is None
    assert payload['error']
    assert payload['field_errors'] == {field: payload['error']}


@pytest.mark.parametrize('field,text', [
    ('expected_loss', ''), ('expected_loss', '-1'), ('expected_loss', '25'),
    ('expected_loss', '26'), ('expected_loss', '.0001'), ('expected_loss', 'NaN'),
    ('expected_loss', 'Infinity'), ('expected_loss', 'loss'),
    ('additional_expenses', ''), ('additional_expenses', '-1'), ('additional_expenses', 'NaN'),
    ('additional_expenses', 'Infinity'), ('additional_expenses', '1,00'),
    ('additional_expenses', '1000000001'), ('additional_expenses', '1e2'),
    ('margin_percent', ''), ('margin_percent', '-1'), ('margin_percent', '100'),
    ('margin_percent', '100.1'), ('margin_percent', 'NaN'), ('margin_percent', 'Infinity'),
    ('margin_percent', '25%'), ('margin_percent', '1e1'),
    ('weight_mode', 'unknown'), ('estimated_weight', '30'), ('sale_unit', 'liter'),
])
def test_invalid_values_rejected_with_localized_field_errors(field, text):
    changes = {field: text}
    if field == 'margin_percent':
        changes['profit_mode'] = 'margin'
    for lang in ('en', 'tl'):
        payload = app_module.pricing_estimate({**SACK, **changes}, lang)
        assert payload['result'] is None
        assert payload['field_errors'] == {field: payload['error']}
        assert not payload['error'].startswith('bulk_')
    if field == 'margin_percent':
        assert payload['cost_per_unit'] == '₱ 104.00'


@pytest.mark.parametrize('money', ['1200', '1,200', '₱1200', '₱1,200', '₱ 1,200.00'])
def test_expenses_accept_valid_money_formats(money):
    assert result(additional_expenses=money)['total_batch_cost'] == '₱ 3,800.00'


def test_decimal_precision_not_rounded_before_price_calculation():
    value = result(total_purchase_cost='1', estimated_weight='custom', custom_weight='.003',
                   profit_mode='margin', margin_percent='25')
    assert Decimal(value['cost_value']) > Decimal('333.33')
    assert value['exact_price'] == '₱ 444.44'
    assert value['suggested_price'] == '₱ 444.50'
    assert result(profit_mode='margin', margin_percent='99.99')['exact_price'] == '₱ 1,040,000.00'


def test_supported_long_margin_does_not_overflow_decimal_context():
    value = result(total_purchase_cost='1000000000', additional_expenses='1000000000',
                   estimated_weight='custom', custom_weight='.001', profit_mode='margin',
                   margin_percent='99.' + '9' * 77)
    assert value['suggested_price'].endswith('.00')
    assert value['cost_per_unit'] == '₱ 2,000,000,000,000.00'


def test_legacy_units_are_default_and_can_include_batch_expenses():
    data = {'total_purchase_cost': '800', 'sellable_units': '12', 'sale_unit': 'piece'}
    value = app_module.pricing_estimate(data, 'en')['result']
    assert value['weight_mode'] == 'units'
    assert value['suggested_price'] == '₱ 77.00'
    assert value['scenarios'] == []
    value = app_module.pricing_estimate({**data, 'additional_expenses': '40'}, 'en')['result']
    assert value['cost_per_unit'] == '₱ 70.00'


@pytest.mark.parametrize('lang', ['en', 'tl'])
def test_html_fallback_shows_scenarios_provenance_and_inline_errors(lang):
    for changes in ({'custom_weight': '40'}, {'weight_mode': 'actual', 'actual_weight': '49'}, {'actual_weight': 'NaN', 'weight_mode': 'actual'}):
        data = {**SACK, **changes}
        payload = app_module.pricing_estimate(data, lang)
        with app_module.app.test_request_context('/pricing-simulator', method='POST', data=data):
            html = render_template('pricing_simulator.html', **payload, live_cost=payload['cost_per_unit'],
                                   pricing_error=payload['error'], confirmation=None,
                                   t=lambda key: t(key, lang), csrf_token=lambda: 'test-token')
        if payload['result']:
            value = payload['result']
            assert t('bulk_source_' + value['weight_mode'], lang) in html
            assert value['cost_per_unit'] in html
            if value['scenarios']:
                assert '₱ 119.60' in html and '₱ 59.80' in html
                assert '₱ 65.00' in html
        else:
            assert 'data-bulk-error="actual_weight" role="alert" >' in html
            assert payload['error'] in html
        assert 'name="csrf_token" value="test-token"' in html
        assert t('bulk_weight_help', lang) in html


@pytest.mark.parametrize('lang', ['en', 'tl'])
@pytest.mark.parametrize('mode', ['estimated', 'actual'])
def test_simulations_leave_entire_database_unchanged_and_match_html(store, lang, mode):
    client, conn = store
    product_id = add_product(client, conn)
    with client.session_transaction() as session:
        session['lang'] = lang
    before = tuple(conn.iterdump())
    data = {**SACK, 'weight_mode': mode, 'actual_weight': '48.125', 'custom_weight': '40',
            'expected_loss': '.125', 'additional_expenses': '100'}
    response = client.post('/pricing-simulator/estimate', data=data)
    assert response.status_code == 200
    expected = response.get_json()['result']
    with rendered() as contexts:
        response = client.post('/pricing-simulator', data=data)
    assert response.status_code == 200
    assert contexts[0]['result'] == expected
    html = response.get_data(as_text=True)
    assert t('bulk_source_' + mode, lang) in html
    assert html.count('name="csrf_token"') == 2
    confirmation = client.post('/pricing-simulator', data={
        'action': 'preview_price', 'product_id': product_id,
        'new_price': expected['suggested_value'], 'sale_unit': 'kg',
    })
    assert confirmation.status_code == 200
    assert confirmation.get_data(as_text=True).count('name="csrf_token"') == 3
    assert tuple(conn.iterdump()) == before


@pytest.mark.parametrize('mode', ['estimated', 'actual'])
def test_live_calculation_never_accesses_inventory(monkeypatch, mode):
    def no_database(*args, **kwargs):
        pytest.fail('Pricing estimate must not access inventory')

    monkeypatch.setattr(app_module, 'get_db_connection', no_database)
    with app_module.app.test_request_context('/pricing-simulator/estimate', method='POST', data={**SACK, 'weight_mode': mode, 'actual_weight': '48'}):
        payload, status, headers = app_module.pricing_live_estimate()
    assert status == 200
    assert payload['result']['weight_mode'] == mode
    assert headers['Cache-Control'] == 'no-store'
