"""
GeneratorAgent — LangGraph pipeline that converts a TestPlan produced by
the PlannerAgent into runnable Playwright + Pytest test files.

Pipeline (DOM-aware)
--------------------
  CrawlDOM → GenerateBodies → RenderFiles → ValidateSyntax → PersistFiles
                 ↑ retry on syntax error (up to max_retries) ↓
             RegenerateBodies ←──────────────────────────────┘

CrawlDOM visits every unique page_url in the current TestSuite with a
headless Playwright browser and extracts real selectors.  Those selectors
are injected into every LLM prompt so the model:

  ❌ Never invents selectors
  ✅ Only uses selectors from the live DOM

One output file is created per TestSuite:
  tests/generated/test_<module_name>.py
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, TypedDict

from dotenv import load_dotenv
from jinja2 import BaseLoader, Environment
from langchain_ollama import ChatOllama
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, StateGraph

from agents.planner.models import TestPlan, TestSuite, TestScenario
from .prompts import SYSTEM_PROMPT, build_scenario_prompt, validate_generated_body
from .templates import SUITE_TEMPLATE
from .dom_crawler import DOMCrawler, DOMSnapshot

load_dotenv()

logger = logging.getLogger(__name__)


# ── Jinja2 env ────────────────────────────────────────────────────────────────

def _slugify(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"[^\w\s]", "", value)
    value = re.sub(r"\s+", "_", value)
    value = re.sub(r"_+", "_", value)
    return value.strip("_")


_jinja_env = Environment(loader=BaseLoader(), trim_blocks=True, lstrip_blocks=True)
_jinja_env.filters["slugify"] = _slugify


# ── LangGraph state ───────────────────────────────────────────────────────────

class GeneratorState(TypedDict):
    plan:               TestPlan
    output_dir:         str
    current_suite_idx:  int
    suite_results:      list[dict]
    retry_count:        int
    max_retries:        int
    generated_files:    list[str]
    # DOM snapshots keyed by page path — populated by crawl_dom node
    dom_snapshots:      dict[str, DOMSnapshot]


# ── Node implementations ──────────────────────────────────────────────────────

class _Nodes:

    def __init__(
        self,
        llm: ChatOllama,
        max_retries: int = 2,
        dom_crawler: Optional[DOMCrawler] = None,
    ):
        self.llm         = llm
        self.max_retries = max_retries
        self.crawler     = dom_crawler  # None → DOM crawling disabled

    # ------------------------------------------------------------------
    # Node 0 — Crawl DOM for every unique page_url in this suite
    # ------------------------------------------------------------------
    def crawl_dom(self, state: GeneratorState) -> GeneratorState:
        plan  = state["plan"]
        idx   = state["current_suite_idx"]
        suite = plan.suites[idx]

        if self.crawler is None:
            logger.info("[Generator] DOM crawling disabled — skipping.")
            state.setdefault("dom_snapshots", {})
            return state

        # Collect unique page URLs for this suite
        urls = list(dict.fromkeys(
            sc.page_url for sc in suite.scenarios if sc.page_url
        ))

        if not urls:
            logger.info("[Generator] No page_url in suite '%s' — skipping DOM crawl.", suite.name)
            state.setdefault("dom_snapshots", {})
            return state

        logger.info("[Generator] DOM crawling %d URL(s) for suite '%s'…", len(urls), suite.name)
        snapshots = self.crawler.crawl_scenario_urls(urls)

        existing = state.get("dom_snapshots", {})
        existing.update(snapshots)
        state["dom_snapshots"] = existing
        return state

    # ------------------------------------------------------------------
    # Node 1 — Generate Playwright code bodies (DOM-aware)
    # ------------------------------------------------------------------
    def generate_bodies(self, state: GeneratorState) -> GeneratorState:
        plan      = state["plan"]
        idx       = state["current_suite_idx"]
        suite     = plan.suites[idx]
        snapshots = state.get("dom_snapshots", {})

        logger.info("[Generator] Generating code for suite '%s' (%d scenarios)…",
                    suite.name, len(suite.scenarios))

        enriched_scenarios: list[TestScenario] = []
        for scenario in suite.scenarios:
            sc_json = json.dumps(scenario.model_dump(), indent=2, default=str)

            # Attach DOM snapshot for this scenario's page (if available)
            dom_block = ""
            if scenario.page_url and scenario.page_url in snapshots:
                dom_block = snapshots[scenario.page_url].to_prompt_block()

            messages = [
                SystemMessage(content=SYSTEM_PROMPT),
                HumanMessage(content=build_scenario_prompt(sc_json, dom_block=dom_block)),
            ]
            response = self.llm.invoke(messages)
            body = response.content.strip()

            # Strip accidental markdown fences
            if body.startswith("```"):
                body = "\n".join(body.split("\n")[1:])
            if body.endswith("```"):
                body = "\n".join(body.split("\n")[:-1])

            # Enforce banned-pattern rule
            violations = validate_generated_body(body)
            if violations:
                logger.warning(
                    "[Generator] Banned pattern(s) in '%s': %s — will retry via syntax check.",
                    scenario.title, violations
                )
                # Inject violation into body so validate_syntax triggers a retry
                body += f"\n# BANNED_PATTERN_DETECTED: {violations}"

            sc_copy = scenario.model_copy()
            object.__setattr__(sc_copy, "generated_body", body)
            enriched_scenarios.append(sc_copy)
            logger.debug("[Generator]   ✓ %s", scenario.title)

        suite_copy = suite.model_copy()
        object.__setattr__(suite_copy, "scenarios", enriched_scenarios)

        results = state.get("suite_results", [])
        results.append({
            "suite":     suite_copy,
            "file_path": None,
            "errors":    [],
        })
        state["suite_results"] = results
        return state

    # ------------------------------------------------------------------
    # Node 2 — Render Jinja2 template
    # ------------------------------------------------------------------
    def render_file(self, state: GeneratorState) -> GeneratorState:
        plan   = state["plan"]
        result = state["suite_results"][-1]
        suite  = result["suite"]

        template = _jinja_env.from_string(SUITE_TEMPLATE)
        source   = template.render(
            plan=plan,
            suite=suite,
            generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        )
        result["source"] = source
        return state

    # ------------------------------------------------------------------
    # Node 3 — Validate Python syntax
    # ------------------------------------------------------------------
    def validate_syntax(self, state: GeneratorState) -> GeneratorState:
        result = state["suite_results"][-1]
        source = result.get("source", "")
        errors = []

        try:
            ast.parse(source)
            logger.info("[Generator] Syntax OK — %s", result["suite"].name)
        except SyntaxError as exc:
            errors.append(f"SyntaxError at line {exc.lineno}: {exc.msg}")
            logger.warning("[Generator] Syntax error in '%s': %s",
                           result["suite"].name, exc)

        # Also catch banned patterns that slipped through
        if "BANNED_PATTERN_DETECTED" in source:
            errors.append("Banned wait_for_load_state pattern detected — regenerating.")

        result["errors"] = errors
        return state

    # ------------------------------------------------------------------
    # Node 4 — Write file to disk
    # ------------------------------------------------------------------
    def persist_file(self, state: GeneratorState) -> GeneratorState:
        result     = state["suite_results"][-1]
        suite      = result["suite"]
        source     = result.get("source", "")
        output_dir = Path(state["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)

        filename  = f"test_{_slugify(suite.module or suite.name)}.py"
        file_path = output_dir / filename
        file_path.write_text(source, encoding="utf-8")

        result["file_path"] = str(file_path)
        state["generated_files"] = state.get("generated_files", []) + [str(file_path)]
        logger.info("[Generator] Written → %s", file_path)
        return state

    # ------------------------------------------------------------------
    # Node 5 — Advance to next suite
    # ------------------------------------------------------------------
    def advance_suite(self, state: GeneratorState) -> GeneratorState:
        state["current_suite_idx"] = state["current_suite_idx"] + 1
        state["retry_count"] = 0
        return state

    # ------------------------------------------------------------------
    # Node 6 — Regenerate on failure
    # ------------------------------------------------------------------
    def regenerate_bodies(self, state: GeneratorState) -> GeneratorState:
        state["retry_count"] = state.get("retry_count", 0) + 1
        logger.info("[Generator] Retrying body generation (attempt %d)…",
                    state["retry_count"])
        state["suite_results"] = state["suite_results"][:-1]
        return self.generate_bodies(state)

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------
    def after_validate(self, state: GeneratorState) -> str:
        result = state["suite_results"][-1]
        if result["errors"] and state.get("retry_count", 0) < state["max_retries"]:
            return "retry"
        return "persist"

    def after_persist(self, state: GeneratorState) -> str:
        plan = state["plan"]
        if state["current_suite_idx"] + 1 < len(plan.suites):
            return "next_suite"
        return "done"


# ── Public GeneratorAgent ─────────────────────────────────────────────────────

class GeneratorAgent:
    """
    Converts a TestPlan → Playwright + Pytest test files.

    DOM-aware mode (default when SHOPIFY_BASE_URL is set)
    ------------------------------------------------------
    Before generating code for each suite, the agent crawls every unique
    page_url in that suite using a headless Playwright browser and extracts
    real interactive elements (roles, labels, data-testid, etc.).

    Those real selectors are injected into each LLM prompt, enforcing:
      ❌ Never invented selectors
      ✅ Only real selectors from the live DOM

    To disable DOM crawling (e.g. in CI without a live store):
        generator = GeneratorAgent(enable_dom_crawling=False)

    Usage
    -----
    from agents.planner import PlannerAgent
    from agents.generator import GeneratorAgent

    plan  = PlannerAgent().run("Test Shopify checkout")
    files = GeneratorAgent().run(plan)
    """

    def __init__(
        self,
        model:               str   = None,
        temperature:         float = 0.1,
        max_retries:         int   = 2,
        output_dir:          str   = "tests/generated",
        ollama_base_url:     str   = "http://localhost:11434",
        enable_dom_crawling: bool  = True,
        dom_headless:        bool  = None,   # default: DOM_CRAWLER_HEADLESS env or True
        dom_timeout_ms:      int   = None,   # default: DOM_CRAWLER_TIMEOUT_MS env or 15000
    ):
        model = model or os.getenv("GENERATOR_MODEL", "qwen2.5-coder:3b")

        self.llm = ChatOllama(
            model=model,
            temperature=temperature,
            base_url=ollama_base_url,
        )
        self.output_dir  = output_dir
        self.max_retries = max_retries

        # Resolve DOM crawler settings from env when not explicitly passed
        if dom_headless is None:
            dom_headless = os.getenv("DOM_CRAWLER_HEADLESS", "true").lower() == "true"
        if dom_timeout_ms is None:
            dom_timeout_ms = int(os.getenv("DOM_CRAWLER_TIMEOUT_MS", "15000"))

        # DOM crawler — only active when base URL is available
        base_url = os.getenv("SHOPIFY_BASE_URL", "").rstrip("/")
        if enable_dom_crawling and base_url:
            self._crawler = DOMCrawler(
                base_url=base_url,
                headless=dom_headless,
                timeout_ms=dom_timeout_ms,
            )
            logger.info("[Generator] DOM crawling ENABLED → %s", base_url)
        else:
            self._crawler = None
            if enable_dom_crawling and not base_url:
                logger.warning(
                    "[Generator] DOM crawling requested but SHOPIFY_BASE_URL not set — disabled."
                )

        self._nodes = _Nodes(self.llm, max_retries, self._crawler)
        self._graph = self._build_graph()

    def _build_graph(self):
        graph = StateGraph(GeneratorState)

        graph.add_node("crawl_dom",         self._nodes.crawl_dom)
        graph.add_node("generate_bodies",   self._nodes.generate_bodies)
        graph.add_node("render_file",       self._nodes.render_file)
        graph.add_node("validate_syntax",   self._nodes.validate_syntax)
        graph.add_node("persist_file",      self._nodes.persist_file)
        graph.add_node("advance_suite",     self._nodes.advance_suite)
        graph.add_node("regenerate_bodies", self._nodes.regenerate_bodies)

        # Entry: crawl first, then generate
        graph.set_entry_point("crawl_dom")

        graph.add_edge("crawl_dom",         "generate_bodies")
        graph.add_edge("generate_bodies",   "render_file")
        graph.add_edge("render_file",       "validate_syntax")
        graph.add_edge("regenerate_bodies", "render_file")

        graph.add_conditional_edges(
            "validate_syntax",
            self._nodes.after_validate,
            {"retry": "regenerate_bodies", "persist": "persist_file"},
        )

        graph.add_conditional_edges(
            "persist_file",
            self._nodes.after_persist,
            {"next_suite": "advance_suite", "done": END},
        )

        graph.add_edge("advance_suite", "crawl_dom")   # crawl again for next suite
        return graph.compile()

    def run(
        self,
        plan:       TestPlan,
        output_dir: Optional[str] = None,
    ) -> list[str]:
        """
        Generate Playwright test files from a TestPlan.
        Returns list of paths to generated .py files.
        """
        if not plan.suites:
            logger.warning("[Generator] TestPlan has no suites — nothing to generate.")
            return []

        initial: GeneratorState = {
            "plan":              plan,
            "output_dir":        output_dir or self.output_dir,
            "current_suite_idx": 0,
            "suite_results":     [],
            "retry_count":       0,
            "max_retries":       self.max_retries,
            "generated_files":   [],
            "dom_snapshots":     {},
        }

        logger.info("[Generator] Starting — %d suites to generate…", len(plan.suites))
        final = self._graph.invoke(initial)
        files = final.get("generated_files", [])

        logger.info("[Generator] ✓ Complete — %d file(s) written", len(files))
        for f in files:
            logger.info("  → %s", f)

        return files
