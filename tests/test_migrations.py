"""Legacy-to-FIFO migrations against isolated copies of the backed-up schema."""
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sqlite3

import pytest

import database
import ledger
import migrations
import store

ROOT = Path(__file__).resolve().parents[1]
LEGACY_SCHEMA = ROOT / 'backups' / 'before-batch-upgrade-20261017-204152' / 'schema.sql'
NOW = '2026-10-17 12:00:00'


def connect(path):
    conn = sqlite3.connect(path, timeout=10, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def database_state(conn):
    schema = [tuple(row) for row in conn.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]
    tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    rows = {name: [tuple(row) for row in conn.execute('SELECT * FROM "' + name + '" ORDER BY rowid')] for name in tables}
    return conn.execute('PRAGMA user_version').fetchone()[0], schema, rows


def legacy_rows(conn):
    result = {}
    for table in ('products', 'sale_items', 'stock_movements'):
        columns = sorted(migrations.OLD_COLUMNS[table])
        result[table] = [tuple(row) for row in conn.execute('SELECT ' + ','.join(columns) + ' FROM ' + table + ' ORDER BY id')]
    result['sales'] = [tuple(row) for row in conn.execute('SELECT * FROM sales ORDER BY id')]
    result['sale_number_sequences'] = [tuple(row) for row in conn.execute('SELECT * FROM sale_number_sequences ORDER BY sale_date')]
    return result


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    path = tmp_path / 'legacy.db'
    conn = connect(path)
    conn.executescript(LEGACY_SCHEMA.read_text(encoding='utf-8'))
    conn.executescript('''
        CREATE INDEX custom_active_product ON products(category, name) WHERE is_active=1;
        CREATE INDEX custom_item_history ON sale_items(product_id, sale_id);
        CREATE INDEX custom_movement_history ON stock_movements(product_id, created_at);
        CREATE TABLE product_audit (id INTEGER PRIMARY KEY, product_id INTEGER REFERENCES products(id), note TEXT);
        CREATE TRIGGER custom_product_audit AFTER UPDATE OF name ON products
        BEGIN INSERT INTO product_audit(product_id,note) VALUES(NEW.id,NEW.name); END;
    ''')
    with conn:
        conn.executemany('INSERT INTO products(id,name,category,unit,cost_price,selling_price,stock_quantity,minimum_stock,is_active,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)', [
            (7, 'Rice', 'Food', 'kg', 1050, 1500, '2.125', '.125', 1, NOW, NOW),
            (19, 'Water', 'Drinks', 'liter', 700, 1200, '0', '.5', 0, NOW, NOW),
            (23, 'Coffee', 'Food', 'sachet', 300, 500, '4', '2', 1, NOW, NOW),
        ])
        conn.execute("INSERT INTO sales VALUES(11,'SALE-20261017-0042',3750,4000,250,?)", (NOW,))
        conn.executemany('INSERT INTO sale_items VALUES(?,?,?,?,?,?,?,?)', [
            (31, 11, 7, 'Rice old name', '1.5', 1000, 1500, 2250),
            (32, 11, 19, 'Water old name', '1.25', 800, 1200, 1500),
        ])
        conn.executemany('INSERT INTO stock_movements VALUES(?,?,?,?,?,?,?)', [
            (41, 7, '3.625', 'initial', None, 'old opening', NOW),
            (42, 7, '-1.5', 'sale', 11, None, NOW),
            (43, 19, '1.25', 'initial', None, 'old opening', NOW),
            (44, 19, '-1.25', 'sale', 11, None, NOW),
            (45, 23, '4', 'initial', None, 'old opening', NOW),
        ])
        conn.execute("INSERT INTO sale_number_sequences VALUES('20261017',900)")
        conn.execute("INSERT INTO sale_number_sequences VALUES('20261016',77)")
        conn.execute("INSERT INTO product_audit VALUES(1,7,'existing audit')")
        # Deleted identifiers remain reserved, independently of the surviving maximum ID.
        conn.execute('INSERT INTO products SELECT 250,\'Deleted\',category,unit,cost_price,selling_price,0,minimum_stock,is_active,created_at,updated_at FROM products WHERE id=7')
        conn.execute('DELETE FROM products WHERE id=250')
        conn.execute("INSERT INTO sales VALUES(350,'DELETED-SALE',0,0,0,?)", (NOW,))
        conn.execute('DELETE FROM sales WHERE id=350')
        conn.execute('INSERT INTO sale_items SELECT 450,sale_id,product_id,product_name_snapshot,quantity,unit_cost_snapshot,unit_price_snapshot,subtotal FROM sale_items WHERE id=31')
        conn.execute('DELETE FROM sale_items WHERE id=450')
        conn.execute('INSERT INTO stock_movements SELECT 550,product_id,change_quantity,reason,reference_sale_id,note,created_at FROM stock_movements WHERE id=41')
        conn.execute('DELETE FROM stock_movements WHERE id=550')
    monkeypatch.setattr(database, 'DB_PATH', str(path))
    monkeypatch.setattr(database, 'now_manila', lambda: datetime(2026, 10, 17, 12, 0, 0))
    monkeypatch.setattr(store, 'current_time_string', lambda: NOW)
    yield conn, path
    conn.close()


def test_migration_preserves_all_legacy_values_ids_and_totals(legacy):
    conn, path = legacy
    before = legacy_rows(conn)
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 0
    migrations.migrate(conn, path)
    assert legacy_rows(conn) == before
    assert conn.execute('PRAGMA user_version').fetchone()[0] == migrations.SCHEMA_VERSION
    assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert tuple(conn.execute('SELECT SUM(total_amount),SUM(amount_received),SUM(change_amount) FROM sales').fetchone()) == (3750, 4000, 250)
    items = conn.execute('SELECT id,quantity,cost_total,unit_snapshot FROM sale_items ORDER BY id').fetchall()
    assert [tuple(row) for row in items] == [(31, Decimal('1.5'), 1500, 'kg'), (32, Decimal('1.25'), 1000, 'liter')]
    assert all(isinstance(row['quantity'], Decimal) for row in items)
    assert store.profit_total(conn, NOW[:10]) == 1250
    for row in conn.execute('SELECT stock_quantity,minimum_stock FROM products'):
        assert isinstance(row['stock_quantity'], Decimal)
        assert isinstance(row['minimum_stock'], Decimal)
    assert [row[0] for row in conn.execute('SELECT change_quantity FROM stock_movements ORDER BY id')] == [Decimal('3.625'), Decimal('-1.5'), Decimal('1.25'), Decimal('-1.25'), Decimal(4)]


def test_opening_batches_match_current_stock_not_historical_purchase_guesses(legacy):
    conn, path = legacy
    migrations.migrate(conn, path)
    batches = conn.execute('SELECT product_id,status,unit_snapshot,received_milli,remaining_milli,remaining_cost FROM purchase_batches ORDER BY product_id').fetchall()
    assert [tuple(row) for row in batches] == [(7, 'opening', 'kg', 2125, 2125, 2231), (23, 'opening', 'sachet', 4000, 4000, 1200)]
    assert conn.execute('SELECT COUNT(*) FROM batch_allocations').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM batch_corrections').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM stock_movements').fetchone()[0] == 5


