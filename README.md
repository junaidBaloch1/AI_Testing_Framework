# Shopify AI Testing Framework

Autonomous AI-powered testing framework for Shopify stores.
**Fully implemented** — Planner, Generator, and Healer are all production-ready.

```
Requirements / UI
       ↓
   [Planner]  ✅  — LangGraph + Ollama (qwen3_sft_playwright_gguf)
       ↓
   Test Plan (JSON + Markdown)
       ↓
  [Generator] ✅  — LangGraph + Jinja2 → Playwright + Pytest files
       ↓
 Execute Tests (pytest + Allure)
       ↓
 Failures?
       ↓
   [Healer]   ✅  — 5-strategy cascade + MySQL backup
       ↓
 Patched Tests → Re-run
```

---

## Project Structure

```
shopify-ai-testing-framework/
├── agents/
│   ├── planner/
│   │   ├── __init__.py
│   │   ├── planner_agent.py      # LangGraph: generate→validate→refine→persist
│   │   ├── models.py             # TestPlan, TestSuite, TestScenario, TestStep
│   │   └── prompts.py            # System + user + refinement prompts
│   ├── generator/
│   │   ├── __init__.py
│   │   ├── generator_agent.py    # LangGraph: generate_bodies→render→validate→persist
│   │   ├── prompts.py            # Playwright codegen prompt
│   │   └── templates.py          # Jinja2 test file template
│   └── healer/
│       ├── __init__.py
│       ├── healer_agent.py       # LangGraph: 5-strategy cascade pipeline
│       ├── models.py             # HealStrategy, LocatorRecord, HealResult, HealerReport
│       ├── locator_history.py    # MySQL-backed locator version store + screenshot BLOB
│       ├── dom_similarity.py     # BeautifulSoup tree-edit distance scoring
│       └── visual_matcher.py     # OpenCV SSIM screenshot comparison
├── core/
│   ├── __init__.py
│   └── pipeline.py               # Full Planner→Generator→Execute→Healer orchestrator
├── config/
│   ├── __init__.py
│   └── settings.py               # Pydantic-settings (reads .env)
├── requirements/
│   └── shopify_store_requirements.md
├── test_plans/                   # Planner JSON + Markdown output
├── tests/
│   ├── __init__.py
│   ├── generated/                # Generator Playwright test files
│   └── fixtures/
│       ├── __init__.py
│       └── shopify.py            # base_url, page, authenticated_page fixtures
├── reports/
│   ├── allure/                   # Allure XML results
│   ├── healer/                   # HealerReport JSON + Markdown
│   └── pytest_output.log         # Raw pytest output (parsed by Healer)
├── .github/workflows/ci.yml      # 4-job CI: plan→generate→test→heal
├── conftest.py
├── pytest.ini
├── run_planner.py                # CLI: Step 1
├── run_generator.py              # CLI: Step 2
├── run_healer.py                 # CLI: Step 3/4
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## Prerequisites

| Tool | Purpose | Install |
|---|---|---|
| Python 3.11+ | Runtime | [python.org](https://python.org) |
| Ollama | Local LLM server | [ollama.com/download](https://ollama.com/download) |
| MySQL 8 | Healer locator history | `docker run -d -p 3306:3306 -e MYSQL_ROOT_PASSWORD=secret mysql:8` |
| Playwright | Browser automation | `playwright install chromium` |
| Allure CLI | Test reports | `brew install allure` / `scoop install allure` |

---

## Quick Start

### 1. Install

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### 2. Pull the Ollama model
download, install and addd to path

curl -fsSL https://ollama.com/install.sh | sh

Run ollama in 
### ollama serve      # runs in background on port 11434

# Ollama runs as a system service, always accessible at:
http://localhost:11434

ollama password. ---> 1234
```bash
# ollama pull qwen3_sft_playwright_gguf
ollama pull qwen2.5-coder:7b

```

### 3. Start MySQL (Docker)

```bash
docker run -d --name shopify-healer-db \
  -p 3306:3306 \
  -e MYSQL_ROOT_PASSWORD=1234 \
  -e MYSQL_DATABASE=shopify_healer \
  mysql:8
```

### 4. Configure

```bash
cp .env.example .env
# Edit SHOPIFY_BASE_URL, SHOPIFY_ADMIN_EMAIL, SHOPIFY_ADMIN_PASSWORD
# MySQL defaults match the docker command above
```

### 5. Run each step individually

```bash
# Step 1 — Plan

# Run for ollama so not break crash
export OLLAMA_NUM_PARALLEL=1
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_KEEP_ALIVE=1m

