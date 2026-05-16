"""
tests/fixtures/shopify.py
Shared Pytest fixtures for all Playwright tests.

Fixtures
--------
base_url              — Shopify store root URL (from env)
browser_context       — Configured Playwright browser context (stealth hardened)
page                  — Blank page inside the context
authenticated_page    — Page with a customer already logged in (session-cached)
checkout_data         — Dict of all customer / address / payment details (from env)
guest_checkout_page   — Page landed on /thank_you after full guest checkout
auth_checkout_page    — Page landed on /thank_you after full logged-in checkout

Debugging
---------
If login or checkout fails, a screenshot + HTML dump are saved under reports/.

── Why fetch-based login? ────────────────────────────────────────────────────
This store has invisible hCaptcha bound to the submit button via
data-hcaptcha-bound="true". Clicking submit causes hCaptcha JS to intercept
the POST, cancel form navigation, and open a windoid popup — leaving
Playwright on about:blank.

Fix: run a fetch() POST inside the browser's JS context. This POSTs directly
to /account/login, bypassing the hCaptcha event listener entirely. The session
cookie (_shopify_y / _secure_session_id) is set in the browser context normally.

── Shopify Checkout notes ────────────────────────────────────────────────────
Shopify's checkout (checkout.shopify.com) is a separate domain from the store.
The checkout form is rendered in iframes or React-hydrated sections — field IDs
change between themes and Shopify versions. This fixture targets the current
Shopify One-Page Checkout (2024+) selectors. If your store uses legacy
three-page checkout, set SHOPIFY_LEGACY_CHECKOUT=true in .env.

Test card (Shopify Bogus Gateway):
  Card number : 1  (success), 2 (fail), 3 (exception)
  Expiry      : any future date e.g. 02/26
  CVV         : any 3 digits e.g. 123
  Name        : any string

Real Stripe test card (if store uses Stripe):
  Card number : 4242 4242 4242 4242
  Expiry      : 12/26   CVV: 123   ZIP: 10001
──────────────────────────────────────────────────────────────────────────────
"""

from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass

import pytest
from playwright.sync_api import BrowserContext, Page, sync_playwright
from dotenv import load_dotenv

load_dotenv()

# Ensure report dirs exist
pathlib.Path("reports").mkdir(exist_ok=True)
pathlib.Path("reports/checkout").mkdir(exist_ok=True)

# ── Stealth init script ───────────────────────────────────────────────────────

_STEALTH_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver',  { get: () => undefined });
    Object.defineProperty(navigator, 'plugins',    { get: () => [1, 2, 3] });
    Object.defineProperty(navigator, 'languages',  { get: () => ['en-US', 'en'] });
    window.chrome = { runtime: {} };
    const _origPermQuery = window.navigator.permissions.query.bind(navigator.permissions);
    window.navigator.permissions.query = (p) =>
        p.name === 'notifications'
            ? Promise.resolve({ state: Notification.permission })
            : _origPermQuery(p);