def test_migration_backup_is_complete_preupgrade_snapshot_and_readable(legacy):
    conn, path = legacy
    before = database_state(conn)
    backup = migrations.migrate(conn, path)
    assert isinstance(backup, Path)
    assert backup.parent == path.parent / 'backups'
    assert backup != path
    assert backup.is_file()
    old = connect(backup)
    try:
        assert database_state(old) == before
        assert old.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert old.execute('PRAGMA foreign_key_check').fetchall() == []
        assert old.execute("SELECT type FROM pragma_table_info('products') WHERE name='stock_quantity'").fetchone()[0] == 'INTEGER'
        assert old.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='purchase_batches'").fetchone()[0] == 0
    finally:
        old.close()


def test_migration_is_idempotent_after_reopen_and_does_not_duplicate_backups(legacy):
    conn, path = legacy
    migrations.migrate(conn, path)
    before = database_state(conn)
    backups = sorted((path.parent / 'backups').iterdir())
    assert migrations.migrate(conn, path) is None
    reopened = connect(path)
    try:
        assert migrations.migrate(reopened, path) is None
        assert database_state(reopened) == before
    finally:
        reopened.close()
    assert sorted((path.parent / 'backups').iterdir()) == backups


def test_custom_indexes_triggers_external_foreign_keys_survive_rebuild(legacy):
    conn, path = legacy
    custom = [tuple(row) for row in conn.execute("SELECT name,sql FROM sqlite_master WHERE name LIKE 'custom_%' ORDER BY name")]
    migrations.migrate(conn, path)
    assert [tuple(row) for row in conn.execute("SELECT name,sql FROM sqlite_master WHERE name LIKE 'custom_%' ORDER BY name")] == custom
    assert conn.execute('PRAGMA foreign_key_list(product_audit)').fetchone()['table'] == 'products'
    assert conn.execute('PRAGMA foreign_key_list(sale_items)').fetchall()
    with conn:
        conn.execute("UPDATE products SET name='Renamed Rice' WHERE id=7")
    assert [tuple(row) for row in conn.execute('SELECT product_id,note FROM product_audit ORDER BY id')] == [(7, 'existing audit'), (7, 'Renamed Rice')]
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute("INSERT INTO product_audit(product_id,note) VALUES(999,'orphan')")
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute('DELETE FROM products WHERE id=7')
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_deleted_identifier_and_transaction_number_highwaters_survive(legacy):
    conn, path = legacy
    before = dict(conn.execute('SELECT name,seq FROM sqlite_sequence'))
    migrations.migrate(conn, path)
    after = dict(conn.execute('SELECT name,seq FROM sqlite_sequence'))
    for name in ('products', 'sales', 'sale_items', 'stock_movements'):
        assert after[name] == before[name]
    assert store.save_product(conn, dict(action='add_product', name='New product', unit='kg', cost_price='1', selling_price='2', stock_quantity='1', minimum_stock='0')) == 'product_added'
    pid = conn.execute("SELECT id FROM products WHERE name='New product'").fetchone()[0]
    assert pid == 251
    result = store.checkout(conn, {str(pid): {'quantity': '.5', 'quoted_price': 200}}, '2', submission_token='post-upgrade')
    assert result == ('SALE-20261017-0901', 100)
    assert conn.execute('SELECT MAX(id) FROM sales').fetchone()[0] == 351
    assert conn.execute('SELECT MAX(id) FROM sale_items').fetchone()[0] == 451
    assert conn.execute('SELECT MAX(id) FROM stock_movements').fetchone()[0] == 552
    assert conn.execute("SELECT last_serial FROM sale_number_sequences WHERE sale_date='20261016'").fetchone()[0] == 77


