"""
agents/healer/healer_agent.py
HealerAgent — LangGraph pipeline that detects broken Playwright selectors
from pytest failure logs and auto-heals them using a cascading strategy.

Healing strategy cascade (highest → lowest confidence):
  1. HISTORICAL     — last known-good selector from MySQL
  2. ACCESSIBILITY  — re-derive via ARIA role + name from live DOM
  3. DOM_SIMILARITY — BeautifulSoup tree-edit distance on DOM snapshot
  4. VISUAL         — screenshot SSIM + elementFromPoint
  5. AI_SUGGESTION  — LLM (Ollama qwen3_sft_playwright_gguf) proposes selector
  6. FAILED         — give up, flag for manual review

After healing, each fixed selector is:
  - Written back into the test .py file (in-place patch)
  - Saved to MySQL via LocatorHistoryDB
  - Reported in a HealerReport (JSON + Markdown)
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import List, Optional, TypedDict

from langchain_ollama import ChatOllama
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, StateGraph

from .models import (
    FailedLocator, HealResult, HealerReport, HealStrategy, LocatorRecord,
)
from .locator_history import LocatorHistoryDB
from .dom_similarity import find_similar_element
from .visual_matcher import compare_screenshots, take_screenshot, find_element_near_region

logger = logging.getLogger(__name__)

# ── LLM system prompt ─────────────────────────────────────────────────────────

_HEALER_SYSTEM = """\
You are a Playwright selector repair expert for Shopify stores.

Given:
- A broken CSS/role/text selector that no longer finds its element
- A DOM snapshot of the current page HTML

Your task: propose ONE new Playwright selector that will find the same
logical element. Use this priority order:
  1. page.get_by_role(role, name="...")
  2. page.get_by_label("...")
  3. page.locator("[data-testid='...']")
  4. page.get_by_text("...", exact=True)
  5. page.locator("css selector")

