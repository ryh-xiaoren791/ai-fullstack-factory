"""Backend Developer：读 blueprint 生成后端项目代码。

设计原则：
- 输入是结构化 blueprint，按 tech_stack.backend 决定技术栈
- 不硬编码任何框架专属验证，只检查"有没有生成文件"
- 失败时让 LLM 重试
"""
import json
import re
from pathlib import Path

from config import AGENT_MODELS, NODE_ATTEMPT_LIMITS
from contract import (
    ProjectBlueprint,
    blueprint_to_text,
    required_backend_files,
)
from state import PipelineState
from utils.code_output import normalize_code_output
from utils.code_quality import fix_code_files
from utils.llm import call_llm
from utils.parser import parse_code_blocks

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "backend_developer.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "backend_developer"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.md"


def _render_code_bundle(files: dict[str, str]) -> str:
    lines: list[str] = []
    lang_map = {".py": "python", ".txt": "txt", ".sql": "sql", ".md": "md", ".js": "js", ".ts": "ts", ".json": "json"}
    for file_path, content in files.items():
        ext = Path(file_path).suffix
        language = lang_map.get(ext, "txt")
        lines.extend([f"```{language}:{file_path}", content.strip(), "```", ""])
    return "\n".join(lines).strip()


def _validate_backend_output(code_text: str, blueprint: ProjectBlueprint) -> list[str]:
    """只检查最小必需文件是否存在，不做框架专属验证。"""
    files = parse_code_blocks(code_text)
    if not files:
        return ["后端代码为空，未生成任何文件"]
    required = required_backend_files(blueprint)
    missing = [f for f in required if f not in files]
    if missing:
        return [f"缺少入口文件：{', '.join(missing)}"]
    return []


def _backend_view(blueprint: ProjectBlueprint) -> str:
    """保留 backend 需要的字段：tech_stack（含结构化能力字段）+ entities + endpoints + services。"""
    tech = blueprint.get("tech_stack") or {}
    view = {
        "tech_stack": {
            "backend": tech.get("backend", "fastapi+sqlite"),
            "database": tech.get("database", "sqlite"),
            "realtime": tech.get("realtime", "none"),
            "background_tasks": tech.get("background_tasks", "none"),
            "file_storage": tech.get("file_storage", "none"),
        },
        "entities": blueprint.get("entities") or [],
        "endpoints": blueprint.get("endpoints") or [],
    }
    if blueprint.get("services"):
        view["services"] = blueprint["services"]
    return json.dumps(view, ensure_ascii=False, indent=2)


def _build_rework_feedback(issues: list[dict]) -> str:
    """把返工问题渲染成强制措辞的编号清单（与 frontend_developer 同款风格）。

    每条 `N. [severity] description` + 换行 `→ 修复要求：fix_instruction`，
    抬头强制逐条修复、只动相关代码、不重写已正确部分——配合 _render_prior_backend
    的现有代码基底，让返工是最小修改而非全量重生成（避免恶化已通过的部分）。
    """
    if not issues:
        return ""
    lines: list[str] = [
        f"你必须逐条修复以下 {len(issues)} 条问题，每条都要有对应的代码改动。"
        "只修改与问题相关的代码，不要重写已经正确的文件。",
        "⚠️ 防回退铁律：这是在一份已通过构建的代码上做返工。**只准做让问题清单变好的最小改动**，"
        "严禁删减/简化已实现且正常的接口、字段、校验或功能；未在问题清单里点名的文件保持原样。"
        "返工后的整体功能与正确性必须 ≥ 上一轮，绝不能为修一个问题而让别处倒退。",
        "",
    ]
    for idx, item in enumerate(issues, 1):
        severity = item.get("severity", "")
        description = (item.get("description") or "").strip()
        tag = f"[{severity}] " if severity else ""
        lines.append(f"{idx}. {tag}{description}".rstrip())
        fix = (item.get("fix_instruction") or "").strip()
        if fix:
            lines.append(f"   → 修复要求：{fix}")
    return "\n".join(lines)


