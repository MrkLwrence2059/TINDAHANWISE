"""Validated inventory and checkout operations, with one transaction per write."""
from datetime import date
from decimal import Decimal
import hashlib

import ledger
from quantities import (MAX_VALUE, line_total, parse_id, parse_money, parse_quantity,
                        quantity_step, quantity_text, round_cents)
from database import current_time_string, generate_transaction_number


def product_by_id(conn, value, *, active=False):
    product = conn.execute('SELECT * FROM products WHERE id = ?' + (' AND is_active = 1' if active else ''),
                           (parse_id(value),)).fetchone()
    if not product:
        raise ValueError('product_not_found')
    return product


def text_field(form, name, *, required=False, maximum=500):
    value = form.get(name, '').strip()
    if (required and not value) or len(value) > maximum:
        raise ValueError('please_complete_required')
    return value


def money_field(form, name, default=None):
    raw = form.get(name, '')
    value = default if not raw.strip() and default is not None else parse_money(raw)
    if value is None:
        raise ValueError('invalid_money')
    return value


def normalized_unit(unit):
    value = unit.strip().lower()
    if quantity_step(value) == '0.001':
        return 'kg' if value.startswith('k') else 'liter'
    return value


def save_product(conn, form):
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        action = form.get('action')
        now = current_time_string()
        if action in ('archive_product', 'restore_product'):
            product = product_by_id(conn, form.get('product_id'))
            conn.execute('UPDATE products SET is_active = ?, updated_at = ? WHERE id = ?',
                         (int(action == 'restore_product'), now, product['id']))
            return 'product_restored' if action == 'restore_product' else 'product_archived'
        if action not in ('add_product', 'edit_product'):
            raise ValueError('invalid_action')
        product = product_by_id(conn, form.get('product_id')) if action == 'edit_product' else None
        name = text_field(form, 'name', required=True, maximum=200)
        category = text_field(form, 'category', maximum=100)
        unit = text_field(form, 'unit', required=True, maximum=40)
        cost = money_field(form, 'cost_price')
        price = money_field(form, 'selling_price')
        minimum = parse_quantity(form.get('minimum_stock', '0') or '0', unit)
        stock = product['stock_quantity'] if product else parse_quantity(form.get('stock_quantity', '0') or '0', unit)
        if price < cost and form.get('confirm_low_price') != 'on':
            raise ValueError('confirm_low_price')
        duplicate = conn.execute('SELECT id, is_active FROM products WHERE name = ? COLLATE NOCASE AND id != ?',
                                 (name, product['id'] if product else -1)).fetchone()
        if duplicate:
            raise ValueError('product_exists' if duplicate['is_active'] else 'archived_name_exists')
        if product:
            if normalized_unit(unit) != normalized_unit(product['unit']):
                history = conn.execute('SELECT EXISTS(SELECT 1 FROM stock_movements WHERE product_id = ?) '
                                       'OR EXISTS(SELECT 1 FROM sale_items WHERE product_id = ?) '
                                       'OR EXISTS(SELECT 1 FROM purchase_batches WHERE product_id = ?)',
                                       (product['id'], product['id'], product['id'])).fetchone()[0]
                if stock or history:
                    raise ValueError('unit_has_history')
            conn.execute('UPDATE products SET name = ?, category = ?, unit = ?, cost_price = ?, selling_price = ?, '
                         'minimum_stock = ?, updated_at = ? WHERE id = ?',
                         (name, category or None, unit, cost, price, minimum, now, product['id']))
            return 'product_updated'
        product_id = conn.execute('INSERT INTO products (name, category, unit, cost_price, selling_price, stock_quantity, '
                                  'minimum_stock, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)',
                                  (name, category or None, unit, cost, price, stock, minimum, now, now)).lastrowid
        if stock:
            conn.execute("INSERT INTO stock_movements (product_id, change_quantity, reason, note, created_at) VALUES (?, ?, 'initial', ?, ?)",
                         (product_id, stock, 'initial_stock', now))
            ledger.ensure_batches(conn, product_by_id(conn, product_id))
        return 'product_added'