Return ONLY a JSON object — no explanation, no markdown:
{"selector": "your_selector_here", "strategy": "accessibility|text_match|dom_similarity|ai_suggestion"}
"""


# ── LangGraph state ───────────────────────────────────────────────────────────

class HealerState(TypedDict):
    failed_locators: List[FailedLocator]
    current_idx:     int
    results:         List[HealResult]
    db:              LocatorHistoryDB
    llm:             ChatOllama
    page:            Optional[object]   # Live Playwright page (optional)
    similarity_threshold: float
    report:          Optional[HealerReport]


# ── Node implementations ──────────────────────────────────────────────────────

class _Nodes:

    # ── Strategy 1: Historical ────────────────────────────────────────────
    def try_historical(self, state: HealerState) -> HealerState:
        fl   = state["failed_locators"][state["current_idx"]]
        db   = state["db"]
        rec  = db.get_last_working(fl.test_file, fl.test_name, fl.element_key)

        if rec and rec.selector != fl.broken_selector:
            logger.info("[Healer] ✓ HISTORICAL  %s::%s → %s",
                        fl.test_name, fl.element_key, rec.selector)
            state["results"].append(HealResult(
                failed_locator=fl,
                healed_selector=rec.selector,
                strategy_used=HealStrategy.HISTORICAL,
                confidence=0.90,
                notes=f"Restored from history record {rec.record_id}",
            ))
        else:
            state["results"].append(HealResult(failed_locator=fl))  # placeholder

        return state

    # ── Strategy 2: Accessibility roles ──────────────────────────────────
    def try_accessibility(self, state: HealerState) -> HealerState:
        result = state["results"][-1]
        if result.strategy_used != HealStrategy.FAILED:
            return state  # already healed

        fl   = state["failed_locators"][state["current_idx"]]
        snap = fl.dom_snapshot or ""
        if not snap:
            return state

        from bs4 import BeautifulSoup
        soup = BeautifulSoup(snap, "html.parser")

        # Derive element key hints from selector / element_key name
        hint = re.sub(r"[_\-]", " ", fl.element_key).lower()
        words = hint.split()

        for tag in soup.find_all(attrs={"role": True}):
            text = tag.get_text(strip=True).lower()
            label = (tag.get("aria-label") or "").lower()
            if any(w in text or w in label for w in words):
                role = tag["role"]
                name = tag.get("aria-label") or tag.get_text(strip=True)[:60]
                selector = f"role={role}[name='{name}']"
                logger.info("[Healer] ✓ ACCESSIBILITY  %s::%s → %s",
                            fl.test_name, fl.element_key, selector)
                state["results"][-1] = HealResult(
                    failed_locator=fl,
                    healed_selector=selector,
                    strategy_used=HealStrategy.ACCESSIBILITY,
                    confidence=0.85,
                )
                return state

        return state

    # ── Strategy 3: DOM similarity ────────────────────────────────────────
    def try_dom_similarity(self, state: HealerState) -> HealerState:
        result = state["results"][-1]
        if result.strategy_used != HealStrategy.FAILED:
            return state

        fl   = state["failed_locators"][state["current_idx"]]
        snap = fl.dom_snapshot or ""
        if not snap:
            return state

        selector = find_similar_element(
            fl.broken_selector, snap,
            threshold=state["similarity_threshold"],
        )
        if selector:
            logger.info("[Healer] ✓ DOM_SIMILARITY  %s::%s → %s",
                        fl.test_name, fl.element_key, selector)
            state["results"][-1] = HealResult(
                failed_locator=fl,
                healed_selector=selector,
                strategy_used=HealStrategy.DOM_SIMILARITY,
                confidence=0.70,
            )
        return state

    # ── Strategy 4: Visual matching ───────────────────────────────────────
    def try_visual(self, state: HealerState) -> HealerState:
        result = state["results"][-1]
        if result.strategy_used != HealStrategy.FAILED:
            return state

        page = state.get("page")
        fl   = state["failed_locators"][state["current_idx"]]
        db   = state["db"]

        if page is None:
            return state  # no live page available

        try:
            reference = db.get_last_screenshot(fl.test_file, fl.test_name)
            if reference is None:
                return state

            current = take_screenshot(page)
            score, regions = compare_screenshots(reference, current)

            if score > 0.95 or not regions:
                return state  # pages look the same — visual not helpful

            snap = fl.dom_snapshot or page.content()
            for region in regions[:3]:
                sel = find_element_near_region(page, region, snap)
                if sel:
                    logger.info("[Healer] ✓ VISUAL  %s::%s → %s",
                                fl.test_name, fl.element_key, sel)
                    state["results"][-1] = HealResult(
                        failed_locator=fl,
                        healed_selector=sel,
                        strategy_used=HealStrategy.VISUAL,
                        confidence=round(score, 2),
                        notes=f"SSIM={score:.2f}, region={region}",
                    )
                    return state
        except Exception as exc:
            logger.debug("[Healer] Visual matching failed: %s", exc)

        return state

    # ── Strategy 5: AI suggestion ─────────────────────────────────────────
    def try_ai(self, state: HealerState) -> HealerState:
        result = state["results"][-1]
        if result.strategy_used != HealStrategy.FAILED:
            return state

        fl  = state["failed_locators"][state["current_idx"]]
        llm = state["llm"]

        prompt = (
            f"Broken selector: {fl.broken_selector}\n"
            f"Element logical name: {fl.element_key}\n"
            f"Error: {fl.error_message}\n"
            f"Page URL: {fl.page_url or 'unknown'}\n\n"
            f"DOM snapshot (truncated to 8000 chars):\n"
            f"{(fl.dom_snapshot or '')[:8000]}"
        )
        try:
            response = llm.invoke([
                SystemMessage(content=_HEALER_SYSTEM),
                HumanMessage(content=prompt),
            ])
            raw = response.content.strip()
            if raw.startswith("```"):
                raw = "\n".join(raw.split("\n")[1:]).rstrip("`").strip()
            data = json.loads(raw)
            selector = data.get("selector", "").strip()
            if selector:
                logger.info("[Healer] ✓ AI_SUGGESTION  %s::%s → %s",
                            fl.test_name, fl.element_key, selector)
                state["results"][-1] = HealResult(
                    failed_locator=fl,
                    healed_selector=selector,
                    strategy_used=HealStrategy.AI_SUGGESTION,
                    confidence=0.60,
                )
        except Exception as exc:
            logger.warning("[Healer] AI suggestion failed: %s", exc)

        return state

    # ── Persist result + patch test file ─────────────────────────────────
    def persist_result(self, state: HealerState) -> HealerState:
        result = state["results"][-1]
        fl     = result.failed_locator
        db     = state["db"]

        if result.healed_selector:
            # Save to MySQL
            rec = LocatorRecord(
                test_file=fl.test_file,
                test_name=fl.test_name,
                element_key=fl.element_key,
                selector=result.healed_selector,
                strategy=result.strategy_used,
                success=True,
                page_url=fl.page_url,
            )
            db.save(rec)

            # Patch the test file in-place
            _patch_test_file(
                fl.test_file, fl.broken_selector, result.healed_selector
            )
            logger.info("[Healer] Patched %s", fl.test_file)
        else:
            logger.warning("[Healer] ✗ FAILED  %s::%s — manual review needed",
                           fl.test_name, fl.element_key)

        return state

    # ── Advance to next locator ───────────────────────────────────────────
    def advance(self, state: HealerState) -> HealerState:
        state["current_idx"] += 1
        return state

    # ── Build final report ────────────────────────────────────────────────
    def build_report(self, state: HealerState) -> HealerState:
        report = HealerReport()
        for r in state["results"]:
            report.add(r)
        state["report"] = report
        logger.info("\n%s", report.summary())
        return state

    # ── Routing ───────────────────────────────────────────────────────────
    def more_locators(self, state: HealerState) -> str:
        if state["current_idx"] < len(state["failed_locators"]):
            return "heal_next"
        return "report"


# ── Test-file in-place patcher ────────────────────────────────────────────────

def _patch_test_file(test_file: str, old_selector: str, new_selector: str) -> None:
    """Replace broken_selector with healed_selector inside a .py file."""
    path = Path(test_file)
    if not path.exists():
        logger.warning("[Healer] Test file not found: %s", test_file)
        return
    source = path.read_text(encoding="utf-8")
    # Escape special regex chars in selector
    escaped = re.escape(old_selector)
    patched = re.sub(escaped, new_selector.replace("\\", "\\\\"), source)
    if patched != source:
        path.write_text(patched, encoding="utf-8")


# ── Failure log parser ────────────────────────────────────────────────────────

# def parse_pytest_failures(log_text: str) -> List[FailedLocator]:
#     """
#     Parse raw pytest -v output and extract FailedLocator objects.

