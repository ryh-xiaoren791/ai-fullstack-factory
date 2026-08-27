"""System Architect: 把 SRS 翻译成结构化 ProjectBlueprint JSON。

设计原则：
- SA 只做"图纸"，不写代码、不设计 UI、不解析 markdown
- 主模型失败时自动切换 fallback 模型，两个模型都失败才走兜底
"""
from pathlib import Path

from config import AGENT_MODELS
from contract import (
    BlueprintValidationError,
    ProjectBlueprint,
    blueprint_to_text,
    parse_blueprint,
)
from state import PipelineState
from utils.llm import call_llm
from utils.parser import load_prompt_sections

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "system_architect.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "system_architect"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.json"


def _build_minimal_blueprint(user_input: str) -> ProjectBlueprint:
    """两个模型都失败时的最后兜底——只保证流水线不崩溃。"""
    return {
        "tech_stack": {
            "app_type": "web",
            "backend": "fastapi+sqlite",
            "frontend": "react+vite+ts",
            "runtime_notes": "SQLite 文件数据库，启动时自动建表",
        },
        "summary": (user_input or "通用 web 应用")[:120],
        "entities": [
            {
                "name": "Item",
                "table": "items",
                "fields": [
                    {"name": "id", "type": "int", "primary_key": True},
                    {"name": "name", "type": "str"},
                    {"name": "created_at", "type": "datetime"},
                ],
            }
        ],
        "endpoints": [
            {
                "method": "GET",
                "path": "/health",
                "auth_required": False,
                "description": "健康检查",
                "request_schema": {},
                "response_schema": {"status": "str"},
                "error_codes": [],
                "handler_module": "health",
            },
            {
                "method": "GET",
                "path": "/api/items",
                "auth_required": False,
                "description": "列出条目",
                "request_schema": {},
                "response_schema": {"data": "list"},
                "error_codes": [500],
                "handler_module": "items",
            },
        ],
        "ui_routes": [
            {
                "path": "/",
                "page": "ItemListPage",
                "page_kind": "list",
                "bound_endpoints": ["GET /api/items"],
                "auth_required": False,
                "title": "条目列表",
            }
        ],
    }


def _try_generate(model: str, system_prompt: str, user_prompt: str, node_name: str) -> "tuple[ProjectBlueprint | None, str]":
    """用指定模型尝试生成 blueprint，返回 (blueprint, error_msg)。"""
    last_error = ""
    for attempt in range(2):
        prompt_to_send = user_prompt
        if last_error:
            prompt_to_send += (
                "\n\n上一次输出未通过校验，请基于以下错误整体重写 JSON："
                f"\n- {last_error}"
                "\n注意：第一个字符必须是 {，禁止围栏代码块或解释文字。"
            )
        try:
            raw = call_llm(
                model,
                system_prompt,
                prompt_to_send,
                role=node_name,
                max_retries=2,
                temperature=0.1,
                max_tokens=8000,
                timeout=300,
            )
        except Exception as exc:  # noqa: BLE001
            last_error = f"LLM 调用失败：{exc}"
            continue

        # 模型名可能含 provider 前缀（如 xplus/claude-opus-4-8），/ 不能进文件名
        safe_model = model.replace("/", "_").replace("-", "_").replace(".", "_")
        attempt_path = ATTEMPT_DIR / f"sa_{safe_model}_attempt{attempt + 1}.json"
        attempt_path.write_text(raw, encoding="utf-8")

        try:
            blueprint = parse_blueprint(raw)
            return blueprint, ""
        except BlueprintValidationError as exc:
            last_error = str(exc)

    return None, last_error


def system_architect_node(state: PipelineState) -> dict:
    node_name = "system_architect"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    user_prompt = (
        user_template
        .replace("{user_input}", state["user_input"])
        .replace("{architecture_brief}", state.get("architecture_brief") or state.get("srs", ""))
    )

    primary_model = AGENT_MODELS["system_architect"]
    fallback_model = AGENT_MODELS.get("system_architect_fallback")

    blueprint, error = _try_generate(primary_model, system_prompt, user_prompt, node_name)

    if blueprint is None and fallback_model and fallback_model != primary_model:
        print(f"[{node_name}] 主模型失败，切换到 fallback: {fallback_model}")
        blueprint, error = _try_generate(fallback_model, system_prompt, user_prompt, node_name)

    if blueprint is not None:
        LAST_ATTEMPT_PATH.write_text(blueprint_to_text(blueprint), encoding="utf-8")
        print(f"[{node_name}] 完成")
        return {
            "blueprint": blueprint,
            "app_type": blueprint["tech_stack"].get("app_type", "web"),
            "app_framework": blueprint["tech_stack"].get(
                "framework",
                blueprint["tech_stack"].get("backend", "")
                + ("+" + blueprint["tech_stack"].get("frontend", "") if blueprint["tech_stack"].get("frontend") else ""),
            ),
        }

    print(f"[{node_name}] 所有模型均失败，使用最小兜底蓝图")
    fallback = _build_minimal_blueprint(state["user_input"])
    LAST_ATTEMPT_PATH.write_text(blueprint_to_text(fallback), encoding="utf-8")
    errors = list(state["errors"])
    errors.append(f"system_architect 未能产出合法 blueprint，使用最小兜底：{error}")
    return {
        "blueprint": fallback,
        "app_type": "web",
        "app_framework": "fastapi+sqlite",
        "errors": errors,
    }