def change_inventory(conn, form):
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        product = product_by_id(conn, form.get('product_id'), active=True)
        ledger.ensure_batches(conn, product)
        unit, now = product['unit'], current_time_string()
        action = form.get('action')
        note = text_field(form, 'note')
        if action == 'restock':
            original = parse_quantity(form.get('quantity', ''), unit, positive=True)
            mode = form.get('weight_mode', 'actual')
            if mode not in ('actual', 'estimated'):
                raise ValueError('invalid_action')
            actual = parse_quantity(form.get('actual_weight') or quantity_text(original), unit, positive=True)
            loss = parse_quantity(form.get('loss_quantity') or '0', unit)
            if loss >= actual:
                raise ValueError('weight_below_consumed')
            sellable = actual - loss
            old_style_cost = money_field(form, 'new_cost_price', product['cost_price'])
            purchase_cost = money_field(form, 'purchase_cost', line_total(old_style_cost, sellable))
            expenses = tuple(money_field(form, field, 0) for field in ('delivery_cost', 'transport_cost', 'loading_cost', 'other_cost'))
            purchased_on = form.get('purchased_on') or now[:10]
            try:
                if date.fromisoformat(purchased_on) > date.fromisoformat(now[:10]):
                    raise ValueError
            except ValueError:
                raise ValueError('invalid_purchase_date') from None
            supplier = text_field(form, 'supplier', maximum=200)
            delta = sellable if mode == 'actual' else Decimal(0)
            new_stock = parse_quantity(product['stock_quantity'] + delta, unit)
            ledger.add_batch(conn, product, delta, purchase_cost, now, status='verified' if mode == 'actual' else 'estimated',
                             original=original, actual=actual if mode == 'actual' else None, loss=loss,
                             expenses=expenses, supplier=supplier, purchased_on=purchased_on, note=note)
            if mode == 'estimated':
                return 'estimated_batch_saved'
            conn.execute('UPDATE products SET stock_quantity = ?, updated_at = ? WHERE id = ?', (new_stock, now, product['id']))
            conn.execute("INSERT INTO stock_movements (product_id, change_quantity, reason, note, created_at) VALUES (?, ?, 'restock', ?, ?)",
                         (product['id'], delta, note or 'batch_restock', now))
            return 'restock_success'
        if action == 'correct_batch':
            batch = conn.execute('SELECT * FROM purchase_batches WHERE id = ? AND product_id = ?',
                                 (parse_id(form.get('batch_id')), product['id'])).fetchone()
            if not batch:
                raise ValueError('invalid_identifier')
            actual = parse_quantity(form.get('actual_weight'), unit, positive=True)
            loss = parse_quantity(form.get('loss_quantity') or '0', unit)
            reason = text_field(form, 'reason', required=True)
            delta = ledger.correct_weight(conn, batch, actual, loss, reason, now)
            new_stock = parse_quantity(product['stock_quantity'] + delta, unit)
            conn.execute('UPDATE products SET stock_quantity = ?, updated_at = ? WHERE id = ?', (new_stock, now, product['id']))
            conn.execute("INSERT INTO stock_movements (product_id, change_quantity, reason, note, created_at) VALUES (?, ?, 'adjustment', ?, ?)",
                         (product['id'], delta, reason, now))
            return 'batch_corrected'
        if action == 'adjust':
            new_stock = parse_quantity(form.get('new_stock', ''), unit)
            reason = text_field(form, 'reason', required=True)
            delta = new_stock - product['stock_quantity']
            movement_id = conn.execute("INSERT INTO stock_movements (product_id, change_quantity, reason, note, created_at) VALUES (?, ?, 'adjustment', ?, ?)",
                                       (product['id'], delta, reason + (': ' + note if note else ''), now)).lastrowid
            if delta < 0:
                ledger.consume(conn, product['id'], -delta, movement_id=movement_id)
            elif delta > 0:
                ledger.add_batch(conn, product, delta, line_total(product['cost_price'], delta), now,
                                 status='adjustment', note=reason)
            conn.execute('UPDATE products SET stock_quantity = ?, updated_at = ? WHERE id = ?', (new_stock, now, product['id']))
            return 'stock_adjusted'
        raise ValueError('invalid_action')


