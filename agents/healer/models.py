"""
agents/healer/models.py
Data models for the Healer Agent.
"""

from __future__ import annotations
from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field
from datetime import datetime
import uuid


class HealStrategy(str, Enum):
    ACCESSIBILITY  = "accessibility"   # role + name (most stable)
    TEXT_MATCH     = "text_match"      # visible text content
    DOM_SIMILARITY = "dom_similarity"  # tree-edit distance
    AI_SUGGESTION  = "ai_suggestion"   # LLM proposes new selector
    HISTORICAL     = "historical"      # previously working locator from DB
    FAILED         = "failed"          # could not heal


class LocatorRecord(BaseModel):
    """One locator version stored in the history database."""
    record_id:   str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    test_file:   str
    test_name:   str
    element_key: str           # logical name, e.g. "add_to_cart_button"
    selector:    str           # the actual CSS / role / text selector
    strategy:    HealStrategy
    success:     bool = True
    created_at:  datetime = Field(default_factory=datetime.utcnow)
    page_url:    Optional[str] = None


class FailedLocator(BaseModel):
    """A broken locator detected from a Playwright test failure."""
    test_file:    str
    test_name:    str
    element_key:  str
    broken_selector: str
    error_message:   str
    page_url:     Optional[str] = None
    dom_snapshot: Optional[str] = None   # HTML of the page at time of failure


class HealResult(BaseModel):
    """Outcome of healing one broken locator."""
    failed_locator:  FailedLocator
    healed_selector: Optional[str] = None
    strategy_used:   HealStrategy = HealStrategy.FAILED
    confidence:      float = 0.0        # 0.0 – 1.0
    verified:        bool = False       # True if Playwright confirmed it works
    notes:           Optional[str] = None


class HealerReport(BaseModel):
    """Summary report produced after a full healer run."""
    report_id:   str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at:  datetime = Field(default_factory=datetime.utcnow)
    total:       int = 0
    healed:      int = 0
    failed:      int = 0
    results:     List[HealResult] = Field(default_factory=list)

    def add(self, result: HealResult) -> None:
        self.results.append(result)
        self.total += 1
        if result.strategy_used != HealStrategy.FAILED:
            self.healed += 1
        else:
            self.failed += 1

    def summary(self) -> str:
        pct = (self.healed / self.total * 100) if self.total else 0
        lines = [
            f"Healer Report [{self.report_id}]",
            f"  Total broken : {self.total}",
            f"  Healed       : {self.healed} ({pct:.0f}%)",
            f"  Failed       : {self.failed}",
        ]
        for r in self.results:
            status = "✓" if r.strategy_used != HealStrategy.FAILED else "✗"
            lines.append(
                f"  {status} [{r.strategy_used.value:>15}] "
                f"{r.failed_locator.test_name}::{r.failed_locator.element_key}"
            )
        return "\n".join(lines)
