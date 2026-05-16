"""
agents/healer/visual_matcher.py
Screenshot-based visual matching for the Healer Agent.

How it works
------------
1. Playwright captures a screenshot of the current page.
2. The previous known-good screenshot (stored in MySQL as BLOB) is loaded.
3. OpenCV computes structural similarity (SSIM) between both images.
4. Bounding boxes of changed regions are extracted.
5. The element nearest to a changed region is returned as a healing candidate.
"""

from __future__ import annotations

import io
import logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


def _import_cv():
    try:
        import cv2
        import numpy as np
        return cv2, np
    except ImportError:
        raise ImportError(
            "opencv-python is required for visual matching. "
            "Install it: pip install opencv-python numpy Pillow"
        )


def compare_screenshots(
    reference_bytes: bytes,
    current_bytes: bytes,
) -> Tuple[float, list]:
    """
    Compare two PNG screenshots byte-by-byte using SSIM.

    Returns
    -------
    (similarity_score, changed_regions)
        similarity_score  — float 0.0-1.0 (1.0 = identical)
        changed_regions   — list of (x, y, w, h) bounding boxes
    """
    cv2, np = _import_cv()
    from PIL import Image

    def to_gray(b: bytes):
        img = Image.open(io.BytesIO(b)).convert("RGB")
        arr = np.array(img)
        return cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

    ref_gray = to_gray(reference_bytes)
    cur_gray = to_gray(current_bytes)

    # Resize if dimensions differ (theme update may change viewport)
    if ref_gray.shape != cur_gray.shape:
        cur_gray = cv2.resize(cur_gray, (ref_gray.shape[1], ref_gray.shape[0]))

    try:
        from skimage.metrics import structural_similarity as ssim
        score, diff = ssim(ref_gray, cur_gray, full=True)
    except ImportError:
        # Fallback: pixel-difference ratio
        diff_arr = cv2.absdiff(ref_gray, cur_gray)
        score = 1.0 - (diff_arr.sum() / (255.0 * diff_arr.size))
        diff = diff_arr

    # Find changed regions
    diff_u8 = (diff * 255).astype("uint8") if diff.max() <= 1.0 else diff.astype("uint8")
    _, thresh = cv2.threshold(diff_u8, 30, 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    regions = [cv2.boundingRect(c) for c in contours if cv2.contourArea(c) > 100]

    logger.debug("[VisualMatcher] SSIM=%.3f  changed_regions=%d", score, len(regions))
    return float(score), regions


def take_screenshot(page) -> bytes:
    """Capture a full-page PNG from a Playwright page object."""
    return page.screenshot(full_page=True, type="png")


def find_element_near_region(
    page,
    region: Tuple[int, int, int, int],
    dom_snapshot: str,
) -> Optional[str]:
    """
    Given a changed screen region (x, y, w, h), query the DOM for the
    element whose bounding box overlaps most with that region.

    Returns a Playwright selector string or None.
    """
    x, y, w, h = region
    cx, cy = x + w // 2, y + h // 2

    try:
        # Use Playwright's elementFromPoint to identify the element
        element = page.evaluate(
            f"document.elementFromPoint({cx}, {cy})"
        )
        if not element:
            return None

        # Try to build a stable selector
        selector = page.evaluate("""(el) => {
            if (el.getAttribute('data-testid')) return `[data-testid='${el.getAttribute('data-testid')}']`;
            if (el.getAttribute('aria-label')) return `[aria-label='${el.getAttribute('aria-label')}']`;
            if (el.id) return `#${el.id}`;
            const text = el.innerText?.trim().slice(0, 50);
            if (text) return `text='${text}'`;
            return el.tagName.toLowerCase();
        }""", element)

        return selector
    except Exception as exc:
        logger.debug("[VisualMatcher] elementFromPoint failed: %s", exc)
        return None
