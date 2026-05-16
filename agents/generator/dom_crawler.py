"""
dom_crawler.py — DOM-aware selector extractor for the Generator Agent.

Crawls a live Shopify page with Playwright (headless) and returns a
structured list of interactive elements with their best selectors.

The GeneratorAgent inserts this snapshot into the LLM prompt so the
model uses ONLY real selectors — never invented ones.

Rule enforced here
------------------
  ❌ Do NOT invent selectors
  ✅ ONLY use selectors extracted from the live DOM
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class DOMElement:
    """A single interactive element found on the page."""
    tag:        str
    role:       Optional[str]       = None   # ARIA role
    name:       Optional[str]       = None   # Accessible name (label / aria-label / text)
    label:      Optional[str]       = None   # Associated <label> text
    placeholder: Optional[str]     = None
    test_id:    Optional[str]       = None   # data-testid / data-test / data-cy
    id:         Optional[str]       = None
    classes:    list[str]           = field(default_factory=list)
    attributes: dict[str, str]      = field(default_factory=dict)
    text:       Optional[str]       = None   # Visible inner text (truncated)
    disabled:   bool                = False

    # Best Playwright selector to use — filled in by _rank_selector()
    playwright_selector: str        = ""

    def to_prompt_line(self) -> str:
        """Single-line description injected into the LLM prompt."""
        parts = [f"<{self.tag}>"]
        if self.role:
            parts.append(f"role={self.role!r}")
        if self.name:
            parts.append(f"name={self.name!r}")
        if self.label:
            parts.append(f"label={self.label!r}")
        if self.placeholder:
            parts.append(f"placeholder={self.placeholder!r}")
        if self.test_id:
            parts.append(f"data-testid={self.test_id!r}")
        if self.id:
            parts.append(f"id={self.id!r}")
        if self.text:
            parts.append(f"text={self.text!r}")
        if self.disabled:
            parts.append("[disabled]")
        parts.append(f"→ {self.playwright_selector}")
        return "  " + "  ".join(parts)


@dataclass
class DOMSnapshot:
    """Full snapshot of a single page's interactive elements."""
    url:      str
    elements: list[DOMElement] = field(default_factory=list)
    error:    Optional[str]    = None

    def to_prompt_block(self) -> str:
        """
        Renders the snapshot as a prompt section the LLM can read.
        The generator injects this verbatim into build_scenario_prompt().
        """
        if self.error:
            return f"## DOM Snapshot — {self.url}\n⚠️  Crawl failed: {self.error}\n"

        lines = [
            f"## DOM Snapshot — {self.url}",
            f"({len(self.elements)} interactive elements found)",
            "",
            "STRICT RULE: Only use selectors from this list. Do NOT invent any.",
            "",
        ]
        for el in self.elements:
            lines.append(el.to_prompt_line())
        lines.append("")
        return "\n".join(lines)


# ── JS snippet injected into the page ────────────────────────────────────────

_EXTRACT_JS = """
() => {
    const TAGS = ['a','button','input','select','textarea',
                  'form','[role]','[data-testid]','[data-test]',
                  '[data-cy]','[data-cart]','[data-cart-count]',
                  '[data-cart-drawer]','[id*=cart]','[id*=checkout]'];

    const seen = new Set();
    const results = [];

    document.querySelectorAll(TAGS.join(',')).forEach(el => {
        if (seen.has(el)) return;
        seen.add(el);

        // skip invisible elements
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') return;
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 && rect.height === 0) return;

        const tag         = el.tagName.toLowerCase();
        const role        = el.getAttribute('role')
                         || el.getAttribute('aria-role')
                         || null;
        const ariaLabel   = el.getAttribute('aria-label') || null;
        const placeholder = el.getAttribute('placeholder') || null;
        const testId      = el.getAttribute('data-testid')
                         || el.getAttribute('data-test')
                         || el.getAttribute('data-cy')
                         || null;
        const id          = el.id || null;
        const disabled    = el.disabled || el.getAttribute('aria-disabled') === 'true';

        // accessible name: aria-label > title > text content (trimmed)
        const rawText  = (el.innerText || el.textContent || '').trim();
        const text     = rawText.length > 80 ? rawText.slice(0, 80) + '…' : rawText;

        // find associated label
        let label = null;
        if (id) {
            const lbl = document.querySelector(`label[for="${id}"]`);
            if (lbl) label = (lbl.innerText || lbl.textContent || '').trim();
        }

        // collect data-* attributes relevant to Shopify
        const attrs = {};
        for (const attr of el.attributes) {
            if (attr.name.startsWith('data-') || attr.name === 'name' || attr.name === 'type') {
                attrs[attr.name] = attr.value;
            }
        }

        const classes = Array.from(el.classList).slice(0, 5);

        results.push({
            tag, role, ariaLabel, placeholder, testId, id,
            disabled, text, label, classes, attrs
        });
    });

    return results;
}
"""


# ── Selector ranking ──────────────────────────────────────────────────────────

