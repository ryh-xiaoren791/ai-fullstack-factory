"""UIUX Designer：基于 blueprint 输出视觉设计规范（色彩 + 风格）。"""
from pathlib import Path

from config import AGENT_MODELS
from contract import ProjectBlueprint, blueprint_to_text
from state import PipelineState
from utils.llm import call_llm
from utils.parser import load_prompt_sections

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "uiux_designer.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "uiux_designer"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.md"
REQUIRED_HEADINGS = ("## 1. 色彩系统", "## 2. 视觉风格")

_FALLBACK_UI_SPEC = """# UI 设计规范

## 1. 色彩系统
- 主色：`#2563EB`（hover: `#1D4ED8`，浅色背景: `#EFF6FF`）
- 成功色：`#10B981`（浅色: `#ECFDF5`）
- 警告色：`#F59E0B`（浅色: `#FFFBEB`）
- 错误色：`#EF4444`（浅色: `#FEF2F2`）
- 中性色阶：`#0F172A` / `#334155` / `#64748B` / `#94A3B8` / `#E2E8F0` / `#F1F5F9` / `#F8FAFC`

## 2. 视觉风格
清爽白色专业应用，蓝色主色调，适合效率工具和管理类应用。
- 字体：`Inter, system-ui, -apple-system, sans-serif`
- 圆角：按钮/输入框 `8px`，卡片 `12px`，模态框 `16px`
- 阴影：sm `0 1px 2px rgba(15,23,42,0.06), 0 1px 3px rgba(15,23,42,0.1)` / md `0 4px 6px rgba(15,23,42,0.07), 0 2px 4px rgba(15,23,42,0.06)` / lg `0 10px 15px rgba(15,23,42,0.1), 0 4px 6px rgba(15,23,42,0.05)`"""


def _validate_ui_spec(ui_spec: str) -> list[str]:
    issues: list[str] = []
    if not ui_spec.lstrip().startswith("# UI 设计规范"):
        issues.append("未以 `# UI 设计规范` 开头")
    for heading in REQUIRED_HEADINGS:
        if heading not in ui_spec:
            issues.append(f"缺少标题：{heading}")
    return issues


def uiux_designer_node(state: PipelineState) -> dict:
    node_name = "uiux_designer"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    blueprint = state.get("blueprint") or {}
    if not blueprint or not blueprint.get("ui_routes"):
        LAST_ATTEMPT_PATH.write_text(_FALLBACK_UI_SPEC, encoding="utf-8")
        print(f"[{node_name}] 完成（无路由，使用兜底）")
        return {"ui_spec": _FALLBACK_UI_SPEC}

    system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    user_prompt = user_template.replace("{blueprint_json}", blueprint_to_text(blueprint))

    try:
        ui_spec = call_llm(
            AGENT_MODELS["uiux_designer"],
            system_prompt,
            user_prompt,
            role=node_name,
            max_retries=1,
            temperature=0.3,
            max_tokens=8192,
        )
    except Exception as exc:  # noqa: BLE001
        LAST_ATTEMPT_PATH.write_text(_FALLBACK_UI_SPEC, encoding="utf-8")
        print(f"[{node_name}] 完成（LLM 失败，使用兜底）")
        return {"ui_spec": _FALLBACK_UI_SPEC}

    ui_spec = ui_spec.strip()
    title_index = ui_spec.find("# UI 设计规范")
    if title_index != -1:
        ui_spec = ui_spec[title_index:]

    if _validate_ui_spec(ui_spec):
        LAST_ATTEMPT_PATH.write_text(_FALLBACK_UI_SPEC, encoding="utf-8")
        print(f"[{node_name}] 完成（校验失败，使用兜底）")
        return {"ui_spec": _FALLBACK_UI_SPEC}

    LAST_ATTEMPT_PATH.write_text(ui_spec, encoding="utf-8")
    print(f"[{node_name}] 完成")
    return {"ui_spec": ui_spec}
