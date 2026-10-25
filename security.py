"""Session, CSRF and local redirect protection, independent of database setup."""

import hmac
import os
from pathlib import Path
import secrets
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from flask import current_app, jsonify, render_template_string, request, session

from translations import TRANSLATIONS, t


_MESSAGES = {
    "en": {
        "csrf_error": "This form has expired or could not be verified. Reload the form and try again. No changes were saved.",
        "csrf_return": "Return to the form",
    },
    "tl": {
        "csrf_error": "Nag-expire ang form o hindi ito mapatunayan. I-reload ang form at subukan muli. Walang na-save na pagbabago.",
        "csrf_return": "Bumalik sa form",
    },
}


def _strong_secret(value):
    return (
        isinstance(value, str)
        and len(value) >= 32
        and len(set(value)) >= 8
        and not any(word in value.lower() for word in ("changeme", "change-me", "replace-me", "password", "tindahanwise-secret"))
    )


def _local_secret(instance_path):
    directory = Path(instance_path)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / ".secret_key"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if path.is_symlink():
            raise RuntimeError("The local session secret must be a regular private file.") from None
        try:
            value = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise RuntimeError("Cannot read the local session secret file.") from None
        if not _strong_secret(value):
            raise RuntimeError("The local session secret file is invalid; restore a valid secret before starting.")
        return value
    value = secrets.token_urlsafe(48)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
    return value


def _local_target(value):
    if not isinstance(value, str) or not value:
        return None
    decoded = value
    for _ in range(5):
        if (
            decoded.startswith("//")
            or "\\" in decoded
            or any(ord(char) <= 32 or ord(char) == 127 for char in decoded)
        ):
            return None
        expanded = unquote(decoded)
        if expanded == decoded:
            break
        decoded = expanded
    else:
        return None
    try:
        origin = urlsplit(request.host_url)
        candidate = urlsplit(urljoin(request.host_url, value))
        if (
            candidate.scheme not in {"http", "https"}
            or candidate.username is not None
            or candidate.password is not None
            or candidate.scheme != origin.scheme
            or candidate.hostname != origin.hostname
            or (candidate.port or (443 if candidate.scheme == "https" else 80))
            != (origin.port or (443 if origin.scheme == "https" else 80))
        ):
            return None
        path = candidate.path or "/"
        # Return a local path, never a network-path reference after stripping an origin.
        decoded_path = urlsplit(urljoin(request.host_url, decoded)).path
        if decoded_path.startswith("//"):
            return None
        return urlunsplit(("", "", path, candidate.query, candidate.fragment))
    except ValueError:
        return None


def safe_local_redirect(referrer, fallback="/"):
    """Return a same-origin local URL, or a validated fallback (ultimately '/')."""
    return _local_target(referrer) or _local_target(fallback) or "/"


def csrf_token():
    """Get a per-session CSRF token for a hidden field or request header."""
    token = session.get("_csrf_token")
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _csrf_error():
    lang = session.get("lang", "en")
    if lang not in _MESSAGES:
        lang = "en"
    message = t("csrf_error", lang)
    if (
        request.is_json
        or request.path.rstrip("/") == "/pricing-simulator/estimate"
        or request.accept_mimetypes.best == "application/json"
    ):
        response = jsonify(error=message, result=None, csrf_error=True)
    else:
        response = current_app.make_response(render_template_string(
            '<!doctype html><html lang="{{ lang }}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>{{ message }}</title></head><body><main>'
            '<p role="alert">{{ message }}</p><a href="{{ target }}">{{ label }}</a>'
            '</main></body></html>',
            lang=lang,
            message=message,
            target=safe_local_redirect(request.referrer, "/"),
            label=t("csrf_return", lang),
        ))
    response.status_code = 400
    response.headers["Cache-Control"] = "no-store"
    return response


def _enforce_csrf():
    if current_app.config.get("CSRF_ENABLED") is False:
        return None
    if request.method in {"GET", "HEAD", "OPTIONS", "TRACE"}:
        return None
    expected = session.get("_csrf_token")
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    if (
        not isinstance(expected, str)
        or not expected
        or not isinstance(supplied, str)
        or not supplied
        or not hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))
    ):
        return _csrf_error()
    return None


def configure_security(app):
    """Call immediately after Flask construction, before other request hooks.

    Production requires a randomly generated environment secret with at least
    32 characters and 8 distinct characters; obvious placeholders are rejected.
    Local runs persist a random secret at instance_path/.secret_key. Keep that
    directory private (including Windows ACLs) and outside version control.
    CSRF is enabled even in testing; only the explicit boolean False disables it.
    """
    production = (
        os.environ.get("TINDAHANWISE_ENV", "").strip().lower() == "production"
        or os.environ.get("VERCEL") == "1"
    )
    secret = os.environ.get("TINDAHANWISE_SECRET_KEY") or os.environ.get("SECRET_KEY")
    if secret is not None and not _strong_secret(secret):
        raise RuntimeError("Configure a strong randomly generated TINDAHANWISE_SECRET_KEY or SECRET_KEY (at least 32 characters and 8 distinct characters).")
    if production and secret is None:
        raise RuntimeError("Production requires TINDAHANWISE_SECRET_KEY or SECRET_KEY.")
    app.config.update(
        SECRET_KEY=secret if secret is not None else _local_secret(app.instance_path),
        SESSION_COOKIE_SECURE=production,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if app.config.get("MAX_CONTENT_LENGTH") is None:
        app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
    app.config.setdefault("CSRF_ENABLED", True)
    for lang, messages in _MESSAGES.items():
        dictionary = TRANSLATIONS.setdefault(lang, {})
        for key, value in messages.items():
            dictionary.setdefault(key, value)
    app.jinja_env.globals["csrf_token"] = csrf_token
    if not app.extensions.get("tindahanwise_security"):
        app.before_request(_enforce_csrf)
        app.extensions["tindahanwise_security"] = True
