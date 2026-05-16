"""
Root conftest.py
Re-exports all shared fixtures from tests/fixtures/shopify.py so that
every test file in tests/generated/ can use them without explicit imports.
"""
from tests.fixtures.shopify import (   # noqa: F401
    base_url,
    browser_context,
    page,
    authenticated_page,
    _auth_state,
)
