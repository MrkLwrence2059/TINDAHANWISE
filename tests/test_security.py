import secrets

import pytest
from flask import Flask, render_template_string, session

from security import configure_security, csrf_token, safe_local_redirect
from translations import t


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in ("TINDAHANWISE_ENV", "TINDAHANWISE_SECRET_KEY", "SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def secure_app(tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path / "instance"))
    app.config.update(TESTING=True, CSRF_ENABLED=True)
    configure_security(app)

    @app.get("/form")
    def form():
        return render_template_string('{{ csrf_token() }}')

    @app.route("/change", methods=["POST", "PUT", "PATCH", "DELETE", "CUSTOM"])
    @app.post("/pricing-simulator/estimate")
    def change():
        session["changed"] = True
        return {"ok": True}

    return app


def test_token_is_random_session_bound_and_stable(secure_app):
    first, second = secure_app.test_client(), secure_app.test_client()
    token = first.get("/form").get_data(as_text=True)
    assert len(token) >= 32
    assert first.get("/form").get_data(as_text=True) == token
    assert second.get("/form").get_data(as_text=True) != token
    with first.session_transaction() as saved:
        assert saved["_csrf_token"] == token


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "CUSTOM"])
@pytest.mark.parametrize("invalid", [None, "foreign", "unicode"])
def test_mutations_reject_missing_and_foreign_tokens(secure_app, method, invalid):
    client = secure_app.test_client()
    client.get("/form")
    token = None
    if invalid == "foreign":
        token = secure_app.test_client().get("/form").get_data(as_text=True)
    elif invalid == "unicode":
        token = "hindi-wasto-\u2713"
    response = client.open("/change", method=method, data={} if token is None else {"csrf_token": token})
    assert response.status_code == 400
    assert response.headers["Cache-Control"] == "no-store"
    assert t("csrf_error", "en") in response.get_data(as_text=True)
    with client.session_transaction() as saved:
        assert "changed" not in saved


@pytest.mark.parametrize("transport", ["form", "header"])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_valid_token_accepts_form_and_header(secure_app, transport, method):
    client = secure_app.test_client()
    token = client.get("/form").get_data(as_text=True)
    kwargs = {"data": {"csrf_token": token}} if transport == "form" else {"headers": {"X-CSRF-Token": token}}
    response = client.open("/change", method=method, **kwargs)
    assert response.status_code == 200
    with client.session_transaction() as saved:
        assert saved["changed"] is True


def test_header_allows_json_mutation(secure_app):
    client = secure_app.test_client()
    token = client.get("/form").get_data(as_text=True)
    response = client.post("/change", json={"value": 1}, headers={"X-CSRF-Token": token})
    assert response.status_code == 200


def test_unsolicited_token_without_session_is_rejected(secure_app):
    response = secure_app.test_client().post("/change", data={"csrf_token": secrets.token_urlsafe(32)})
    assert response.status_code == 400


@pytest.mark.parametrize("lang", ["en", "tl"])
@pytest.mark.parametrize("target,kwargs", [
    ("/pricing-simulator/estimate", {"data": {"cost": "1"}}),
    ("/change", {"json": {"cost": 1}}),
    ("/change", {"headers": {"Accept": "application/json"}}),
])
def test_json_error_is_localized(secure_app, lang, target, kwargs):
    client = secure_app.test_client()
    with client.session_transaction() as saved:
        saved["lang"] = lang
    response = client.post(target, **kwargs)
    assert response.status_code == 400
    assert response.json == {"error": t("csrf_error", lang), "result": None, "csrf_error": True}


def test_html_error_offers_safe_recovery_and_is_localized(secure_app):
    client = secure_app.test_client()
    with client.session_transaction() as saved:
        saved["lang"] = "tl"
    response = client.post("/change", headers={"Referer": "https://foreign.example/form"})
    body = response.get_data(as_text=True)
    assert response.status_code == 400
    assert t("csrf_error", "tl") in body
    assert 'href="/"' in body
    assert "foreign.example" not in body
    response = client.post("/change", headers={"Referer": "http://localhost/form"})
    assert 'href="/form"' in response.get_data(as_text=True)


@pytest.mark.parametrize("setting,expected", [(False, 200), (True, 400), (None, 400), (0, 400), ("False", 400)])
def test_only_explicit_boolean_false_disables_csrf(secure_app, setting, expected):
    secure_app.config["CSRF_ENABLED"] = setting
    assert secure_app.test_client().post("/change").status_code == expected


def test_default_security_is_on_even_in_testing(tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path))
    app.config["TESTING"] = True
    configure_security(app)
    assert app.config["CSRF_ENABLED"] is True
    assert app.test_client().post("/anything").status_code == 400