def cart_entry(product, quantity):
    # Only quantities and the reviewed price live in the signed cookie; names/stock stay authoritative in SQLite.
    return {'quantity': quantity_text(quantity), 'quoted_price': product['selling_price']}


def cart_lines(conn, cart):
    entries = []
    seen = set()
    if len(cart) > 40:
        raise ValueError('cart_capacity')
    for key, item in cart.items():
        if not isinstance(item, dict):
            raise ValueError('sale_invalid')
        product = product_by_id(conn, key, active=True)
        if product['id'] in seen:
            raise ValueError('sale_invalid')
        seen.add(product['id'])
        quantity = parse_quantity(item.get('quantity'), product['unit'], positive=True)
        old_quote = item.get('quoted_price', item.get('product', {}).get('selling_price'))
        entries.append({'product': product, 'quantity': quantity, 'key': str(product['id']),
                        'subtotal': line_total(product['selling_price'], quantity),
                        'price_changed': old_quote != product['selling_price']})
    return entries


def checkout(conn, cart, amount, submission_token=None):
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        token_hash = hashlib.sha256(submission_token.encode()).hexdigest() if submission_token else None
        if token_hash and conn.execute('SELECT 1 FROM checkout_receipts WHERE token_hash=?', (token_hash,)).fetchone():
            raise ValueError('sale_invalid')
        entries = cart_lines(conn, cart)
        if not entries:
            raise ValueError('cart_empty')
        for entry in entries:
            if entry['price_changed']:
                raise ValueError('cart_price_changed')
            if entry['quantity'] > entry['product']['stock_quantity']:
                raise ValueError('not_enough_stock')
            ledger.ensure_batches(conn, entry['product'])
        total = sum(entry['subtotal'] for entry in entries)
        received = parse_money(amount)
        if received is None or received < total:
            raise ValueError('amount_below_total')
        if total > int(MAX_VALUE * 100):
            raise ValueError('invalid_money')
        now = current_time_string()
        transaction = generate_transaction_number(conn)
        sale_id = conn.execute('INSERT INTO sales (transaction_number, total_amount, amount_received, change_amount, created_at) '
                               'VALUES (?, ?, ?, ?, ?)', (transaction, total, received, received - total, now)).lastrowid
        if token_hash:
            conn.execute('INSERT INTO checkout_receipts (token_hash,sale_id,created_at) VALUES (?,?,?)', (token_hash, sale_id, now))
        for entry in entries:
            product, quantity = entry['product'], entry['quantity']
            item_id = conn.execute('INSERT INTO sale_items (sale_id, product_id, product_name_snapshot, quantity, '
                                   'unit_cost_snapshot, unit_price_snapshot, subtotal, unit_snapshot) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                                   (sale_id, product['id'], product['name'], quantity, product['cost_price'],
                                    product['selling_price'], entry['subtotal'], product['unit'])).lastrowid
            cost = ledger.consume(conn, product['id'], quantity, sale_item_id=item_id)
            conn.execute('UPDATE sale_items SET cost_total = ?, unit_cost_snapshot = ? WHERE id = ?',
                         (cost, round_cents(Decimal(cost) / quantity), item_id))
            conn.execute('UPDATE products SET stock_quantity = ?, updated_at = ? WHERE id = ?',
                         (product['stock_quantity'] - quantity, now, product['id']))
            conn.execute("INSERT INTO stock_movements (product_id, change_quantity, reason, reference_sale_id, created_at) VALUES (?, ?, 'sale', ?, ?)",
                         (product['id'], -quantity, sale_id, now))
        return transaction, received - total


def profit_total(conn, start, end=None):
    column = 's.created_at' if ' ' in start else 'date(s.created_at)'
    sql = f'SELECT si.* FROM sale_items si JOIN sales s ON s.id = si.sale_id WHERE {column} >= ?'
    params = [start]
    if end:
        sql += f' AND {column} <= ?'
        params.append(end)
    return sum(item['subtotal'] - (item['cost_total'] if item['cost_total'] is not None
                                  else line_total(item['unit_cost_snapshot'], item['quantity']))
               for item in conn.execute(sql, params))
