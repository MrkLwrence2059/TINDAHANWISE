"""Keep legacy business tests independent of transport-layer CSRF validation."""

import sys

import pytest


@pytest.fixture(autouse=True)
def business_tests_without_csrf(monkeypatch):
    # Do not import the application: isolated security tests must not open its DB.
    app_module = sys.modules.get("app")
    if app_module is not None and hasattr(app_module, "app"):
        monkeypatch.setitem(app_module.app.config, "CSRF_ENABLED", False)