@pytest.mark.parametrize("secret", [None, "", "short", "x" * 64, "changeme-0123456789-abcdefghijklmno"])
def test_production_fails_closed_without_strong_environment_secret(tmp_path, monkeypatch, secret):
    monkeypatch.setenv("TINDAHANWISE_ENV", "production")
    if secret is not None:
        monkeypatch.setenv("TINDAHANWISE_SECRET_KEY", secret)
    app = Flask(__name__, instance_path=str(tmp_path / "instance"))
    app.config["SECRET_KEY"] = secrets.token_urlsafe(48)
    with pytest.raises(RuntimeError):
        configure_security(app)
    assert not (tmp_path / "instance").exists()


@pytest.mark.parametrize("variable", ["TINDAHANWISE_SECRET_KEY", "SECRET_KEY"])
def test_production_secret_and_cookie_configuration(tmp_path, monkeypatch, variable):
    monkeypatch.setenv("TINDAHANWISE_ENV", "production")
    secret = secrets.token_urlsafe(48)
    monkeypatch.setenv(variable, secret)
    app = Flask(__name__, instance_path=str(tmp_path / "instance"))
    configure_security(app)
    assert app.secret_key == secret
    assert app.config["SESSION_COOKIE_SECURE"] is True
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert app.config["MAX_CONTENT_LENGTH"] == 2 * 1024 * 1024
    assert not (tmp_path / "instance").exists()
    app.add_url_rule("/token", view_func=csrf_token)
    cookie = app.test_client().get("/token", base_url="https://localhost").headers["Set-Cookie"]
    assert "; Secure" in cookie and "; HttpOnly" in cookie and "; SameSite=Lax" in cookie


def test_preferred_environment_secret_wins(tmp_path, monkeypatch):
    preferred = secrets.token_urlsafe(48)
    monkeypatch.setenv("TINDAHANWISE_SECRET_KEY", preferred)
    monkeypatch.setenv("SECRET_KEY", secrets.token_urlsafe(48))
    app = Flask(__name__, instance_path=str(tmp_path))
    configure_security(app)
    assert app.secret_key == preferred


def test_local_secret_persists_without_logging_or_overwriting(tmp_path, capsys):
    first = Flask("first", instance_path=str(tmp_path / "instance"))
    configure_security(first)
    secret_file = tmp_path / "instance" / ".secret_key"
    original = secret_file.read_bytes()
    second = Flask("second", instance_path=first.instance_path)
    configure_security(second)
    assert first.secret_key == second.secret_key
    assert len(first.secret_key) >= 32
    assert secret_file.read_bytes() == original
    assert first.config["SESSION_COOKIE_SECURE"] is False
    output = capsys.readouterr()
    assert not output.out and not output.err


def test_corrupt_local_secret_is_not_overwritten(tmp_path):
    secret_file = tmp_path / ".secret_key"
    secret_file.write_text("invalid", encoding="utf-8")
    app = Flask(__name__, instance_path=str(tmp_path))
    with pytest.raises(RuntimeError):
        configure_security(app)
    assert secret_file.read_text(encoding="utf-8") == "invalid"


def test_configured_body_limit_is_preserved_and_enforced(tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path))
    app.config["MAX_CONTENT_LENGTH"] = 16
    configure_security(app)
    assert app.config["MAX_CONTENT_LENGTH"] == 16
    assert app.test_client().post("/change", data={"value": "x" * 100}).status_code == 413


@pytest.mark.parametrize("referrer,expected", [
    ("/products?view=all#top", "/products?view=all#top"),
    ("products", "/products"),
    ("http://localhost/products", "/products"),
    ("http://localhost:80/products", "/products"),
    (None, "/fallback"),
    ("", "/fallback"),
    ("//evil.example/path", "/fallback"),
    ("https://evil.example/path", "/fallback"),
    ("https://localhost/path", "/fallback"),
    ("http://localhost:8080/path", "/fallback"),
    ("http://localhost.evil.example/path", "/fallback"),
    ("http://localhost@evil.example/path", "/fallback"),
    ("http://user@localhost/path", "/fallback"),
    ("http://localhost//evil.example", "/fallback"),
    ("http://localhost/%252fevil.example", "/fallback"),
    ("http://[broken/path", "/fallback"),
    ("javascript:alert(1)", "/fallback"),
    ("/\\evil.example/path", "/fallback"),
    ("\\\\evil.example/path", "/fallback"),
    ("/%5cevil.example", "/fallback"),
    ("/%2fevil.example", "/fallback"),
    ("/%252fevil.example", "/fallback"),
    ("/products%0d%0aLocation:evil", "/fallback"),
    (" \n//evil.example", "/fallback"),
])
def test_safe_local_redirect(secure_app, referrer, expected):
    with secure_app.test_request_context(base_url="http://localhost"):
        assert safe_local_redirect(referrer, "/fallback") == expected


def test_unsafe_fallback_is_never_used(secure_app):
    with secure_app.test_request_context():
        assert safe_local_redirect(None, "//evil.example") == "/"


def test_configuration_is_idempotent(secure_app):
    configure_security(secure_app)
    assert len(secure_app.before_request_funcs[None]) == 1