#     Looks for patterns like:
#       FAILED tests/generated/test_cart.py::test_add_to_cart - TimeoutError: ...
#       page.locator("button.add-to-cart").click()
#     """
#     failed: List[FailedLocator] = []
#     # Match FAILED lines
#     for m in re.finditer(
#         r"FAILED\s+([\w/\\. -]+\.py)::([\w_]+)\s*[-–]\s*(.+)", log_text
#     ):
#         test_file = m.group(1).strip()
#         test_name = m.group(2).strip()
#         error_msg = m.group(3).strip()

#         # Try to extract the broken selector from the error context
#         selector_match = re.search(
#             r'page\.(?:locator|get_by_\w+)\(["\']([^"\']+)["\']',
#             log_text[m.start():m.start() + 2000]
#         )
#         selector = selector_match.group(1) if selector_match else "unknown"
#         element_key = re.sub(r"[^a-z0-9]", "_", selector.lower())[:60]

#         failed.append(FailedLocator(
#             test_file=test_file,
#             test_name=test_name,
#             element_key=element_key,
#             broken_selector=selector,
#             error_message=error_msg,
#         ))
#     return failed

def parse_pytest_failures(log_text: str) -> List[FailedLocator]:
    failed = []

    # Match BOTH ERROR and FAILED test headers
    test_blocks = re.finditer(
        r"(FAILED|ERROR)\s+([\w/\\. -]+\.py)::([\w_]+).*?\n(.*?)(?=\n[A-Z]|\Z)",
        log_text,
        re.DOTALL
    )

    for m in test_blocks:
        status = m.group(1)
        test_file = m.group(2).strip()
        test_name = m.group(3).strip()
        block = m.group(4)

        # extract selector anywhere in block
        selector_match = re.search(
            r"(locator|get_by_\w+)\([\"']([^\"']+)[\"']",
            block
        )

        selector = selector_match.group(2) if selector_match else "unknown"

        failed.append(FailedLocator(
            test_file=test_file,
            test_name=test_name,
            element_key=re.sub(r"[^a-z0-9]", "_", selector.lower()),
            broken_selector=selector,
            error_message=block[:500],
        ))

    return failed


# ── Public HealerAgent class ──────────────────────────────────────────────────

