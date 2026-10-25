"""Exact quantity and centavo boundaries shared by inventory and checkout."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MAX_VALUE = Decimal('1000000000')
FRACTIONAL_UNITS = frozenset(('kg', 'kilo', 'kilos', 'kilogram', 'kilograms', 'l', 'liter', 'liters', 'litre', 'litres'))


def quantity_step(unit):
    return '0.001' if str(unit).strip().lower() in FRACTIONAL_UNITS else '1'


def quantity_text(value):
    text = format(Decimal(value), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def parse_quantity(value, unit, *, positive=False):
    text = str(value).strip()
    if len(text) > 40 or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)', text):
        raise ValueError('invalid_quantity')
    quantity = Decimal(text)
    if quantity > MAX_VALUE or (positive and quantity == 0) or quantity % Decimal(quantity_step(unit)):
        raise ValueError('invalid_quantity')
    return quantity


def parse_id(value):
    text = str(value)
    if not re.fullmatch(r'[0-9]{1,18}', text) or int(text) <= 0:
        raise ValueError('invalid_identifier')
    return int(text)


def parse_money(value):
    if value is None:
        return None
    text = str(value).strip()
    if text.startswith('₱'):
        text = text[1:].strip()
    if len(text) > 80 or not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?|\.[0-9]+', text):
        return None
    try:
        amount = Decimal(text.replace(',', ''))
        if not amount.is_finite() or not 0 <= amount <= MAX_VALUE:
            return None
        return round_cents(amount * 100)
    except InvalidOperation:
        return None


def round_cents(value):
    return int(Decimal(value).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def to_milli(quantity):
    value = Decimal(quantity) * 1000
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError('invalid_quantity')
    return int(value)


def from_milli(value):
    return Decimal(value) / 1000


def unit_cost_from_milli(cost_cents, quantity_milli):
    if quantity_milli <= 0:
        return None
    return round_cents(Decimal(cost_cents) * 1000 / Decimal(quantity_milli))


def line_total(price_cents, quantity):
    total = round_cents(Decimal(price_cents) * Decimal(quantity))
    if not 0 <= total <= int(MAX_VALUE * 100):
        raise ValueError('invalid_money')
    return total