def _rank_selector(el: DOMElement) -> str:
    """
    Returns the best Playwright selector for this element following the
    project's priority order:
      1. get_by_role  (if role + name available)
      2. get_by_label (for inputs with a label)
      3. get_by_placeholder
      4. get_by_text  (for links / buttons with stable text)
      5. locator("[data-testid=...]")
      6. locator("#id")
      7. locator(".class")  — last resort, fragile
    """
    tag  = el.tag
    name = el.name or el.text

    # 1. Role + accessible name
    if el.role and name:
        safe_name = name.replace('"', '\\"')
        return f'page.get_by_role("{el.role}", name="{safe_name}")'

    # Infer implicit roles
    if tag == "button" and name:
        safe_name = name.replace('"', '\\"')
        return f'page.get_by_role("button", name="{safe_name}")'

    if tag == "a" and name:
        safe_name = name.replace('"', '\\"')
        return f'page.get_by_role("link", name="{safe_name}")'

    # 2. Label (inputs)
    if el.label:
        safe_label = el.label.replace('"', '\\"')
        return f'page.get_by_label("{safe_label}")'

    # 3. Placeholder (inputs)
    if el.placeholder:
        safe_ph = el.placeholder.replace('"', '\\"')
        return f'page.get_by_placeholder("{safe_ph}")'

    # 4. Visible text (non-empty, not too long)
    if el.text and len(el.text) < 50 and tag in ("a", "button", "span", "h1", "h2", "h3"):
        safe_text = el.text.replace('"', '\\"')
        return f'page.get_by_text("{safe_text}")'

    # 5. data-testid
    if el.test_id:
        return f'page.locator("[data-testid=\\"{el.test_id}\\"]")'

    # 6. id
    if el.id:
        return f'page.locator("#{el.id}")'

    # 7. Shopify data-* attributes
    for attr_name, attr_val in el.attributes.items():
        if attr_name.startswith("data-"):
            return f'page.locator("[{attr_name}=\\"{attr_val}\\"]")'

    # 8. class fallback
    if el.classes:
        cls = ".".join(el.classes[:2])
        return f'page.locator(".{cls}")'

    return f'page.locator("{tag}")'


# ── Public crawler ────────────────────────────────────────────────────────────

class DOMCrawler:
    """
    Visits one or more URLs with a headless Playwright browser and
    returns DOMSnapshot objects for each page.

    Usage
    -----
    crawler  = DOMCrawler(base_url="https://mystore.myshopify.com")
    snapshot = crawler.crawl("/products/my-product")
    print(snapshot.to_prompt_block())
    """

    def __init__(
        self,
        base_url: str = "",
        headless: bool = True,
        timeout_ms: int = 15_000,
    ):
        self.base_url   = base_url.rstrip("/") or os.environ.get("SHOPIFY_BASE_URL", "").rstrip("/")
        self.headless   = headless
        self.timeout_ms = timeout_ms

    def crawl(self, path: str) -> DOMSnapshot:
        """
        Crawl a single relative path (e.g. "/products") and return a snapshot.
        Falls back to an error snapshot if Playwright is unavailable or the
        page cannot be reached (so the generator can still run, just without
        DOM context).
        """
        url = f"{self.base_url}{path}" if path.startswith("/") else path
        logger.info("[DOMCrawler] Crawling %s …", url)

        try:
            from playwright.sync_api import sync_playwright  # lazy import

            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=self.headless)
                context = browser.new_context(
                    viewport={"width": 1440, "height": 900},
                    locale="en-US",
                )
                context.set_default_timeout(self.timeout_ms)
                page = context.new_page()

                try:
                    page.goto(url)
                    page.wait_for_load_state("domcontentloaded")
                    page.wait_for_timeout(1500)   # let JS hydrate

                    raw_elements: list[dict] = page.evaluate(_EXTRACT_JS)
                    elements = self._parse_elements(raw_elements)

                    logger.info("[DOMCrawler]   ✓ %d elements on %s", len(elements), url)
                    return DOMSnapshot(url=url, elements=elements)

                except Exception as exc:
                    logger.warning("[DOMCrawler] Page error on %s: %s", url, exc)
                    return DOMSnapshot(url=url, error=str(exc))

                finally:
                    page.close()
                    context.close()
                    browser.close()

        except ImportError:
            msg = "playwright not installed — DOM crawling skipped"
            logger.warning("[DOMCrawler] %s", msg)
            return DOMSnapshot(url=url, error=msg)

        except Exception as exc:
            logger.warning("[DOMCrawler] Unexpected error: %s", exc)
            return DOMSnapshot(url=url, error=str(exc))

    def crawl_scenario_urls(self, page_urls: list[str]) -> dict[str, DOMSnapshot]:
        """
        Crawl multiple paths and return {path: DOMSnapshot}.
        Deduplicates URLs automatically.
        """
        results: dict[str, DOMSnapshot] = {}
        for url in dict.fromkeys(page_urls):   # preserves order, deduplicates
            if url:
                results[url] = self.crawl(url)
        return results

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_elements(self, raw: list[dict]) -> list[DOMElement]:
        elements = []
        for item in raw:
            el = DOMElement(
                tag         = item.get("tag", "div"),
                role        = item.get("role") or None,
                name        = item.get("ariaLabel") or None,
                label       = item.get("label") or None,
                placeholder = item.get("placeholder") or None,
                test_id     = item.get("testId") or None,
                id          = item.get("id") or None,
                classes     = item.get("classes", []),
                attributes  = item.get("attrs", {}),
                text        = item.get("text") or None,
                disabled    = bool(item.get("disabled", False)),
            )
            el.playwright_selector = _rank_selector(el)
            elements.append(el)
        return elements