"""

# ── Login selectors (Brooklyn theme — PascalCase IDs) ────────────────────────
_SEL_EMAIL    = "#CustomerEmail"
_SEL_PASSWORD = "#CustomerPassword"
_SEL_SUBMIT   = "#customer_login input[type='submit'][value='Sign In']"

# ── Checkout selectors — Shopify One-Page Checkout (2024+) ───────────────────
# Comma-separated: _fill_field() tries each in order until one is visible.
# Set SHOPIFY_LEGACY_CHECKOUT=true in .env to use _CHECKOUT_LEGACY instead.

_CHECKOUT = {
    # Contact (guest only)
    "email":           "#email, input[name='email'], [data-customer-email]",

    # Shipping address
    "first_name":      "#TextField0, input[name='firstName'], [autocomplete='shipping given-name']",
    "last_name":       "#TextField1, input[name='lastName'],  [autocomplete='shipping family-name']",
    "address1":        "#TextField2, input[name='address1'],  [autocomplete='shipping address-line1']",
    "address2":        "#TextField3, input[name='address2'],  [autocomplete='shipping address-line2']",
    "city":            "#TextField4, input[name='city'],      [autocomplete='shipping address-level2']",
    "state":           "select[name='province'], select[name='zone'], [autocomplete='shipping address-level1']",
    "zip":             "#TextField5, input[name='postalCode'], input[name='zip'], [autocomplete='shipping postal-code']",
    "phone":           "#TextField6, input[name='phone'], [autocomplete='shipping tel']",
    "country":         "select[name='countryCode'], select[name='country'], [autocomplete='shipping country']",

    # Shipping method (first/cheapest option)
    "shipping_method": "input[name='shippingMethodHandle'], input[name='delivery_method']",

    # Payment — Bogus Gateway or Stripe (iframe-wrapped)
    "card_number":     "#number, [data-card-field='number'], iframe[id*='card-fields-number'] >> input",
    "card_name":       "#name,   [data-card-field='name'],   iframe[id*='card-fields-name']   >> input",
    "card_expiry":     "#expiry, [data-card-field='expiry'], iframe[id*='card-fields-expiry'] >> input",
    "card_cvv":        "#verification_value, [data-card-field='verification_value'], iframe[id*='card-fields-verification'] >> input",

    # Billing address
    "billing_same":    "#billing_address_selector_same_as_shipping, input[value='same_as_shipping']",

    # Complete order
    "pay_button":      "button[id*='checkout-pay-button'], button:has-text('Pay now'), button:has-text('Complete order'), button:has-text('Place order')",

    # Confirmation page
    "thank_you":       "h2:has-text('Thank you'), h1:has-text('Order confirmed'), .os-header__heading",
    "order_number":    ".os-order-number, [data-test-id='order-number']",
}

_CHECKOUT_LEGACY = {
    "email":           "#checkout_email",
    "first_name":      "#checkout_shipping_address_first_name",
    "last_name":       "#checkout_shipping_address_last_name",
    "address1":        "#checkout_shipping_address_address1",
    "address2":        "#checkout_shipping_address_address2",
    "city":            "#checkout_shipping_address_city",
    "state":           "#checkout_shipping_address_province",
    "zip":             "#checkout_shipping_address_zip",
    "phone":           "#checkout_shipping_address_phone",
    "country":         "#checkout_shipping_address_country",
    "shipping_method": ".radio-wrapper input[type='radio']",
    "card_number":     "#number",
    "card_name":       "#name",
    "card_expiry":     "#expiry",
    "card_cvv":        "#verification_value",
    "billing_same":    "#billing_address_selector_same_as_shipping",
    "pay_button":      "#continue_button, button[id*='complete_order']",
    "thank_you":       ".os-header__heading, h2.os-step__title",
    "order_number":    ".os-order-number",
}


# ── Checkout data model ───────────────────────────────────────────────────────

@dataclass
class CheckoutData:
    """
    All details required to complete a Shopify checkout.
    Read from .env — add these keys to your .env file:

        CHECKOUT_EMAIL          test customer email
        CHECKOUT_PHONE          phone number
        CHECKOUT_FIRST_NAME     shipping first name
        CHECKOUT_LAST_NAME      shipping last name
        CHECKOUT_ADDRESS1       street address
        CHECKOUT_ADDRESS2       apt / suite (optional)
        CHECKOUT_CITY           city
        CHECKOUT_STATE          province/state code  e.g. NY
        CHECKOUT_ZIP            postal code
        CHECKOUT_COUNTRY        country code         e.g. US
        CHECKOUT_CARD_NUMBER    1 (Bogus success) or 4242424242424242 (Stripe)
        CHECKOUT_CARD_NAME      name on card
        CHECKOUT_CARD_EXPIRY    MM/YY  e.g. 02/26
        CHECKOUT_CARD_CVV       3 digits
        CHECKOUT_BILLING_SAME   true | false  (default: true)
    """
    email:      str
    phone:      str
    first_name: str
    last_name:  str
    address1:   str
    address2:   str
    city:       str
    state:      str
    zip:        str
    country:    str
    card_number: str
    card_name:   str
    card_expiry: str
    card_cvv:    str
    billing_same_as_shipping: bool = True

    @classmethod
    def from_env(cls) -> "CheckoutData":
        return cls(
            email       = os.environ.get("CHECKOUT_EMAIL",       os.environ.get("SHOPIFY_ADMIN_EMAIL", "test@example.com")),
            phone       = os.environ.get("CHECKOUT_PHONE",       "555-555-5555"),
            first_name  = os.environ.get("CHECKOUT_FIRST_NAME",  "Test"),
            last_name   = os.environ.get("CHECKOUT_LAST_NAME",   "User"),
            address1    = os.environ.get("CHECKOUT_ADDRESS1",    "123 Test Street"),
            address2    = os.environ.get("CHECKOUT_ADDRESS2",    ""),
            city        = os.environ.get("CHECKOUT_CITY",        "New York"),
            state       = os.environ.get("CHECKOUT_STATE",       "NY"),
            zip         = os.environ.get("CHECKOUT_ZIP",         "10001"),
            country     = os.environ.get("CHECKOUT_COUNTRY",     "US"),
            card_number = os.environ.get("CHECKOUT_CARD_NUMBER", "1"),   # Bogus Gateway: 1=success
            card_name   = os.environ.get("CHECKOUT_CARD_NAME",   "Test User"),
            card_expiry = os.environ.get("CHECKOUT_CARD_EXPIRY", "02/26"),
            card_cvv    = os.environ.get("CHECKOUT_CARD_CVV",    "123"),
            billing_same_as_shipping = os.environ.get("CHECKOUT_BILLING_SAME", "true").lower() == "true",
        )


# ── base_url ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def base_url() -> str:
    url = os.environ.get("SHOPIFY_BASE_URL", "").rstrip("/")
    if not url:
        pytest.fail("SHOPIFY_BASE_URL is not set. Add it to your .env file.")
    return url


# ── browser_context ───────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def browser_context(base_url: str):
    """Single stealth-hardened browser context shared across the test session."""
    headless = os.environ.get("PLAYWRIGHT_HEADLESS", "true").lower() == "true"
    slow_mo  = int(os.environ.get("PLAYWRIGHT_SLOW_MO", "0"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=headless,
            slow_mo=slow_mo,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--no-sandbox",
                "--disable-infobars",
                "--window-size=1440,900",
            ],
        )
        context = browser.new_context(
            base_url=base_url,
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            timezone_id="America/New_York",
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        )
        context.add_init_script(_STEALTH_SCRIPT)
        context.set_default_timeout(int(os.environ.get("PLAYWRIGHT_TIMEOUT", "30000")))
        yield context
        context.close()
        browser.close()


# ── page ──────────────────────────────────────────────────────────────────────

@pytest.fixture()
def page(browser_context: BrowserContext) -> Page:
    """Fresh page for each test; closed automatically after the test."""
    p = browser_context.new_page()
    yield p
    p.close()


# ── checkout_data ─────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def checkout_data() -> CheckoutData:
    """
    Session-scoped customer/address/payment data read from .env.
    Inject into any test that needs to assert on form values.
    """
    return CheckoutData.from_env()


# ── Internal helpers ──────────────────────────────────────────────────────────

def _save_debug_artifacts(p: Page, label: str = "debug") -> None:
    """Save a screenshot and HTML dump under reports/ for post-mortem inspection."""
    try:
        path = f"reports/debug_{label}.png"
        pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
        p.screenshot(path=path, full_page=True)
        pathlib.Path(f"reports/debug_{label}.html").write_text(
            p.content(), encoding="utf-8"
        )
        print(f"[shopify.py] Debug artifacts → {path}  |  URL: {p.url}")
    except Exception as e:
        print(f"[shopify.py] Could not save debug artifacts: {e}")


def _fetch_login(p: Page, email: str, password: str) -> dict:
    """
    POST login credentials via fetch() inside the browser JS context.
    Bypasses hCaptcha (data-hcaptcha-bound) which intercepts the submit click.
    Returns: { ok: bool, status: int, finalUrl: str }
    """
    result = p.evaluate(
        """
        async ([email, password]) => {
            try {
                const body = new URLSearchParams({
                    'form_type':          'customer_login',
                    'utf8':               '✓',
                    'customer[email]':    email,
                    'customer[password]': password,
                });
                const resp = await fetch('/account/login', {
                    method:      'POST',
                    credentials: 'include',
                    headers: {
                        'Content-Type':     'application/x-www-form-urlencoded',
                        'Accept':           'text/html,application/xhtml+xml',
                        'X-Requested-With': '',
                    },
                    body:     body.toString(),
                    redirect: 'follow',
                });
                return { ok: resp.ok, status: resp.status, finalUrl: resp.url };
            } catch (err) {
                return { ok: false, status: 0, finalUrl: '', error: String(err) };
            }
        }
        """,
        [email, password],
    )
    if not result:
        raise RuntimeError("fetch() returned null — JS evaluation failed.")
    if result.get("error"):
        raise RuntimeError(f"fetch() threw inside browser: {result['error']}")
    return result


def _add_first_product_to_cart(p: Page, base_url: str) -> None:
    """
    Adds the first available product to the cart via the Shopify AJAX Cart API.
    Falls back to UI click if the API call fails (e.g. no products.json access).
    """
    result = p.evaluate(
        """
        async () => {
            try {
                const r = await fetch('/products.json?limit=1', { credentials: 'include' });
                const d = await r.json();
                const variant = d.products?.[0]?.variants?.[0];
                if (!variant) return { ok: false, error: 'No products found' };

                const cr = await fetch('/cart/add.js', {
                    method:      'POST',
                    credentials: 'include',
                    headers:     { 'Content-Type': 'application/json' },
                    body:        JSON.stringify({ id: variant.id, quantity: 1 }),
                });
                const cd = await cr.json();
                return { ok: cr.ok, title: cd.title };
            } catch (err) {
                return { ok: false, error: String(err) };
            }
        }
        """,
    )

    if result and result.get("ok"):
        print(f"[shopify.py] Added to cart via API: {result.get('title')}")
        return

    # UI fallback
    print(f"[shopify.py] API add-to-cart failed ({result.get('error', '?')}), using UI fallback")
    p.goto(f"{base_url}/collections/all", wait_until="domcontentloaded", timeout=30_000)
    p.wait_for_timeout(2000)

    p.locator(
        ".product-card a, .grid__item a, .product-item a, "
        "[data-product-card] a, .ProductItem a"
    ).first.click()
    p.wait_for_load_state("domcontentloaded")
    p.wait_for_timeout(1500)

    p.locator(
        "button[name='add'], #AddToCart, .btn--add-to-cart, "
        "button:has-text('Add to cart'), button:has-text('Add to Cart')"
    ).first.click()
    p.wait_for_timeout(2000)


def _proceed_to_checkout(p: Page, base_url: str) -> None:
    """Navigate to /cart and click the Checkout button. Waits for checkout URL."""
    p.goto(f"{base_url}/cart", wait_until="domcontentloaded", timeout=30_000)
    p.wait_for_timeout(2000)

    p.locator(
        "input[name='checkout'], button[name='checkout'], "
        "a[href*='/checkout'], .cart__checkout, "
        "button:has-text('Check out'), button:has-text('Checkout')"
    ).first.click()

    p.wait_for_url("**/checkouts/**", timeout=30_000)
    p.wait_for_load_state("domcontentloaded")
    p.wait_for_timeout(3000)  # React hydration settle time
    print(f"[shopify.py] Checkout URL: {p.url}")


def _fill_field(p: Page, selector: str, value: str, label: str = "") -> bool:
    """
    Tries each comma-separated selector until one is visible and fillable.
    Handles both regular inputs and iframe-wrapped payment fields (>> syntax).
    Returns True if filled, False if nothing matched.
    """
    if not value:
        return True  # skip optional empty fields

    for sel in [s.strip() for s in selector.split(",")]:
        try:
            if ">>" in sel:
                # iframe-wrapped field e.g. Shopify card inputs
                frame_sel, input_sel = [s.strip() for s in sel.split(">>", 1)]
                inp = p.frame_locator(frame_sel).locator(input_sel).first
                inp.wait_for(timeout=5000)
                inp.fill(value)
                print(f"[shopify.py] Filled iframe '{label or sel}'")
                return True

            loc = p.locator(sel).first
            loc.wait_for(state="visible", timeout=5000)
            loc.fill(value)
            print(f"[shopify.py] Filled '{label or sel}'")
            return True
        except Exception:
            continue

    print(f"[shopify.py] ⚠ Could not fill '{label}' — tried: {selector}")
    return False


def _select_option(p: Page, selector: str, value: str, label: str = "") -> bool:
    """Select a <select> option by value. Tries each comma-separated selector."""
    if not value:
        return True
    for sel in [s.strip() for s in selector.split(",")]:
        try:
            loc = p.locator(sel).first
            loc.wait_for(state="visible", timeout=5000)
            loc.select_option(value=value)
            print(f"[shopify.py] Selected '{value}' in '{label or sel}'")
            return True
        except Exception:
            continue
    print(f"[shopify.py] ⚠ Could not select '{label}'")
    return False


def _fill_checkout_form(p: Page, data: CheckoutData, sels: dict, guest: bool) -> None:
    """
    Fills the entire Shopify checkout form in order:
      contact (guest only) → shipping address → shipping method → payment → billing

    Args:
        p     : Playwright Page on checkout.shopify.com
        data  : CheckoutData populated from .env
        sels  : _CHECKOUT or _CHECKOUT_LEGACY depending on store config
        guest : True = fill email field; False = skip (logged-in, pre-filled)
    """
    legacy = os.environ.get("SHOPIFY_LEGACY_CHECKOUT", "false").lower() == "true"

    # ── Contact email (guest only) ────────────────────────────────────────
    if guest:
        _fill_field(p, sels["email"], data.email, "email")
        p.wait_for_timeout(500)

    # ── Shipping address ──────────────────────────────────────────────────
    _fill_field(p, sels["first_name"], data.first_name, "first_name")
    _fill_field(p, sels["last_name"],  data.last_name,  "last_name")

    # Country must be set first — it repopulates the state/province dropdown
    _select_option(p, sels["country"], data.country, "country")
    p.wait_for_timeout(800)

    _fill_field(p,    sels["address1"], data.address1, "address1")
    _fill_field(p,    sels["address2"], data.address2, "address2")
    _fill_field(p,    sels["city"],     data.city,     "city")
    _select_option(p, sels["state"],    data.state,    "state/province")
    _fill_field(p,    sels["zip"],      data.zip,      "zip")
    _fill_field(p,    sels["phone"],    data.phone,    "phone")

    # ── Legacy: continue to shipping ──────────────────────────────────────
    if legacy:
        try:
            p.locator("#continue_button, button:has-text('Continue to shipping')").first.click()
            p.wait_for_load_state("domcontentloaded")
            p.wait_for_timeout(2000)
        except Exception:
            pass

    # ── Shipping method ────────────────────────────────────────────────────
    try:
        p.wait_for_selector(sels["shipping_method"], state="visible", timeout=15_000)
        p.locator(sels["shipping_method"]).first.check()
        print("[shopify.py] Shipping method selected")
        p.wait_for_timeout(500)
    except Exception:
        print("[shopify.py] ⚠ Shipping method not found — may auto-select")

    # ── Legacy: continue to payment ───────────────────────────────────────
    if legacy:
        try:
            p.locator("button:has-text('Continue to payment')").first.click()
            p.wait_for_load_state("domcontentloaded")
            p.wait_for_timeout(2000)
        except Exception:
            pass

    # ── Payment card ──────────────────────────────────────────────────────
    # Card fields may be inside iframes — _fill_field handles both cases.
    p.wait_for_timeout(1500)  # payment section animation
    _fill_field(p, sels["card_number"], data.card_number, "card_number")
    _fill_field(p, sels["card_name"],   data.card_name,   "card_name")
    _fill_field(p, sels["card_expiry"], data.card_expiry, "card_expiry")
    _fill_field(p, sels["card_cvv"],    data.card_cvv,    "card_cvv")

    # ── Billing address ───────────────────────────────────────────────────
    if data.billing_same_as_shipping:
        try:
            chk = p.locator(sels["billing_same"]).first
            if chk.is_visible():
                chk.check()
                print("[shopify.py] Billing = same as shipping ✓")
        except Exception:
            pass  # Already checked by default on most themes

    _save_debug_artifacts(p, label="checkout/pre_pay")


def _submit_checkout(p: Page, sels: dict, timeout: int = 45_000) -> None:
    """
    Clicks the Pay / Complete Order button and waits for the thank-you page.
    Raises RuntimeError with actionable debug info if confirmation is not found.
    """
    pay_btn = p.locator(sels["pay_button"]).first
    pay_btn.wait_for(state="visible", timeout=10_000)
    pay_btn.click()
    print("[shopify.py] Pay button clicked — waiting for order confirmation…")

    try:
        p.wait_for_selector(sels["thank_you"], timeout=timeout)
        _save_debug_artifacts(p, label="checkout/confirmed")
        print(f"[shopify.py] ✅ Order confirmed. URL: {p.url}")
    except Exception:
        _save_debug_artifacts(p, label="checkout/pay_failed")
        raise RuntimeError(
            f"\nOrder confirmation not found after clicking Pay.\n"
            f"Current URL: {p.url}\n"
            "Check reports/checkout/pay_failed.png\n\n"
            "Common causes:\n"
            "  • Payment declined  → use CHECKOUT_CARD_NUMBER=1 (Bogus Gateway)\n"
            "  • Address rejected  → check CHECKOUT_ZIP / CHECKOUT_STATE in .env\n"
            "  • Session expired   → run with PLAYWRIGHT_HEADLESS=false\n"
            "  • Wrong checkout    → set SHOPIFY_LEGACY_CHECKOUT=true if on 3-page\n"
        )


# ── _auth_state ───────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def _auth_state(browser_context: BrowserContext, base_url: str) -> dict:
    """
    Performs login ONCE per session using fetch()-based POST (hCaptcha-safe).
    Caches browser storage state for reuse by all authenticated fixtures.
    """
    email    = os.environ.get("SHOPIFY_ADMIN_EMAIL", "")
    password = os.environ.get("SHOPIFY_ADMIN_PASSWORD", "")

    if not email or not password:
        pytest.skip("SHOPIFY_ADMIN_EMAIL / SHOPIFY_ADMIN_PASSWORD not set.")

    p = browser_context.new_page()
    try:
        p.goto(f"{base_url}/account/login", timeout=90_000, wait_until="domcontentloaded")
        p.wait_for_timeout(3000)
        _save_debug_artifacts(p, label="pre_login")

        # Dismiss overlays
        try:
            p.locator(
                ".cookie-accept, .modal-close, [data-dismiss='modal'], "
                "[aria-label='Close'], button:has-text('Accept'), "
                "button:has-text('Accept All'), button:has-text('I Accept')"
            ).first.click(timeout=3000)
            p.wait_for_timeout(500)
        except Exception:
            pass

        # Bot-block guard — Brooklyn theme uses #CustomerEmail (PascalCase)
        try:
            p.wait_for_selector(_SEL_EMAIL, state="visible", timeout=20_000)
        except Exception:
            _save_debug_artifacts(p, label="blocked")
            raise RuntimeError(
                f"\nLogin form not found at {p.url}\n"
                "Store is likely blocking headless Chromium.\n"
                "Fix: set PLAYWRIGHT_HEADLESS=false in .env\n"
                "See reports/debug_blocked.png\n"
            )

        # fetch() POST — bypasses hCaptcha submit event listener
        result = _fetch_login(p, email, password)
        print(f"[shopify.py] fetch login → status={result.get('status')} url={result.get('finalUrl')}")

        # Verify session by navigating to /account
        p.goto(f"{base_url}/account", wait_until="domcontentloaded", timeout=30_000)
        p.wait_for_timeout(2000)

        if "/account/login" in p.url:
            _save_debug_artifacts(p, label="login_failed")
            raise RuntimeError(
                "\nStill on login page after fetch POST.\n"
                "Check SHOPIFY_ADMIN_EMAIL / SHOPIFY_ADMIN_PASSWORD in .env\n"
                "See reports/debug_login_failed.png\n"
            )

        state = browser_context.storage_state()
        print(f"[shopify.py] Login successful → {p.url}")

    except Exception:
        _save_debug_artifacts(p, label="login_error")
        raise
    finally:
        p.close()

    return state


# ── authenticated_page ────────────────────────────────────────────────────────

@pytest.fixture()
def authenticated_page(browser_context: BrowserContext, _auth_state: dict) -> Page:
    """Page authenticated as the store customer. No re-login per test."""
    browser_context.add_cookies(_auth_state.get("cookies", []))
    p = browser_context.new_page()
    yield p
    p.close()


# ── guest_checkout_page ───────────────────────────────────────────────────────

@pytest.fixture()
def guest_checkout_page(
    browser_context: BrowserContext,
    base_url: str,
    checkout_data: CheckoutData,
) -> Page:
    """
    Completes a full GUEST checkout end-to-end and yields the thank-you Page.

    Flow:
      1. Fresh page with no auth cookies
      2. Add first product to cart via AJAX API (no UI fragility)
      3. /cart → Checkout button → checkout.shopify.com
      4. Fill: email, shipping address, shipping method, payment card
      5. Click Pay → wait for thank-you page

    Usage in tests:
        def test_guest_order_confirmed(guest_checkout_page):
            assert guest_checkout_page.locator(".os-header__heading").is_visible()

        def test_guest_order_number(guest_checkout_page, checkout_data):
            # Order number present on confirmation page
            assert guest_checkout_page.locator(".os-order-number").is_visible()

        def test_guest_address_shown(guest_checkout_page, checkout_data):
            assert checkout_data.city in guest_checkout_page.content()
    """
    sels = _CHECKOUT_LEGACY if os.environ.get("SHOPIFY_LEGACY_CHECKOUT", "").lower() == "true" else _CHECKOUT
    p    = browser_context.new_page()

    try:
        # Clear any leftover session so this is a true guest flow
        p.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=30_000)
        p.evaluate("() => { try { localStorage.clear(); sessionStorage.clear(); } catch(e) {} }")

        _add_first_product_to_cart(p, base_url)
        _proceed_to_checkout(p, base_url)
        _save_debug_artifacts(p, label="checkout/guest_landed")

        _fill_checkout_form(p, checkout_data, sels, guest=True)
        _submit_checkout(p, sels)

    except Exception:
        _save_debug_artifacts(p, label="checkout/guest_error")
        p.close()
        raise

    yield p
    p.close()


# ── auth_checkout_page ────────────────────────────────────────────────────────

@pytest.fixture()
def auth_checkout_page(
    browser_context: BrowserContext,
    base_url: str,
    checkout_data: CheckoutData,
    _auth_state: dict,
) -> Page:
    """
    Completes a full LOGGED-IN customer checkout end-to-end and yields the
    thank-you Page.

    Differences from guest_checkout_page:
      - Session cookies restored before navigation
      - Email field skipped (Shopify pre-fills it for logged-in customers)
      - Shipping address may be pre-filled if customer has a saved address

    Flow:
      1. Restore authenticated session cookies
      2. Add first product to cart via AJAX API
      3. /cart → Checkout button → checkout.shopify.com
      4. Fill shipping address (if not pre-filled), shipping method, payment card
      5. Click Pay → wait for thank-you page

    Usage in tests:
        def test_auth_order_confirmed(auth_checkout_page):
            assert auth_checkout_page.locator(".os-header__heading").is_visible()

        def test_order_appears_in_account(auth_checkout_page, authenticated_page, base_url):
            authenticated_page.goto(f"{base_url}/account/orders")
            assert authenticated_page.locator(".order").first.is_visible()
    """
    sels = _CHECKOUT_LEGACY if os.environ.get("SHOPIFY_LEGACY_CHECKOUT", "").lower() == "true" else _CHECKOUT

    browser_context.add_cookies(_auth_state.get("cookies", []))
    p = browser_context.new_page()

    try:
        # Verify session is still live
        p.goto(f"{base_url}/account", wait_until="domcontentloaded", timeout=30_000)
        if "/account/login" in p.url:
            raise RuntimeError(
                "Session expired before auth_checkout_page fixture ran.\n"
                "Increase PLAYWRIGHT_TIMEOUT or run tests faster."
            )

        _add_first_product_to_cart(p, base_url)
        _proceed_to_checkout(p, base_url)
        _save_debug_artifacts(p, label="checkout/auth_landed")

        # guest=False → skip email field (Shopify pre-fills for logged-in)
        _fill_checkout_form(p, checkout_data, sels, guest=False)
        _submit_checkout(p, sels)

    except Exception:
        _save_debug_artifacts(p, label="checkout/auth_error")
        p.close()
        raise

    yield p
    p.close()


# ── Public helper — login_with_credentials ────────────────────────────────────

def login_with_credentials(p: Page, base_url: str, email: str, password: str) -> dict:
    """
    Reusable helper for tests that exercise the login flow directly
    (e.g. invalid credentials, error message assertions).

    Uses fetch() — safe against hCaptcha.
    Returns: { ok: bool, status: int, finalUrl: str }

    After calling this, navigate explicitly to assert on the result —
    fetch() does not trigger Playwright navigation events.

    Example:
        def test_invalid_password(page, base_url):
            result = login_with_credentials(page, base_url, "x@x.com", "wrong")
            page.goto(f"{base_url}/account/login", wait_until="domcontentloaded")
            assert page.locator(".errors, .notice, [data-error]").is_visible()
    """
    p.goto(f"{base_url}/account/login", wait_until="domcontentloaded", timeout=30_000)
    p.wait_for_selector(_SEL_EMAIL, state="visible", timeout=15_000)
    return _fetch_login(p, email, password)
