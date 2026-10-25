"""Versioned, atomic SQLite upgrades with consistent pre-migration backups."""
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from ledger import ensure_batches
from quantities import line_total, parse_quantity

SCHEMA_VERSION = 1
OLD_COLUMNS = {
    'products': {'id', 'name', 'category', 'unit', 'cost_price', 'selling_price', 'stock_quantity',
                 'minimum_stock', 'is_active', 'created_at', 'updated_at'},
    'sale_items': {'id', 'sale_id', 'product_id', 'product_name_snapshot', 'quantity',
                   'unit_cost_snapshot', 'unit_price_snapshot', 'subtotal'},
    'stock_movements': {'id', 'product_id', 'change_quantity', 'reason', 'reference_sale_id', 'note', 'created_at'},
}


def statements(text):
    buffer = ''
    for line in text.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            yield buffer.strip()
            buffer = ''
    if buffer.strip():
        raise RuntimeError('Incomplete migration SQL')


def backup_database(db_path):
    path = Path(db_path).resolve()
    folder = path.parent / 'backups'
    folder.mkdir(exist_ok=True)
    target = folder / (path.stem + '-before-v1-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.db')
    source = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
        if destination.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Database backup integrity check failed')
    finally:
        destination.close()
        source.close()
    return target


def migrate(conn, db_path):
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    if version == SCHEMA_VERSION:
        return None
    if version > SCHEMA_VERSION:
        raise RuntimeError('Database version is newer than this application')
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'products'").fetchone()
    backup = backup_database(db_path) if exists else None
    base = Path(__file__).parent
    schema = list(statements((base / 'schema.sql').read_text(encoding='utf-8')))
    conn.execute('PRAGMA foreign_keys = OFF')
    try:
        conn.execute('BEGIN EXCLUSIVE')
        # Another worker may have completed the upgrade while this connection waited.
        if conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION:
            conn.rollback()
            return backup
        if exists:
            objects = conn.execute("SELECT sql FROM sqlite_master WHERE type IN ('index', 'trigger') "
                                   "AND tbl_name IN ('products', 'sale_items', 'stock_movements') AND sql IS NOT NULL").fetchall()
            sequences = dict(conn.execute('SELECT name, seq FROM sqlite_sequence').fetchall())
            for table, expected in OLD_COLUMNS.items():
                columns = [row['name'] for row in conn.execute('PRAGMA table_info(' + table + ')')]
                if set(columns) != expected:
                    raise RuntimeError('Unexpected columns in ' + table + '; manual migration required. Backup: ' + str(backup))
                create = next(sql for sql in schema if re.search(r'CREATE TABLE IF NOT EXISTS ' + table + r'\s*\(', sql))
                conn.execute(create.replace('CREATE TABLE IF NOT EXISTS ' + table, 'CREATE TABLE _migrate_' + table, 1))
                names = ', '.join(columns)
                conn.execute(f'INSERT INTO _migrate_{table} ({names}) SELECT {names} FROM {table}')
                conn.execute('DROP TABLE ' + table)
                conn.execute('ALTER TABLE _migrate_' + table + ' RENAME TO ' + table)
                if table in sequences:
                    conn.execute('UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?', (sequences[table], table))
            for row in objects:
                conn.execute(row['sql'])
        for sql in schema:
            if not sql.startswith('PRAGMA'):
                conn.execute(sql)
        for sql in statements((base / 'ledger.sql').read_text(encoding='utf-8')):
            conn.execute(sql)
        for product in conn.execute('SELECT * FROM products').fetchall():
            parse_quantity(product['stock_quantity'], product['unit'])
            parse_quantity(product['minimum_stock'], product['unit'])
            ensure_batches(conn, product)
        for item in conn.execute('SELECT si.*, p.unit FROM sale_items si JOIN products p ON p.id = si.product_id').fetchall():
            quantity = parse_quantity(item['quantity'], item['unit'], positive=True)
            conn.execute('UPDATE sale_items SET cost_total = ?, unit_snapshot = ? WHERE id = ?',
                         (line_total(item['unit_cost_snapshot'], quantity), item['unit'], item['id']))
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('Foreign key check failed; migration rolled back')
        conn.execute('PRAGMA user_version = ' + str(SCHEMA_VERSION))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute('PRAGMA foreign_keys = ON')
    return backup


if __name__ == '__main__':
    import argparse
    import database
    parser = argparse.ArgumentParser(description='Back up and safely migrate a TindahanWise database (never resets data).')
    parser.add_argument('--database', default=database.DB_PATH)
    args = parser.parse_args()
    database.initialize_db(args.database)
    print('Migration complete; database version', SCHEMA_VERSION)
