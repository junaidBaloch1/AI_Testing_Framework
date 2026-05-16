"""
PlannerAgent — LangGraph-powered agent that converts Shopify store
requirements (text / UI description / document) into a structured TestPlan.

Architecture
------------
  RequirementLoader → PlannerNode → ValidatorNode → (optional) RefinerNode
                                                            ↓
                                                       TestPlan (JSON + Markdown)

The agent is built as a LangGraph StateGraph so it can be extended with
additional nodes (e.g. web-scraping the live store, RAG over past test
plans) without restructuring the codebase.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Annotated, Any, Optional, TypedDict

from langchain_ollama import ChatOllama
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, StateGraph

from .models import TestPlan, TestSuite, TestScenario, TestStep, TestPriority, TestType
from .prompts import SYSTEM_PROMPT, build_user_prompt, build_refinement_prompt

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# LangGraph state
# ---------------------------------------------------------------------------

class PlannerState(TypedDict):
    """Shared state that flows through every node in the planner graph."""
    requirement_text: str
    store_url:        Optional[str]
    raw_json:         Optional[str]         # LLM output (unparsed)
    test_plan:        Optional[TestPlan]
    validation_errors: list[str]
    refinement_feedback: Optional[str]
    iteration:        int                   # Tracks refinement loops
    output_path:      Optional[str]         # Where to persist the plan


# ---------------------------------------------------------------------------
# Individual graph nodes
# ---------------------------------------------------------------------------

class _Nodes:
    """Namespace for all LangGraph node functions."""

    def __init__(self, llm: ChatOllama, max_refinements: int = 2):
        self.llm = llm
        self.max_refinements = max_refinements

    # ------------------------------------------------------------------
    # Node 1 — call LLM to generate raw JSON plan
    # ------------------------------------------------------------------
    # def generate_plan(self, state: PlannerState) -> PlannerState:
    #     logger.info("[Planner] Generating test plan from requirements…")
    #     messages = [
    #         SystemMessage(content=SYSTEM_PROMPT),
    #         HumanMessage(
    #             content=build_user_prompt(
    #                 state["requirement_text"],
    #                 state.get("store_url"),
    #             )
    #         ),
    #     ]
    #     response = self.llm.invoke(messages)
    #     state["raw_json"] = response.content.strip()
    #     state["iteration"] = state.get("iteration", 0)
    #     logger.debug("[Planner] Raw LLM output received (%d chars)", len(state["raw_json"]))
    #     return state
    def _clean_json(self, raw: str) -> str:
        """Aggressively clean LLM output into valid JSON."""
        # Strip markdown fences
        raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
        raw = re.sub(r"\s*```$", "", raw)

        # Remove single-line // comments
        raw = re.sub(r"//.*?$", "", raw, flags=re.MULTILINE)

        # Remove multi-line /* */ comments
        raw = re.sub(r"/\*.*?\*/", "", raw, flags=re.DOTALL)

        # Remove trailing commas before } or ]
        raw = re.sub(r",\s*([}\]])", r"\1", raw)

        # Replace smart/curly quotes with straight quotes
        raw = raw.replace('"', '"').replace('"', '"')
        raw = raw.replace("'", "'").replace("'", "'")

        return raw.strip()


    def generate_plan(self, state: PlannerState) -> PlannerState:
        logger.info("[Planner] Generating test plan from requirements…")
        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(
                content=build_user_prompt(
                    state["requirement_text"],
                    state.get("store_url"),
                )
            ),
        ]
        response = self.llm.invoke(messages)
        raw = self._clean_json(response.content)
        state["raw_json"] = raw
        raw = response.content.strip()

        # Strip markdown code fences if present (```json ... ``` or ``` ... ```)
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        raw = raw.strip()

        # Remove trailing commas before } or ] (common LLM mistake)
        raw = re.sub(r",\s*([}\]])", r"\1", raw)

        state["raw_json"] = raw
        state["iteration"] = state.get("iteration", 0)
        logger.debug("[Planner] Raw LLM output received (%d chars)", len(state["raw_json"]))

        # Validate early so you get a clear error here, not downstream
        try:
            json.loads(raw)
        except json.JSONDecodeError as e:
            logger.error("[Planner] JSON parse failed: %s", e)
            logger.debug("[Planner] Offending output:\n%s", raw)
            raise

        return state

    # ------------------------------------------------------------------
    # Node 2 — parse & validate the JSON into a TestPlan model
    # ------------------------------------------------------------------
    def validate_plan(self, state: PlannerState) -> PlannerState:
        logger.info("[Planner] Validating plan structure…")
        errors: list[str] = []
        raw = state.get("raw_json", "")

        # Strip accidental markdown fences
        if raw.startswith("```"):
            raw = "\n".join(raw.split("\n")[1:])
        if raw.endswith("```"):
            raw = "\n".join(raw.split("\n")[:-1])

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            errors.append(f"JSON parse error: {exc}")
            state["validation_errors"] = errors
            return state

        try:
            # Hydrate nested models manually for robustness
            suites = []
            for suite_data in data.get("suites", []):
                scenarios = []
                for sc_data in suite_data.get("scenarios", []):
                    steps = [TestStep(**s) for s in sc_data.pop("steps", [])]
                    sc_data["priority"] = TestPriority(sc_data.get("priority", "medium"))
                    sc_data["test_type"] = TestType(sc_data.get("test_type", "functional"))
                    scenario = TestScenario(**sc_data, steps=steps)
                    scenarios.append(scenario)
                suites.append(TestSuite(**{**suite_data, "scenarios": scenarios}))

            plan = TestPlan(**{**data, "suites": suites})
            state["test_plan"] = plan
            state["validation_errors"] = []
            logger.info(
                "[Planner] Plan valid — %d suites, %d scenarios",
                len(plan.suites),
                plan.total_scenarios,
            )
        except Exception as exc:
            errors.append(f"Model validation error: {exc}")
            state["validation_errors"] = errors
            logger.warning("[Planner] Validation failed: %s", exc)

        return state

    # ------------------------------------------------------------------
    # Node 3 — ask LLM to fix the plan if validation failed
    # ------------------------------------------------------------------
    def refine_plan(self, state: PlannerState) -> PlannerState:
        iteration = state.get("iteration", 0) + 1
        state["iteration"] = iteration
        logger.info("[Planner] Refinement iteration %d…", iteration)

        feedback = state.get("refinement_feedback") or (
            "Fix the following validation errors and return corrected JSON:\n"
            + "\n".join(state["validation_errors"])
        )
        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(
                content=build_refinement_prompt(feedback, state.get("raw_json", "{}"))
            ),
        ]
        response = self.llm.invoke(messages)
        state["raw_json"] = response.content.strip()
        state["refinement_feedback"] = None  # Reset after use
        return state

    # ------------------------------------------------------------------
    # Node 4 — persist outputs to disk
    # ------------------------------------------------------------------
    def persist_plan(self, state: PlannerState) -> PlannerState:
        plan = state.get("test_plan")
        if plan is None:
            logger.error("[Planner] No valid plan to persist.")
            return state

        output_dir = Path(state.get("output_path") or "test_plans")
        output_dir.mkdir(parents=True, exist_ok=True)

        json_path = output_dir / f"{plan.plan_id}.json"
        md_path   = output_dir / f"{plan.plan_id}.md"

        json_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
        md_path.write_text(plan.to_markdown(), encoding="utf-8")

        logger.info("[Planner] Plan saved → %s", json_path)
        logger.info("[Planner] Markdown  → %s", md_path)
        return state

    # ------------------------------------------------------------------
    # Routing condition
    # ------------------------------------------------------------------
    def should_refine(self, state: PlannerState) -> str:
        if state.get("validation_errors") and state.get("iteration", 0) < self.max_refinements:
            return "refine"
        if state.get("validation_errors"):
            logger.error("[Planner] Giving up after %d refinement(s). Errors: %s",
                         state["iteration"], state["validation_errors"])
            return "end_with_error"
        return "persist"


# ---------------------------------------------------------------------------
# Public PlannerAgent class
# ---------------------------------------------------------------------------

class PlannerAgent:
    """
    High-level interface for the Planner component.

    Usage
    -----
    agent = PlannerAgent()
    plan  = agent.run(requirement_text="...", store_url="https://my-store.myshopify.com")
    print(plan.to_markdown())
    """

    def __init__(
        self,
        model: str = "qwen3_sft_playwright_gguf",
        temperature: float = 0.2,
        max_refinements: int = 2,
        output_path: str = "test_plans",
        ollama_base_url: str = "http://localhost:11434",
    ):
        self.llm = ChatOllama(
            model=model,
            temperature=temperature,
            base_url=ollama_base_url,
        )
        self.output_path = output_path
        self._nodes = _Nodes(self.llm, max_refinements)
        self._graph = self._build_graph()

    # ------------------------------------------------------------------
    # Graph construction
    # ------------------------------------------------------------------
    def _build_graph(self) -> Any:
        graph = StateGraph(PlannerState)

        graph.add_node("generate",  self._nodes.generate_plan)
        graph.add_node("validate",  self._nodes.validate_plan)
        graph.add_node("refine",    self._nodes.refine_plan)
        graph.add_node("persist",   self._nodes.persist_plan)

        graph.set_entry_point("generate")

        graph.add_edge("generate", "validate")
        graph.add_edge("refine",   "validate")

        graph.add_conditional_edges(
            "validate",
            self._nodes.should_refine,
            {
                "refine":          "refine",
                "persist":         "persist",
                "end_with_error":  END,
            },
        )

        graph.add_edge("persist", END)
        return graph.compile()

    # ------------------------------------------------------------------
    # Public run method
    # ------------------------------------------------------------------
    def run(
        self,
        requirement_text: str,
        store_url: Optional[str] = None,
        output_path: Optional[str] = None,
    ) -> Optional[TestPlan]:
        """
        Execute the planner pipeline.

        Parameters
        ----------
        requirement_text : str
            Raw requirement text, UI description, or extracted document content.
        store_url : str, optional
            Live Shopify store URL for context (helps LLM tailor selectors).
        output_path : str, optional
            Override default output directory.

        Returns
        -------
        TestPlan | None
            Parsed and validated test plan, or None if planning failed.
        """
        initial_state: PlannerState = {
            "requirement_text":   requirement_text,
            "store_url":          store_url,
            "raw_json":           None,
            "test_plan":          None,
            "validation_errors":  [],
            "refinement_feedback": None,
            "iteration":          0,
            "output_path":        output_path or self.output_path,
        }

        logger.info("[Planner] Starting planning pipeline…")
        final_state = self._graph.invoke(initial_state)
        plan = final_state.get("test_plan")

        if plan:
            logger.info(
                "[Planner] ✓ Complete — %d scenarios across %d suites",
                plan.total_scenarios,
                len(plan.suites),
            )
        else:
            logger.error("[Planner] ✗ Planning failed. Check logs above.")

        return plan

    def run_from_file(
        self,
        file_path: str,
        store_url: Optional[str] = None,
        output_path: Optional[str] = None,
    ) -> Optional[TestPlan]:
        """Convenience wrapper that reads requirement text from a file."""
        text = Path(file_path).read_text(encoding="utf-8")
        plan = self.run(text, store_url=store_url, output_path=output_path)
        if plan:
            plan.source_document = file_path
        return plan