def _render_prior_backend(prior_backend_code: str) -> str:
    """返工时把上一轮已通过构建的后端代码原样作为 patch 基底喂回，
    让 LLM 在现有代码上最小改动而非推倒重写。空代码或解析失败返回空串。"""
    if not prior_backend_code or not prior_backend_code.strip():
        return ""
    try:
        files = parse_code_blocks(prior_backend_code)
    except Exception:  # noqa: BLE001
        return ""
    if not files:
        return ""
    return _render_code_bundle(files)


def _build_prompt(blueprint: ProjectBlueprint, rework_feedback: str, prior_code: str = "") -> tuple[str, str]:
    from utils.parser import load_prompt_sections
    from utils.prompt_trim import trim_stack_sections

    system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    # 只保留当前后端技术栈对应的实现规范小节，去掉 express/django 等用不到的分支，省 token
    backend_stack = (blueprint.get("tech_stack") or {}).get("backend", "fastapi+sqlite")
    system_prompt = trim_stack_sections(system_prompt, "技术栈实现规范", backend_stack)
    hint_files = "\n".join(f"- {f}" for f in required_backend_files(blueprint))
    user_prompt = (
        user_template
        .replace("{blueprint_json}", _backend_view(blueprint))
        .replace("{required_files}", hint_files)
        .replace("{current_code}", prior_code or "（无）")
        .replace("{rework_feedback}", rework_feedback or "（无）")
    )
    return system_prompt, user_prompt


def backend_developer_node(state: PipelineState) -> dict:
    node_name = "backend_developer"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    blueprint = state.get("blueprint") or {}
    if not blueprint:
        errors = list(state["errors"])
        errors.append("backend_developer 收到空 blueprint")
        return {"backend_code": "", "errors": errors}

    rework_feedback = ""
    prior_code = ""
    if state.get("pending_issues"):
        backend_issues = [i for i in state["pending_issues"] if i.get("target") == "backend"]
        if backend_issues:
            rework_feedback = _build_rework_feedback(backend_issues)
            # patch 模式：把上一轮已通过构建的后端代码喂回，让 LLM 最小改动而非推倒重写
            prior_code = _render_prior_backend(state.get("backend_code", ""))

    last_code = ""
    last_issues: list[str] = []
    max_attempts = NODE_ATTEMPT_LIMITS["backend_developer"]
    for attempt in range(max_attempts):
        feedback = rework_feedback
        if attempt > 0 and last_issues:
            feedback = (feedback + "\n" if feedback else "") + "\n".join(f"- {issue}" for issue in last_issues)
        system_prompt, user_prompt = _build_prompt(blueprint, feedback, prior_code)

        try:
            raw = call_llm(
                AGENT_MODELS["backend_developer"],
                system_prompt,
                user_prompt,
                role=node_name,
                max_retries=1,
                temperature=0.1,
                max_tokens=16000,
                timeout=300,  # 16000-token 长输出，对齐 SA/reviewer，避免 120s 默认在生成中途腰斩触发整轮重试
            )
        except Exception as exc:  # noqa: BLE001
            # 不能在首次异常就早返回——那样 last_code 还是空串、且白白放弃了剩余重试次数，
            # 直接吐出空 backend_code 骗过下游。改为记录异常、继续重试循环，
            # 仅当所有尝试都耗尽后才在循环外带错误返回。
            last_issues = [f"backend_developer LLM 调用失败：{exc}"]
            print(f"[{node_name}] LLM 调用失败：{exc}（继续重试）")
            continue

        backend_code = _render_code_bundle(fix_code_files(parse_code_blocks(normalize_code_output(raw))))
        LAST_ATTEMPT_PATH.write_text(backend_code, encoding="utf-8")
        last_code = backend_code
        last_issues = _validate_backend_output(backend_code, blueprint)
        if not last_issues:
            print(f"[{node_name}] 完成")
            return {"backend_code": backend_code}

    errors = list(state["errors"])
    errors.append("backend_developer 输出未通过校验")
    errors.extend(last_issues)
    print(f"[{node_name}] 完成（带错误）")
    return {"backend_code": last_code, "errors": errors}
