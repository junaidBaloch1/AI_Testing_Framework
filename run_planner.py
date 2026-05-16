#!/usr/bin/env python3
"""
run_planner.py — CLI entry point for the Planner Agent.

Usage examples
--------------
# Plan from inline text
python run_planner.py --text "Test the Shopify checkout flow end-to-end"

# Plan from a requirement document
python run_planner.py --file requirements/shopify_store_requirements.md

# With store URL
python run_planner.py --file requirements/shopify_store_requirements.md \
    --store-url https://my-store.myshopify.com

# Specify output directory
python run_planner.py --file requirements/shopify_store_requirements.md \
    --output test_plans/sprint_1
"""

import argparse
import os
import sys
from pathlib import Path

from utils import setup_logging
from agents.planner import PlannerAgent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Shopify AI Testing Framework — Planner Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text",  type=str, help="Inline requirement text")
    source.add_argument("--file",  type=str, help="Path to requirement document (.txt/.md/.pdf)")

    parser.add_argument("--store-url", type=str, default=None,
                        help="Shopify store URL for context")
    parser.add_argument("--output", type=str, default="test_plans",
                        help="Output directory for generated plan files (default: test_plans)")
    parser.add_argument("--model", type=str,
                        default=os.environ.get("PLANNER_MODEL", "qwen3_sft_playwright_gguf"),
                        help="Ollama model name (default: qwen3_sft_playwright_gguf)")
    parser.add_argument("--ollama-url", type=str,
                        default=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
                        help="Ollama server URL (default: http://localhost:11434)")
    parser.add_argument("--log-level", type=str, default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                        help="Logging verbosity")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.log_level)

    agent = PlannerAgent(
        model=args.model,
        output_path=args.output,
        ollama_base_url=args.ollama_url,
    )

    if args.file:
        path = Path(args.file)
        if not path.exists():
            print(f"ERROR: File not found: {args.file}", file=sys.stderr)
            return 1
        plan = agent.run_from_file(str(path), store_url=args.store_url)
    else:
        plan = agent.run(args.text, store_url=args.store_url)

    if plan is None:
        print("ERROR: Planner failed to generate a valid test plan.", file=sys.stderr)
        return 1

    print("\n" + "=" * 60)
    print(f"  ✓ Test Plan Generated Successfully")
    print("=" * 60)
    print(f"  Plan ID   : {plan.plan_id}")
    print(f"  Suites    : {len(plan.suites)}")
    print(f"  Scenarios : {plan.total_scenarios}")
    print(f"  Critical  : {plan.critical_count}")
    print(f"  High      : {plan.high_count}")
    print(f"  Output    : {args.output}/{plan.plan_id}.json")
    print(f"  Markdown  : {args.output}/{plan.plan_id}.md")
    print("=" * 60 + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
