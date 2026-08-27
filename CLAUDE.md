# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Multi-AI role-playing fullstack code generation pipeline. Given a text requirement (e.g. "做一个博客系统"), the system orchestrates multiple AI agents (each playing a software development role) to produce a runnable web app or Python application — fully automated, no human intervention.

## Commands

```bash
# Run pipeline with inline requirement
python main.py --user-input "做一个简单的博客系统，支持注册登录和文章发布"

# Run pipeline with a txt file requirement
python main.py --input-file req.txt

# Run with custom output directory
python main.py --input-file req.txt --output-root my_output

# Run the deterministic regression suite (no API calls, CI-safe)
python -m pytest

# Smoke-test a single node without running the full pipeline (calls real API)
python scripts/smoke_node.py sa        # or: ra | uiux | backend | frontend | tech_lead | all

# Refresh website case data from generated output/
python scripts/extract_cases.py

# Verify graph compiles (quick sanity check after edits)
python -c "import sys; sys.path.insert(0,'.'); from graph import build_pipeline; build_pipeline(); print('OK')"
```

## Architecture

### Pipeline Flow (LangGraph StateGraph)

```
requirements_analyst → route_after_ra → [web | python] branch

Web branch:
  system_architect(blueprint JSON) → [uiux_designer ∥ backend_developer] → frontend_developer
    → build_verification → (design_enhance → build_verification_2, if ENABLE_DESIGN_ENHANCE)
    → tech_lead → END or rework

Python branch:
  python_developer → python_build_verification → END
```

Routing is driven by `route_after_ra` reading the app type from `architecture_brief`
(no separate classifier node). `ENABLE_DESIGN_ENHANCE` (config.py, env-overridable)
toggles the optional visual-enhancement pass.

### Key Design Principle: Structured Contract (ProjectBlueprint)

All roles communicate through a **single JSON contract** (`contract.py: ProjectBlueprint`). The system_architect produces it; all downstream roles read it. No markdown parsing between roles.

### Files

| File | Purpose |
|------|---------|
| `main.py` | CLI entry; runs pipeline, writes output artifacts |
| `graph.py` | LangGraph StateGraph wiring + routing functions |
| `state.py` | `PipelineState` TypedDict shared across all nodes |
| `contract.py` | `ProjectBlueprint` schema, validators, helpers |
| `config.py` | Provider configs, model assignments per role, attempt limits |
| `nodes/*.py` | One file per AI role (node function) |
| `prompts/*.md` | Prompt templates per role (SYSTEM_PROMPT / USER_PROMPT sections) |
| `utils/llm.py` | Unified LLM call wrapper with multi-provider fallback |
| `utils/parser.py` | Code block parsing, markdown extraction |
| `utils/file_writer.py` | Writes code bundles to disk + start.bat/start.sh |
| `utils/code_quality.py` | Deterministic post-processing fixes for generated `.py` |
| `tests/` | Deterministic pytest regression suite (no API calls) |

### Role Architecture

Each node (`nodes/<role>.py`) follows the pattern:
1. Read from `state["blueprint"]` (structured JSON, not markdown)
2. Build prompt using `utils/parser.load_prompt_sections()` + `.replace()` substitution
3. Call `utils/llm.call_llm()` with the model from `config.AGENT_MODELS`
4. Validate output (structural checks, not LLM-based)
5. Return state updates dict

### Model Assignment (config.py)

Authoritative source is `config.AGENT_MODELS`. Current assignment:

- `requirements_analyst`: claude-sonnet-4-6 (stable, good Chinese comprehension)
- `system_architect`: gpt-5.5 via Responses API (fast, stable structured JSON);
  fallback `deepseek-v4-pro`. `reasoning_effort=medium` (benchmarked faster + cheaper than high)
- `uiux_designer` / `frontend_developer` / `backend_developer`: claude-sonnet-4-6 (code quality)
- `python_developer`: deepseek-v4-pro (does not truncate on large single-file GUIs)
- `tech_lead`: deterministic (no LLM call, rule-based review)

### Code Quality Post-Processing

`utils/code_quality.py` applies deterministic, idempotent fixes to generated `.py` files
(currently: deprecated `datetime.utcnow()` → `datetime.now(timezone.utc)`, wrapping
SQLAlchemy `default=` callables in a lambda). Applied in `backend_developer_node` and in
`write_code_bundle` (covers the Python branch too). Prefer deterministic fixes here over
probabilistic prompt constraints for mechanical, zero-ambiguity issues.

### Tech Stack Defaults (generated output)

- **Web apps**: FastAPI + SQLAlchemy + SQLite (backend) + React 18 + Vite + TypeScript (frontend). SQLite ensures zero external dependencies — output runs with just `python` and `node`.
- **Python GUI**: tkinter or pygame
- **Python CLI**: plain stdlib

### Frontend Two-Phase Generation

Frontend developer splits work into two LLM calls to avoid truncation:
1. `frontend_scaffold.md` → 11 scaffold files (package.json, App.tsx, api.ts, components, etc.)
2. `frontend_pages.md` → all page files based on blueprint.ui_routes

Post-processing: `_fix_common_import_typos()` and `_fill_missing_required()` patch LLM omissions.

### Prompt Template Convention

Prompts in `prompts/*.md` use `# SYSTEM_PROMPT` / `# USER_PROMPT` markers. Variables use `{placeholder}` syntax but are substituted via `.replace()` (not `.format()`), so literal `{` in JSON examples don't need escaping.

## Environment

Requires `.env` with API keys (see `config.PROVIDERS` for which model uses which key):
```
OPENCODEGO_API_KEY=...
CLAUDE_API_KEY=...
PACKYAPI_API_KEY=...
XPLUS_API_KEY=...
DDSHUB_API_KEY=...
MIMO_API_KEY=...
DEEPSEEK_API_KEY=...
```

## Output Structure

Generated projects land in `output/<project_name>/ai_fullstack/`:
- `backend/` — FastAPI project (run with `uvicorn app.main:app`)
- `frontend/` — React+Vite project (run with `npm run dev`)
- `start.bat` / `start.sh` — one-click launch both
- `run_summary.json` — pass/fail, timing, errors
- `README.md` — auto-generated with endpoints and routes