def test_missing_daily_sequence_is_rebuilt_from_surviving_sales(legacy):
    conn, path = legacy
    with conn:
        conn.execute("DELETE FROM sale_number_sequences WHERE sale_date='20261017'")
    migrations.migrate(conn, path)
    with conn:
        assert database.generate_transaction_number(conn) == 'SALE-20261017-0043'
    assert conn.execute("SELECT last_serial FROM sale_number_sequences WHERE sale_date='20261016'").fetchone()[0] == 77


def test_archived_product_preserves_history_and_duplicate_name_reservation(legacy):
    conn, path = legacy
    migrations.migrate(conn, path)
    assert conn.execute('SELECT is_active FROM products WHERE id=19').fetchone()[0] == 0
    before = database_state(conn)
    with pytest.raises(ValueError, match='archived_name_exists'):
        store.save_product(conn, dict(action='add_product',name='WATER',unit='liter',cost_price='7',selling_price='12',stock_quantity='0',minimum_stock='0'))
    assert database_state(conn) == before
    item = conn.execute('SELECT * FROM sale_items WHERE id=32').fetchone()
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        ledger.restore_item(conn, item, NOW)
    returned = conn.execute("SELECT remaining_milli,remaining_cost,unit_snapshot FROM purchase_batches WHERE product_id=19 AND status='return'").fetchone()
    assert tuple(returned) == (1250, 1000, 'liter')
    assert conn.execute('SELECT stock_quantity FROM products WHERE id=19').fetchone()[0] == Decimal('1.25')
    assert conn.execute('SELECT is_active FROM products WHERE id=19').fetchone()[0] == 0


@pytest.mark.parametrize('table', ['products', 'sale_items', 'stock_movements'])
def test_unsupported_extra_column_rolls_back_schema_data_and_version(legacy, table):
    conn, path = legacy
    conn.execute(f'ALTER TABLE {table} ADD COLUMN extension_value TEXT')
    conn.commit()
    before = database_state(conn)
    with pytest.raises(RuntimeError, match='Unexpected columns in ' + table):
        migrations.migrate(conn, path)
    assert database_state(conn) == before
    assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert not conn.in_transaction
    backup_files = list((path.parent / 'backups').glob('*.db'))
    assert len(backup_files) == 1
    old = connect(backup_files[0])
    try:
        assert database_state(old) == before
    finally:
        old.close()


