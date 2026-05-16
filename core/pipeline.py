"""
core/pipeline.py — Full pipeline orchestrator.
Planner → Generator → Execute → Healer  (all steps implemented).
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Optional

from agents.planner import PlannerAgent, TestPlan
from agents.generator import GeneratorAgent
from agents.healer import HealerAgent
from config.settings import settings

logger = logging.getLogger(__name__)

import os
from dotenv import load_dotenv

load_dotenv()  # ← make sure this is at the top


class Pipeline:
    """
    Single entry-point for the entire autonomous testing lifecycle.

    Steps
    -----
    1. Planner   — requirements → TestPlan (JSON + Markdown)
    2. Generator — TestPlan → Playwright + Pytest files
    3. Execute   — pytest run, capture log
    4. Healer    — parse failures, patch selectors, re-run
    """

    def __init__(
        self,
        store_url:    Optional[str] = None,
        plans_output: str = "test_plans",
        tests_output: str = "tests/generated",
        allure_dir:   str = "reports/allure",
        healer_reports: str = "reports/healer",
        ollama_base_url: str = "http://localhost:11434",
        model:        str = "qwen2.5-coder:3b",
        mysql_host:   str = "localhost",
        mysql_port:   int = 3306,
        mysql_user:   str = "root",
        mysql_password: str = "1234",
        mysql_database: str = "shopify_healer",
    ):
        self.store_url  = store_url
        self.allure_dir = allure_dir

        self.planner = PlannerAgent(
            model=model,
            output_path=plans_output,
            ollama_base_url=ollama_base_url,
        )
        self.generator = GeneratorAgent(
            model=model,
            output_dir=tests_output,
            ollama_base_url=ollama_base_url,
        )
        self.healer = HealerAgent(
            model=model,
            ollama_base_url=ollama_base_url,
            mysql_host=mysql_host,
            mysql_port=mysql_port,
            mysql_user=mysql_user,
            mysql_password=mysql_password,
            mysql_database=mysql_database,
            reports_dir=healer_reports,
        )
        self._tests_output = tests_output

    # ── Individual stages ─────────────────────────────────────────────────

    def plan(self, requirement_text: str) -> Optional[TestPlan]:
        return self.planner.run(requirement_text, store_url=self.store_url)

    def plan_from_file(self, file_path: str) -> Optional[TestPlan]:
        return self.planner.run_from_file(file_path, store_url=self.store_url)

    def generate(self, plan: TestPlan) -> list[str]:
        return self.generator.run(plan)

    def execute(self, test_dir: Optional[str] = None) -> tuple[int, str]:
        """
        Run pytest against generated tests.
        Returns (exit_code, log_text).
        """
        td = test_dir or self._tests_output
        log_path = Path("reports/pytest_output.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)

        cmd = [
            "pytest", td,
            f"--alluredir={self.allure_dir}",
            "--tb=short", "-v",
            f"--log-file={log_path}",
        ]
        logger.info("[Pipeline] Running: %s", " ".join(cmd))
        result = subprocess.run(cmd, capture_output=True, text=True)
        combined = result.stdout + result.stderr
        log_path.write_text(combined, encoding="utf-8")
        logger.info("[Pipeline] pytest exit code: %d", result.returncode)
        return result.returncode, combined

    def heal_from_log(self, log_text: str):
        from agents.healer import parse_pytest_failures
        failures = parse_pytest_failures(log_text)
        if not failures:
            logger.info("[Pipeline] No failures to heal.")
            return None
        return self.healer.heal(failures)

    # ── Full pipeline ─────────────────────────────────────────────────────

    def run_full(
        self,
        requirement_text: str,
        max_heal_rounds: int = 2,
    ) -> dict:
        """
        Run the complete autonomous pipeline end-to-end.

        Returns a summary dict with plan, files, exit_codes, heal_reports.
        """
        summary = {"plan": None, "files": [], "rounds": []}

        # Step 1 — Plan
        plan = self.plan(requirement_text)
        if plan is None:
            logger.error("[Pipeline] Planner failed.")
            return summary
        summary["plan"] = plan.plan_id

        # Step 2 — Generate
        files = self.generate(plan)
        if not files:
            logger.error("[Pipeline] Generator produced no files.")
            return summary
        summary["files"] = files

        # Step 3 + 4 — Execute → Heal loop
        for round_num in range(1, max_heal_rounds + 1):
            logger.info("[Pipeline] ── Round %d ──", round_num)
            exit_code, log_text = self.execute()

            round_summary = {"round": round_num, "exit_code": exit_code,
                             "healed": 0, "failed": 0}

            if exit_code == 0:
                logger.info("[Pipeline] ✓ All tests passed in round %d.", round_num)
                summary["rounds"].append(round_summary)
                break

            report = self.heal_from_log(log_text)
            if report:
                round_summary["healed"] = report.healed
                round_summary["failed"] = report.failed

            summary["rounds"].append(round_summary)

            if report is None or report.healed == 0:
                logger.warning("[Pipeline] No locators healed — stopping.")
                break

        return summary
