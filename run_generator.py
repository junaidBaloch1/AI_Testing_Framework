#!/usr/bin/env python3
"""
run_generator.py — CLI entry point for the Generator Agent.

Usage examples
--------------
# Generate tests from an existing plan JSON (DOM crawling ON by default)
python run_generator.py --plan test_plans/my-plan.json

# Disable DOM crawling (e.g. CI without a live store)
python run_generator.py --plan test_plans/my-plan.json --no-dom-crawl

# Custom output directory
python run_generator.py --plan test_plans/my-plan.json --output tests/generated

# Full pipeline: plan first, then generate immediately
python run_generator.py \\
    --from-requirements requirements/shopify_store_requirements.md \\
    --store-url https://my-store.myshopify.com
"""

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from utils import setup_logging
from agents.planner import PlannerAgent, TestPlan
from agents.planner.models import TestSuite, TestScenario, TestStep, TestPriority, TestType
from agents.generator import GeneratorAgent


def load_plan_from_json(path: str) -> TestPlan:
    """Re-hydrate a TestPlan from the JSON file the Planner wrote."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    suites = []
    for suite_data in data.get("suites", []):
        scenarios = []
        for sc_data in suite_data.get("scenarios", []):
            steps = [TestStep(**s) for s in sc_data.pop("steps", [])]
            sc_data["priority"] = TestPriority(sc_data.get("priority", "medium"))
            sc_data["test_type"] = TestType(sc_data.get("test_type", "functional"))
            scenarios.append(TestScenario(**sc_data, steps=steps))
        suites.append(TestSuite(**{**suite_data, "scenarios": scenarios}))
    return TestPlan(**{**data, "suites": suites})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Shopify AI Testing Framework — Generator Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan", type=str,
                        help="Path to an existing plan JSON file from the Planner")
    source.add_argument("--from-requirements", type=str,
                        help="Run Planner first, then Generator (requirement doc path)")

    parser.add_argument("--store-url", type=str, default=None,
                        help="Shopify store URL (used with --from-requirements)")
    parser.add_argument("--output", type=str, default="tests/generated",
                        help="Output directory for generated test files")
    parser.add_argument("--plans-dir", type=str, default="test_plans",
                        help="Where to save the plan JSON (with --from-requirements)")
    parser.add_argument("--model", type=str,
                        default=os.environ.get("GENERATOR_MODEL", "qwen2.5-coder:3b"),
                        help="Ollama model name (default: from GENERATOR_MODEL env or qwen2.5-coder:3b)")
    parser.add_argument("--ollama-url", type=str,
                        default=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
                        help="Ollama server URL (default: http://localhost:11434)")
    parser.add_argument("--no-dom-crawl", action="store_true",
                        help="Disable DOM crawling (use when store is not reachable)")
    parser.add_argument("--log-level", type=str, default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.log_level)

    # ── Resolve the TestPlan ──────────────────────────────────────────────
    if args.plan:
        path = Path(args.plan)
        if not path.exists():
            print(f"ERROR: Plan file not found: {args.plan}", file=sys.stderr)
            return 1
        print(f"Loading plan from {args.plan}…")
        plan = load_plan_from_json(args.plan)

    else:  # --from-requirements
        req_path = Path(args.from_requirements)
        if not req_path.exists():
            print(f"ERROR: Requirements file not found: {args.from_requirements}",
                  file=sys.stderr)
            return 1
        print(f"Running Planner on {args.from_requirements}…")
        planner = PlannerAgent(output_path=args.plans_dir)
        plan = planner.run_from_file(str(req_path), store_url=args.store_url)
        if plan is None:
            print("ERROR: Planner failed.", file=sys.stderr)
            return 1

    # ── Run Generator ─────────────────────────────────────────────────────
    enable_dom = not args.no_dom_crawl
    base_url   = os.environ.get("SHOPIFY_BASE_URL", "")

    if enable_dom and base_url:
        print(f"  DOM crawling   : ENABLED → {base_url}")
    elif enable_dom and not base_url:
        print("  DOM crawling   : DISABLED (SHOPIFY_BASE_URL not set in .env)")
    else:
        print("  DOM crawling   : DISABLED (--no-dom-crawl flag)")

    generator = GeneratorAgent(
        model=args.model,
        output_dir=args.output,
        ollama_base_url=args.ollama_url,
        enable_dom_crawling=enable_dom,
    )
    files = generator.run(plan)

    if not files:
        print("ERROR: Generator produced no files.", file=sys.stderr)
        return 1

    print("\n" + "=" * 60)
    print("  ✓ Test Files Generated Successfully")
    print("=" * 60)
    print(f"  Plan      : {plan.title}")
    print(f"  Suites    : {len(plan.suites)}")
    print(f"  Files     : {len(files)}")
    for f in files:
        print(f"    → {f}")
    print("=" * 60)
    print("\nRun tests:")
    print("  pytest tests/generated/ --alluredir=reports/allure -v")
    print("  allure serve reports/allure\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
