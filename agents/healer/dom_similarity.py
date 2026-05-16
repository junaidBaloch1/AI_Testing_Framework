"""
agents/healer/dom_similarity.py
DOM tree-edit distance scoring to find the best matching element
when a selector breaks after a Shopify theme update.

Strategy
--------
1. Parse the page HTML snapshot into an element list (tag, attrs, text).
2. Score each candidate element against the broken element's profile.
3. Return the best match above the similarity threshold.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Optional
from bs4 import BeautifulSoup, Tag


def _attr_string(tag: Tag) -> str:
    """Flatten a tag's attributes into a single comparable string."""
    parts = []
    for k, v in tag.attrs.items():
        val = " ".join(v) if isinstance(v, list) else str(v)
        parts.append(f"{k}={val}")
    return " ".join(sorted(parts))


def _text(tag: Tag) -> str:
    return tag.get_text(separator=" ", strip=True)[:200]


def _score(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def find_similar_element(
    broken_selector: str,
    dom_snapshot: str,
    threshold: float = 0.55,
) -> Optional[str]:
    """
    Given a broken CSS selector and the page HTML, attempt to find the
    closest matching element and return a new Playwright-compatible selector.

    Parameters
    ----------
    broken_selector : str
        The selector that no longer works.
    dom_snapshot : str
        Full HTML of the page at the time of failure.
    threshold : float
        Minimum similarity score (0–1) to accept a match.

    Returns
    -------
    str | None
        A new selector string, or None if nothing is similar enough.
    """
    soup = BeautifulSoup(dom_snapshot, "html.parser")

    # Build a profile from the broken selector (best-effort heuristic)
    broken_text = re.sub(r"[.#\[\]='\">~+*^$|]", " ", broken_selector)
    broken_text = re.sub(r"\s+", " ", broken_text).strip()

    best_score  = 0.0
    best_element: Optional[Tag] = None

    for tag in soup.find_all(True):
        if tag.name in {"script", "style", "meta", "link", "head"}:
            continue

        candidate = f"{tag.name} {_attr_string(tag)} {_text(tag)}"
        score = _score(broken_text, candidate)

        if score > best_score:
            best_score = score
            best_element = tag

    if best_element is None or best_score < threshold:
        return None

    # Build the best selector we can from the matched element
    return _build_selector(best_element)


def _build_selector(tag: Tag) -> str:
    """Derive a Playwright selector from a BeautifulSoup Tag."""
    # 1. data-testid
    if tag.get("data-testid"):
        return f"[data-testid='{tag['data-testid']}']"
    # 2. aria-label
    if tag.get("aria-label"):
        return f"[aria-label='{tag['aria-label']}']"
    # 3. id
    if tag.get("id"):
        return f"#{tag['id']}"
    # 4. role + text
    role = tag.get("role")
    text = tag.get_text(strip=True)[:60]
    if role and text:
        return f"role={role}[name='{text}']"
    # 5. tag + text
    if text:
        return f"text='{text[:50]}'"
    # 6. tag + class
    classes = tag.get("class", [])
    if classes:
        return f"{tag.name}.{'.'.join(classes[:2])}"
    return tag.name