class HealerAgent:
    """
    Detects broken Playwright selectors from pytest failure logs and
    auto-heals them using a 5-strategy cascade backed by MySQL.

    Usage
    -----
    agent = HealerAgent()

    # From pytest log file
    report = agent.heal_from_log("pytest_output.log")

    # From pre-parsed list
    report = agent.heal(failed_locators)
    """

    def __init__(
        self,
        model:       str   = "qwen3_sft_playwright_gguf",
        ollama_base_url: str = "http://localhost:11434",
        mysql_host:  str   = "localhost",
        mysql_port:  int   = 3306,
        mysql_user:  str   = "root",
        mysql_password: str = "1234",
        mysql_database: str = "shopify_healer",
        similarity_threshold: float = 0.55,
        reports_dir: str   = "reports/healer",
    ):
        self.llm = ChatOllama(
            model=model,
            temperature=0.1,
            base_url=ollama_base_url,
        )
        self.db = LocatorHistoryDB(
            host=mysql_host, port=mysql_port,
            user=mysql_user, password=mysql_password,
            database=mysql_database,
        )
        self.similarity_threshold = similarity_threshold
        self.reports_dir = Path(reports_dir)
        self._nodes = _Nodes()
        self._graph = self._build_graph()

    def _build_graph(self):
        g = StateGraph(HealerState)

        g.add_node("try_historical",    self._nodes.try_historical)
        g.add_node("try_accessibility", self._nodes.try_accessibility)
        g.add_node("try_dom",           self._nodes.try_dom_similarity)
        g.add_node("try_visual",        self._nodes.try_visual)
        g.add_node("try_ai",            self._nodes.try_ai)
        g.add_node("persist",           self._nodes.persist_result)
        g.add_node("advance",           self._nodes.advance)
        g.add_node("build_report",      self._nodes.build_report)

        g.set_entry_point("try_historical")

        # Cascade through strategies in order
        g.add_edge("try_historical",    "try_accessibility")
        g.add_edge("try_accessibility", "try_dom")
        g.add_edge("try_dom",           "try_visual")
        g.add_edge("try_visual",        "try_ai")
        g.add_edge("try_ai",            "persist")
        g.add_edge("persist",           "advance")

        g.add_conditional_edges(
            "advance",
            self._nodes.more_locators,
            {"heal_next": "try_historical", "report": "build_report"},
        )

        g.add_edge("build_report", END)
        return g.compile()

    def heal(
        self,
        failed_locators: List[FailedLocator],
        page=None,
    ) -> HealerReport:
        """
        Heal a list of FailedLocator objects.

        Parameters
        ----------
        failed_locators : list[FailedLocator]
        page : Playwright Page, optional
            A live page object for visual matching. Can be None.

        Returns
        -------
        HealerReport
        """
        if not failed_locators:
            logger.info("[Healer] No failed locators to heal.")
            return HealerReport()

        initial: HealerState = {
            "failed_locators": failed_locators,
            "current_idx":     0,
            "results":         [],
            "db":              self.db,
            "llm":             self.llm,
            "page":            page,
            "similarity_threshold": self.similarity_threshold,
            "report":          None,
        }

        logger.info("[Healer] Starting — %d broken locator(s)", len(failed_locators))
        final  = self._graph.invoke(initial)
        report = final["report"] or HealerReport()

        self._save_report(report)
        return report

    def heal_from_log(self, log_path: str, page=None) -> HealerReport:
        """Parse a pytest log file and heal all detected failures."""
        text = Path(log_path).read_text(encoding="utf-8")
        failures = parse_pytest_failures(text)
        logger.info("[Healer] Parsed %d failure(s) from %s", len(failures), log_path)
        return self.heal(failures, page=page)

    def _save_report(self, report: HealerReport) -> None:
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        json_path = self.reports_dir / f"{report.report_id}.json"
        md_path   = self.reports_dir / f"{report.report_id}.md"

        json_path.write_text(
            # report.model_dump_json(indent=2, default=str), encoding="utf-8"
            report.model_dump_json(indent=2), encoding="utf-8"

        )
        md_path.write_text(self._report_to_md(report), encoding="utf-8")
        logger.info("[Healer] Report → %s", json_path)

    @staticmethod
    def _report_to_md(report: HealerReport) -> str:
        pct = (report.healed / report.total * 100) if report.total else 0
        lines = [
            f"# Healer Report",
            f"**ID:** `{report.report_id}`  ",
            f"**Date:** {report.created_at.strftime('%Y-%m-%d %H:%M UTC')}  ",
            f"**Total:** {report.total}  |  "
            f"**Healed:** {report.healed} ({pct:.0f}%)  |  "
            f"**Failed:** {report.failed}\n",
            "| Test | Element | Strategy | Confidence | Selector |",
            "|---|---|---|---|---|",
        ]
        for r in report.results:
            fl  = r.failed_locator
            sel = r.healed_selector or "—"
            icon = "✓" if r.strategy_used != HealStrategy.FAILED else "✗"
            lines.append(
                f"| {fl.test_name} | {fl.element_key} "
                f"| {icon} {r.strategy_used.value} "
                f"| {r.confidence:.0%} | `{sel}` |"
            )
        return "\n".join(lines)
