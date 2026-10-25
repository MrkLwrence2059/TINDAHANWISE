import os
import sqlite3
import tempfile
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from flask import g, has_app_context
from quantities import parse_money, quantity_text

sqlite3.register_adapter(Decimal, quantity_text)
sqlite3.register_converter('QUANTITY_TEXT', lambda value: Decimal(value.decode('ascii')))
_initialized_databases = set()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if os.environ.get('VERCEL') == '1':
    # Vercel demo storage is disposable and must never use a bundled store database.
    DB_PATH = os.path.join(tempfile.gettempdir(), 'tindahanwise-demo', 'tindahanwise.db')
else:
    DB_PATH = os.environ.get('TINDAHANWISE_DB_PATH', os.path.join(BASE_DIR, 'instance', 'tindahanwise.db'))

try:
    MANILA_TZ = ZoneInfo("Asia/Manila")
except Exception:
    from datetime import timezone

    MANILA_TZ = timezone(timedelta(hours=8))


def now_manila():
    return datetime.now(MANILA_TZ)


def get_db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=10, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    if has_app_context():
        g.setdefault('database_connections', []).append(conn)
    return conn


def close_db_connections(_error=None):
    for conn in g.pop('database_connections', []):
        conn.close()


def initialize_db(path=None):
    from migrations import migrate
    path = os.path.abspath(path or DB_PATH)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    identity = (path, os.stat(path).st_ino) if os.path.exists(path) else None
    if identity in _initialized_databases:
        return
    conn = sqlite3.connect(path, timeout=30, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    try:
        migrate(conn, path)
        _initialized_databases.add((path, os.stat(path).st_ino))
    finally:
        conn.close()


def parse_money_input(value):
    return parse_money(value)


def format_money(value):
    cents = int(value or 0)
    return f"₱ {Decimal(cents) / Decimal('100'):,.2f}"


def today_local_date_string():
    return now_manila().date().isoformat()


def current_time_string():
    return now_manila().strftime("%Y-%m-%d %H:%M:%S")


def get_stock_status(stock_quantity, minimum_stock):
    if stock_quantity <= 0:
        return "out_of_stock"
    if stock_quantity <= minimum_stock:
        return "low_stock"
    return "in_stock"


def generate_transaction_number(conn):
    today = now_manila().strftime("%Y%m%d")
    # Reserve the next daily number inside the caller's sale transaction.
    conn.execute(
        "INSERT INTO sale_number_sequences (sale_date, last_serial) VALUES (?, 1) "
        "ON CONFLICT(sale_date) DO UPDATE SET last_serial = last_serial + 1",
        (today,),
    )
    row = conn.execute(
        "SELECT last_serial FROM sale_number_sequences WHERE sale_date = ?", (today,)
    ).fetchone()
    return f"SALE-{today}-{row['last_serial']:04d}"
