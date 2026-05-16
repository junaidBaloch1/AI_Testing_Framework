#!/usr/bin/env python3
"""
run_healer.py — CLI entry point for the Healer Agent.

Usage examples
--------------
# Heal from a saved pytest log file
python run_healer.py --log reports/pytest_output.log

# Run pytest first, then heal automatically
python run_healer.py --run-and-heal --test-dir tests/generated

# Override MySQL connection
python run_healer.py --log reports/pytest_output.log \
    --mysql-host localhost --mysql-user shopify --mysql-password secret
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from utils import setup_logging
from agents.healer import HealerAgent

from dotenv import load_dotenv

load_dotenv()  # ← make sure this is at the top

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Shopify AI Testing Framework — Healer Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--log",  type=str,
                      help="Path to a saved pytest output log file")
    mode.add_argument("--run-and-heal", action="store_true",
                      help="Run pytest first, then heal failures automatically")

    p.add_argument("--test-dir", type=str, default="tests/generated",
                   help="Test directory for --run-and-heal (default: tests/generated)")
    p.add_argument("--allure-dir", type=str, default="reports/allure")
    p.add_argument("--reports-dir", type=str, default="reports/healer")

    # Ollama
    p.add_argument("--model", type=str,
                   default=os.environ.get("PLANNER_MODEL", "qwen2.5-coder:3b"))
    p.add_argument("--ollama-url", type=str,
                   default=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"))

    # MySQL
    p.add_argument("--mysql-host",     type=str, default=os.environ.get("MYSQL_HOST", "localhost"))
    p.add_argument("--mysql-port",     type=int, default=int(os.environ.get("MYSQL_PORT", "3306")))
    p.add_argument("--mysql-user",     type=str, default=os.environ.get("MYSQL_USER", "root"))
    p.add_argument("--mysql-password", type=str, default=os.environ.get("MYSQL_PASSWORD", "1234"))
    p.add_argument("--mysql-database", type=str, default=os.environ.get("MYSQL_DATABASE", "shopify_healer"))

    p.add_argument("--log-level", type=str, default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return p.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.log_level)

    healer = HealerAgent(
        model=args.model,
        ollama_base_url=args.ollama_url,
        mysql_host=args.mysql_host,
        mysql_port=args.mysql_port,
        mysql_user=args.mysql_user,
        mysql_password=args.mysql_password,
        mysql_database=args.mysql_database,
        reports_dir=args.reports_dir,
    )

    if args.run_and_heal:
        # Run pytest and capture output
        log_path = Path("reports/pytest_output.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            ["pytest", args.test_dir,
             f"--alluredir={args.allure_dir}",
             "--tb=short", "-v"],
            capture_output=True, text=True
        )
        log_text = result.stdout + result.stderr
        log_path.write_text(log_text, encoding="utf-8")
        print(log_text)

        if result.returncode == 0:
            print("\n✓ All tests passed — nothing to heal.")
            return 0

        from agents.healer import parse_pytest_failures
        failures = parse_pytest_failures(log_text)
        report = healer.heal(failures)
    else:
        report = healer.heal_from_log(args.log)

    print("\n" + "=" * 60)
    print(report.summary())
    print("=" * 60)
    print(f"  Reports → {args.reports_dir}/{report.report_id}.json")
    print(f"           {args.reports_dir}/{report.report_id}.md\n")

    return 0 if report.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
