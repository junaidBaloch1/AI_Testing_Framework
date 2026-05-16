"""
config/settings.py — Centralised configuration via pydantic-settings.
All values can be overridden by environment variables or a .env file.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # ── Ollama ──────────────────────────────────────────────────────────
    ollama_base_url:       str   = "http://localhost:11434"
    planner_model:         str   = "qwen2.5-coder:3b"
    generator_model:       str   = "qwen2.5-coder:3b"
    healer_model:          str   = "qwen2.5-coder:3b"
    planner_temperature:   float = 0.2
    generator_temperature: float = 0.1
    healer_temperature:    float = 0.1

    # ── Shopify ──────────────────────────────────────────────────────────
    shopify_base_url:       Optional[str] = None
    shopify_admin_email:    Optional[str] = None
    shopify_admin_password: Optional[str] = None

    # ── MySQL (Healer backend) ────────────────────────────────────────────
    mysql_host:     str = "localhost"
    mysql_port:     int = 3306
    mysql_user:     str = "root"
    mysql_password: str = "1234"
    mysql_database: str = "shopify_healer"

    # ── Playwright ───────────────────────────────────────────────────────
    playwright_headless: bool = True
    playwright_slow_mo:  int  = 0
    playwright_timeout:  int  = 30_000

    # ── DOM-aware Generator ──────────────────────────────────────────────
    # Whether the DOMCrawler runs headlessly (True = CI-safe, no visible browser)
    dom_crawler_headless:    bool = True
    # Max ms to wait for each page during DOM crawl
    dom_crawler_timeout_ms:  int  = 15_000

    # ── Paths ────────────────────────────────────────────────────────────
    requirements_dir:   str = "requirements"
    test_plans_dir:     str = "test_plans"
    tests_output_dir:   str = "tests/generated"
    allure_results_dir: str = "reports/allure"
    healer_reports_dir: str = "reports/healer"

    # ── Agent behaviour ──────────────────────────────────────────────────
    planner_max_refinements:      int   = 2
    generator_max_retries:        int   = 2
    healer_max_attempts:          int   = 3
    healer_similarity_threshold:  float = 0.55
    pipeline_max_heal_rounds:     int   = 2


settings = Settings()
