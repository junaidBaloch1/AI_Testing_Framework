"""
Data models for the Planner Agent output.
These models define the structure of a Test Plan that the Generator
agent will consume to produce Playwright + Pytest test files.
"""

from __future__ import annotations

from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field
import uuid
from datetime import datetime
from typing import Literal



class TestPriority(str, Enum):
    CRITICAL = "critical"   # Smoke / checkout / auth flows
    HIGH     = "high"       # Core shopping journeys
    MEDIUM   = "medium"     # Secondary features
    LOW      = "low"        # Edge cases / nice-to-haves


class TestType(str, Enum):
    FUNCTIONAL   = "functional"
    UI           = "ui"
    REGRESSION   = "regression"
    SMOKE        = "smoke"
    ACCESSIBILITY = "accessibility"
    PERFORMANCE  = "performance"


# class TestStep(BaseModel):
#     """A single atomic action or assertion inside a test scenario."""
    
#     step_id:     str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
#     order:       int
#     description: str                        # Human-readable intent
#     action:      str                        # e.g. "click", "fill", "assert_visible"
#     target:      Optional[str] = None       # Selector hint / element description
#     value:       Optional[str] = None       # Input value if applicable
#     assertion:   Optional[str] = None       # What to assert after the action
#     notes:       Optional[str] = None       # Extra context for Generator

class TestStep(BaseModel):
    """A single atomic action or assertion inside a test scenario."""

    step_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    order: int

    description: str  # Human-readable intent

    # STRICT ACTION TYPE (prevents LLM hallucinations)
    action: Literal[
        "navigate",
        "click",
        "fill",
        "assert_visible",
        "assert_text",
        "wait",
        'select',
        "scroll"
    ]

    # Selector or element reference
    target: Optional[str] = None

    # Input value (only for fill actions)
    value: Optional[str] = None

    # Assertion expectation (for assert steps)
    assertion: Optional[str] = None

    # Extra debugging / planner context
    notes: Optional[str] = None

class TestScenario(BaseModel):
    """A single test case / scenario."""
    scenario_id:  str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    title:        str
    description:  str
    priority:     TestPriority
    test_type:    TestType
    tags:         List[str] = Field(default_factory=list)
    preconditions: List[str] = Field(default_factory=list)  # Setup state needed
    steps:        List[TestStep]
    expected_outcome: str
    page_url:     Optional[str] = None      # Relative path e.g. "/products"
    fixtures:     List[str] = Field(default_factory=list)  # Pytest fixtures needed
    estimated_duration_seconds: Optional[int] = None


class TestSuite(BaseModel):
    """A logical grouping of related scenarios (e.g. 'Cart & Checkout')."""
    suite_id:    str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name:        str
    description: str
    module:      str                        # Shopify module: product, cart, auth, etc.
    scenarios:   List[TestScenario]


class TestPlan(BaseModel):
    """
    The complete output of the Planner Agent.
    Consumed by the Generator Agent to produce Playwright test files.
    """
    plan_id:        str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at:     datetime = Field(default_factory=datetime.utcnow)
    version:        str = "1.0.0"

    # Source metadata
    source_document: Optional[str] = None  # Path to requirement doc used
    shopify_store_url: Optional[str] = None

    # Plan content
    title:          str
    description:    str
    suites:         List[TestSuite]

    # Execution hints for Generator
    base_url_env_var: str = "SHOPIFY_BASE_URL"
    requires_auth:    bool = True
    parallel_safe:    bool = True           # Can suites run in parallel?
    allure_epic:      Optional[str] = None  # Allure report grouping

    # Stats (populated after plan is finalized)
    total_scenarios:  int = 0
    critical_count:   int = 0
    high_count:       int = 0

    def model_post_init(self, __context):
        all_scenarios = [s for suite in self.suites for s in suite.scenarios]
        self.total_scenarios = len(all_scenarios)
        self.critical_count  = sum(1 for s in all_scenarios if s.priority == TestPriority.CRITICAL)
        self.high_count      = sum(1 for s in all_scenarios if s.priority == TestPriority.HIGH)

    def to_markdown(self) -> str:
        """Render the test plan as a human-readable Markdown document."""
        lines = [
            f"# {self.title}",
            f"> {self.description}",
            f"\n**Plan ID:** `{self.plan_id}`  ",
            f"**Created:** {self.created_at.strftime('%Y-%m-%d %H:%M UTC')}  ",
            f"**Total Scenarios:** {self.total_scenarios} "
            f"({self.critical_count} critical, {self.high_count} high)\n",
            "---\n",
        ]
        for suite in self.suites:
            lines.append(f"## {suite.name}")
            lines.append(f"_{suite.description}_\n")
            for sc in suite.scenarios:
                badge = f"[{sc.priority.value.upper()}]"
                lines.append(f"### {badge} {sc.title}")
                lines.append(f"**Type:** {sc.test_type.value}  ")
                lines.append(f"**Tags:** {', '.join(sc.tags) or 'none'}  ")
                lines.append(f"**Expected:** {sc.expected_outcome}\n")
                if sc.preconditions:
                    lines.append("**Preconditions:**")
                    for pre in sc.preconditions:
                        lines.append(f"- {pre}")
                lines.append("\n**Steps:**")
                for step in sc.steps:
                    lines.append(f"{step.order}. `{step.action}` — {step.description}")
                    if step.assertion:
                        lines.append(f"   ✓ Assert: {step.assertion}")
                lines.append("")
        return "\n".join(lines)
