import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

from security import configure_security
from flask import Flask


ROOT = Path(__file__).resolve().parents[1]


def test_vercel_requires_environment_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("TINDAHANWISE_ENV", raising=False)
    monkeypatch.delenv("TINDAHANWISE_SECRET_KEY", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    instance = tmp_path / "instance"
    app = Flask(__name__, instance_path=str(instance))
    with pytest.raises(RuntimeError, match="Production requires"):
        configure_security(app)
    assert not instance.exists()


def test_vercel_demo_runtime(tmp_path):
    env = os.environ.copy()
    env.update(VERCEL="1", TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path))
    env["TINDAHANWISE_DB_PATH"] = str(tmp_path / "must-not-use.db")
    script = '''
import os
from pathlib import Path
import secrets
import tempfile
from flask import url_for

os.environ["TINDAHANWISE_SECRET_KEY"] = secrets.token_urlsafe(48)
import app
import database

expected = Path(tempfile.gettempdir()) / "tindahanwise-demo" / "tindahanwise.db"
assert Path(database.DB_PATH) == expected
assert app.app.config["DEMO_MODE"] is True
assert app.app.config["SESSION_COOKIE_SECURE"] is True
assert app.app.config["CSRF_ENABLED"] is True
client = app.app.test_client()
with app.app.test_request_context():
    routes = [url_for(endpoint) for endpoint in (
        "index", "dashboard", "products", "inventory", "sales", "pricing_simulator", "analytics"
    )]
for route in routes:
    response = client.get(route, base_url="https://demo.example", follow_redirects=True)
    assert response.status_code == 200, (route, response.status_code)
    assert b"Demo only" in response.data
assert expected.exists()
assert not Path(os.environ["TINDAHANWISE_DB_PATH"]).exists()
assert client.post("/products", base_url="https://demo.example").status_code == 400
with client.session_transaction(base_url="https://demo.example") as session:
    token = session["_csrf_token"]
response = client.post("/products", base_url="https://demo.example", data={
    "csrf_token": token, "action": "add_product", "name": "Demo Rice",
    "category": "", "unit": "kg", "cost_price": "25", "selling_price": "35",
    "stock_quantity": "20", "minimum_stock": "3",
}, follow_redirects=True)
assert response.status_code == 200
with app.app.app_context():
    row = database.get_db_connection().execute("SELECT name FROM products").fetchone()
    assert row["name"] == "Demo Rice"
response = client.get("/set_language/tl", base_url="https://demo.example", follow_redirects=True)
assert b"Demo lamang" in response.data
'''
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_local_database_configuration_is_unchanged(tmp_path):
    env = os.environ.copy()
    env.pop("VERCEL", None)
    env.pop("TINDAHANWISE_DB_PATH", None)
    script = '''
import os
import database
assert database.DB_PATH == os.environ.get(
    "TINDAHANWISE_DB_PATH", os.path.join(database.BASE_DIR, "instance", "tindahanwise.db")
)
'''
    for override in (None, str(tmp_path / "custom.db")):
        if override:
            env["TINDAHANWISE_DB_PATH"] = override
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr


def test_build_publishes_static_assets_without_private_files(tmp_path):
    shutil.copyfile(ROOT / "vercel_build.py", tmp_path / "vercel_build.py")
    shutil.copytree(ROOT / "static", tmp_path / "static")
    (tmp_path / "instance").mkdir()
    (tmp_path / "instance" / "private.db").write_text("private")
    for _ in range(2):
        runpy.run_path(str(tmp_path / "vercel_build.py"), run_name="__main__")
    for source in (ROOT / "static").rglob("*"):
        if source.is_file():
            target = tmp_path / "public" / "static" / source.relative_to(ROOT / "static")
            assert target.read_bytes() == source.read_bytes()
    assert not (tmp_path / "public" / "instance").exists()
