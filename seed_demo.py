"""Seed an empty database atomically; never replace existing store records."""
from contextlib import closing
from decimal import Decimal

import database
import ledger


def seed_demo_data():
    database.initialize_db()
    with closing(database.get_db_connection()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        if any(conn.execute(f'SELECT EXISTS(SELECT 1 FROM {table})').fetchone()[0]
               for table in ('products', 'sales', 'stock_movements', 'checkout_receipts')):
            print('Database already contains records. Nothing was inserted.')
            return
        now = database.current_time_string()
        rows = [
            ('Rice', 'Groceries', 'kg', 2500, 3500, 15, 3),
            ('Instant Noodles', 'Snacks', 'pack', 1200, 1800, 20, 5),
            ('Cooking Oil', 'Groceries', 'bottle', 4500, 6200, 10, 2),
            ('Soap', 'Household', 'bar', 800, 1300, 25, 4),
        ]
        products = []
        for name, category, unit, cost, price, stock, minimum in rows:
            product_id = conn.execute(
                'INSERT INTO products (name, category, unit, cost_price, selling_price, stock_quantity, '
                'minimum_stock, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)',
                (name, category, unit, cost, price, stock, minimum, now, now),
            ).lastrowid
            product = conn.execute('SELECT * FROM products WHERE id = ?', (product_id,)).fetchone()
            products.append(product)
            ledger.ensure_batches(conn, product)
            conn.execute(
                'INSERT INTO stock_movements (product_id, change_quantity, reason, note, created_at) '
                'VALUES (?, ?, ?, ?, ?)', (product_id, stock, 'initial', 'initial_stock', now),
            )
        sale_id = conn.execute(
            'INSERT INTO sales (transaction_number, total_amount, amount_received, change_amount, created_at) '
            'VALUES (?, ?, ?, ?, ?)', (database.generate_transaction_number(conn), 5300, 6000, 700, now),
        ).lastrowid
        for product in products[:2]:
            item_id = conn.execute(
                'INSERT INTO sale_items (sale_id, product_id, product_name_snapshot, quantity, '
                'unit_cost_snapshot, unit_price_snapshot, subtotal, unit_snapshot) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (sale_id, product['id'], product['name'], Decimal(1), product['cost_price'],
                 product['selling_price'], product['selling_price'], product['unit']),
            ).lastrowid
            cost = ledger.consume(conn, product['id'], Decimal(1), sale_item_id=item_id)
            conn.execute('UPDATE sale_items SET cost_total = ? WHERE id = ?', (cost, item_id))
            conn.execute('UPDATE products SET stock_quantity = ? WHERE id = ?',
                         (product['stock_quantity'] - Decimal(1), product['id']))
            conn.execute(
                'INSERT INTO stock_movements (product_id, change_quantity, reason, reference_sale_id, created_at) '
                'VALUES (?, ?, ?, ?, ?)', (product['id'], Decimal(-1), 'sale', sale_id, now),
            )
    print(f'Demo data inserted using database: {database.DB_PATH}')


if __name__ == '__main__':
    seed_demo_data()