@pytest.mark.parametrize('table,column', [('products','category'), ('sale_items','product_name_snapshot'), ('stock_movements','note')])
def test_unsupported_missing_column_rolls_back(legacy, table, column):
    conn, path = legacy
    if column == 'category':
        conn.execute('DROP INDEX idx_products_category')
        conn.execute('DROP INDEX custom_active_product')
    conn.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
    conn.commit()
    before = database_state(conn)
    with pytest.raises(RuntimeError, match='Unexpected columns'):
        migrations.migrate(conn, path)
    assert database_state(conn) == before
    assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1


@pytest.mark.parametrize('sql', [
    "UPDATE products SET stock_quantity=.5 WHERE id=23",
    "UPDATE products SET minimum_stock=.0001 WHERE id=7",
    "UPDATE sale_items SET quantity=.0001 WHERE id=31",
])
def test_invalid_legacy_quantities_abort_without_partial_upgrade(legacy, sql):
    conn, path = legacy
    with conn:
        conn.execute(sql)
    before = database_state(conn)
    with pytest.raises(ValueError, match='invalid_quantity'):
        migrations.migrate(conn, path)
    assert database_state(conn) == before
    assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE '_migrate_%'").fetchone()[0] == 0


def test_existing_orphan_foreign_key_aborts_upgrade_and_preserves_original(legacy):
    conn, path = legacy
    conn.execute('PRAGMA foreign_keys=OFF')
    with conn:
        conn.execute('UPDATE stock_movements SET product_id=999 WHERE id=45')
    conn.execute('PRAGMA foreign_keys=ON')
    before = database_state(conn)
    with pytest.raises(RuntimeError, match='Foreign key check failed'):
        migrations.migrate(conn, path)
    assert database_state(conn) == before
    assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert conn.execute('PRAGMA user_version').fetchone()[0] == 0


def test_future_version_is_rejected_before_writes_or_backup(legacy):
    conn, path = legacy
    conn.execute('PRAGMA user_version=999')
    before = database_state(conn)
    with pytest.raises(RuntimeError, match='newer than this application'):
        migrations.migrate(conn, path)
    assert database_state(conn) == before
    assert not (path.parent / 'backups').exists()


def test_trigger_failure_during_migration_rolls_back_every_rebuilt_table(legacy):
    conn, path = legacy
    conn.execute("CREATE TRIGGER reject_migration BEFORE UPDATE ON sale_items BEGIN SELECT RAISE(ABORT,'legacy trigger failure'); END")
    conn.commit()
    before = database_state(conn)
    with pytest.raises(sqlite3.IntegrityError, match='legacy trigger failure'):
        migrations.migrate(conn, path)
    assert database_state(conn) == before
    assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1


def test_backup_failure_leaves_database_untouched(legacy, monkeypatch):
    conn, path = legacy
    before = database_state(conn)

    def fail_backup(_path):
        raise OSError('backup unavailable')

    monkeypatch.setattr(migrations, 'backup_database', fail_backup)
    with pytest.raises(OSError, match='backup unavailable'):
        migrations.migrate(conn, path)
    assert database_state(conn) == before
    assert not conn.in_transaction


def test_empty_database_initializes_versioned_schema_without_backup(tmp_path):
    path = tmp_path / 'empty.db'
    conn = connect(path)
    try:
        assert migrations.migrate(conn, path) is None
        assert conn.execute('PRAGMA user_version').fetchone()[0] == migrations.SCHEMA_VERSION
        expected = {'products', 'sales', 'sale_items', 'stock_movements', 'sale_number_sequences',
                    'purchase_batches', 'batch_allocations', 'batch_corrections', 'checkout_receipts'}
        actual = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert expected <= actual
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert not (tmp_path / 'backups').exists()
        before = database_state(conn)
        assert migrations.migrate(conn, path) is None
        assert database_state(conn) == before
    finally:
        conn.close()


def test_initialize_db_uses_explicit_isolated_path_and_is_idempotent(legacy):
    conn, path = legacy
    database.initialize_db(str(path))
    before = database_state(conn)
    backups = list((path.parent / 'backups').iterdir())
    database.initialize_db(str(path))
    assert database_state(conn) == before
    assert list((path.parent / 'backups').iterdir()) == backups
    assert conn.execute('PRAGMA user_version').fetchone()[0] == migrations.SCHEMA_VERSION