# add it terminal so not execute every time
#<------------------------------------------------->
echo 'export OLLAMA_NUM_PARALLEL=1' >> ~/.zshrc
echo 'export OLLAMA_MAX_LOADED_MODELS=1' >> ~/.zshrc
echo 'export OLLAMA_KEEP_ALIVE=1m' >> ~/.zshrc

source ~/.zshrc
echo $OLLAMA_NUM_PARALLEL # for testing it show 1
#<------------------------------------------------------------->
ollama serve &
# with one requiremnet
python run_planner.py --text "Test Shopify login and add-to-cart" --model qwen2.5-coder:3b
# with multiple all
python run_planner.py --file requirements/shopify_store_requirements.md

# Step 2 — Generate tests
python run_generator.py --plan test_plans/<plan_id>.json
# sample::::  python run_generator.py --plan test_plans/07237c5e-da9a-45a1-be2d-f6324bc38924.json

# Step 3 — Execute
# sample :::: pytest tests/generated/test_product_catalogue.py -v
pytest tests/generated/ --alluredir=reports/allure -v \
  --log-file=reports/pytest_output.log || true

# Step 4 — Heal failures
python run_healer.py --log reports/pytest_output.log

# View report
allure serve reports/allure
```

### 6. Or run the full pipeline in one command

```python
from core.pipeline import Pipeline

pipeline = Pipeline(store_url="https://my-store.myshopify.com")
summary  = pipeline.run_full(
    "Test Shopify add-to-cart and checkout flow",
    max_heal_rounds=2,
)
print(summary)
```
----------command ------
python -c "
from core.pipeline import Pipeline

pipeline = Pipeline(store_url='https://code-demo.myshopify.com')
result = pipeline.run_full(
    'Test add to cart and login flow',
    max_heal_rounds=2
)
print(result)
"
Step_1
python run_planner.py --text "Test add to cart and login"

Step_2
python run_generator.py --plan test_plans/<plan_id>.json

Step_3
pytest tests/generated/ -v \
--alluredir=reports/allure \
--log-file=reports/pytest_output.log

Step_4
python run_healer.py --log reports/pytest_output.log

Step_5
pytest tests/generated/ -v
---

## Healer — Strategy Cascade

The Healer tries strategies in order of confidence, stopping at the first success:

| # | Strategy | Confidence | How |
|---|---|---|---|
| 1 | **Historical** | 90% | Last known-good selector from MySQL |
| 2 | **Accessibility** | 85% | Re-derive ARIA role + name from live DOM |
| 3 | **DOM Similarity** | 70% | BeautifulSoup tree-edit distance on HTML snapshot |
| 4 | **Visual** | ~SSIM | OpenCV SSIM screenshot diff + elementFromPoint |
| 5 | **AI Suggestion** | 60% | LLM (qwen3_sft_playwright_gguf) analyses DOM + proposes selector |
| 6 | **Failed** | — | Flagged for manual review in HealerReport |

Every healed selector is written back to the test file and saved to MySQL with a full version history and screenshot BLOB for future visual comparisons.

---

## MySQL Schema

```sql
-- Versioned locator history
CREATE TABLE locator_history (
    record_id    VARCHAR(36)  PRIMARY KEY,
    test_file    VARCHAR(500),
    test_name    VARCHAR(500),
    element_key  VARCHAR(500),
    selector     TEXT,
    strategy     VARCHAR(50),
    success      TINYINT(1),
    created_at   DATETIME,
    page_url     VARCHAR(1000)
);

-- Screenshot BLOBs for visual matching
CREATE TABLE screenshots (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    test_file    VARCHAR(500),
    test_name    VARCHAR(500),
    page_url     VARCHAR(1000),
    screenshot   LONGBLOB,
    captured_at  DATETIME
);
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| LLM | Ollama — `qwen3_sft_playwright_gguf` (local, no rate limits) |
| Agent Orchestration | LangGraph |
| Test Runner | Playwright + Pytest |
| Reports | Allure |
| Templating | Jinja2 |
| DOM Analysis | BeautifulSoup4 + lxml |
| Visual Matching | OpenCV + scikit-image SSIM |
| Locator Database | MySQL 8 (PyMySQL) |
| Config | Pydantic-Settings |
| CI/CD | GitHub Actions (4-job pipeline) |



# DOM crawling is on automatically when SHOPIFY_BASE_URL is in .env
python run_generator.py --plan test_plans/your-plan.json

# Disable when store is unreachable (CI, offline)
python run_generator.py --plan test_plans/your-plan.json --no-dom-crawl