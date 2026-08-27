"""Generate Python desktop / CLI application code."""
import ast
import re
from pathlib import Path

from config import AGENT_MODELS
from state import PipelineState
from utils.code_output import normalize_code_output
from utils.llm import call_llm
from utils.parser import load_prompt_sections, parse_code_blocks

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "python_developer.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "python_developer"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.md"

_FRAMEWORK_META = {
    "pygame": {
        "imports": "pygame（游戏循环、绘制、音频）",
        "use_case": "游戏、音频可视化、自绘动画",
        "requirements_hint": "requirements.txt 须包含: pygame>=2.5.0",
    },
    "tkinter": {
        "imports": "tkinter（Python 内置，无需安装）",
        "use_case": "GUI 工具、计算器、编辑器",
        "requirements_hint": "tkinter 为内置库，requirements.txt 可为空或省略",
    },
    "ttkbootstrap": {
        "imports": "ttkbootstrap（基于 tkinter 的现代扁平主题库）",
        "use_case": "数据/管理/工具类 GUI（表格、表单、仪表盘）",
        "requirements_hint": "requirements.txt 须包含: ttkbootstrap>=1.10.1",
    },
    "customtkinter": {
        "imports": "customtkinter（圆角卡片、暗色现代外观）",
        "use_case": "展示型现代 GUI（界面较简单时）",
        "requirements_hint": "requirements.txt 须包含: customtkinter>=5.2.0",
    },
    "pyqt5": {
        "imports": "PyQt5（QtWidgets/QtCore/QtGui）",
        "use_case": "功能复杂的桌面应用（多窗口、停靠面板、丰富控件）",
        "requirements_hint": "requirements.txt 须包含: PyQt5>=5.15",
    },
    "pyside6": {
        "imports": "PySide6（Qt for Python 官方绑定）",
        "use_case": "功能复杂的桌面应用（与 PyQt 同级，许可更宽松）",
        "requirements_hint": "requirements.txt 须包含: PySide6>=6.5",
    },
    "flet": {
        "imports": "flet（基于 Flutter 的现代 Python UI）",
        "use_case": "现代美观、响应式布局的桌面/Web 双端界面",
        "requirements_hint": "requirements.txt 须包含: flet>=0.21",
    },
    "dearpygui": {
        "imports": "dearpygui（GPU 加速即时模式 GUI）",
        "use_case": "实时数据面板、工具、绘图密集型界面",
        "requirements_hint": "requirements.txt 须包含: dearpygui>=1.11",
    },
    "plain": {
        "imports": "Python 标准库（os, sys, argparse, pathlib 等）",
        "use_case": "命令行脚本、数据处理、自动化",
        "requirements_hint": "如无第三方依赖，requirements.txt 可省略",
    },
}

# 框架 → PyPI 包名（用于自动补全 requirements.txt；名字写错会导致用户 pip install 失败）
_FRAMEWORK_PKG = {
    "pygame": "pygame>=2.5.0",
    "ttkbootstrap": "ttkbootstrap>=1.10.1",
    "customtkinter": "customtkinter>=5.2.0",
    "pyqt5": "PyQt5>=5.15",
    "pyside6": "PySide6>=6.5",
    "flet": "flet>=0.21",
    "dearpygui": "dearpygui>=1.11",
}
# 不需要第三方依赖的框架（stdlib）
_STDLIB_FRAMEWORKS = {"tkinter", "plain"}

# 以这些关键字开头说明是裸 Python 代码（没有被包在代码块里）
_PY_STARTERS = ("import ", "from ", "class ", "def ", "#!/", "# ", "\"\"\"", "'''")


def _build_rework_feedback(issues: list[dict]) -> str:
    """把返工问题渲染成强制措辞的编号清单（与 web 路线 backend/frontend 同款）。

    每条 `N. [severity] description` + 换行 `→ 修复要求：fix_instruction`，抬头强制逐条修复、
    只动相关代码、不重写已正确部分——配合 _render_prior_python 的现有代码基底，让返工是
    最小修改而非全量重生成（避免恶化上一轮已通过构建/已实现的功能）。
    """
    if not issues:
        return ""
    lines: list[str] = [
        f"你必须逐条修复以下 {len(issues)} 条问题，每条都要有对应的代码改动。"
        "只修改与问题相关的代码，保留上一轮已经正确实现的功能，不要推倒重写。",
        "⚠️ 防回退铁律：这是在一份已通过构建的代码上做返工。**只准做让问题清单变好的最小改动**，"
        "严禁删减/简化已实现且正常的窗口、控件、交互或功能；未在问题清单里点名的部分保持原样。"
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


def _render_prior_python(prior_python_code: str) -> str:
    """返工时把上一轮的 Python 代码原样作为 patch 基底喂回，让 LLM 最小改动而非重写。
    空代码/解析不出文件时返回空串（首轮生成无 prior_code，按需求全新生成）。"""
    if not prior_python_code or not prior_python_code.strip():
        return ""
    try:
        files = parse_code_blocks(prior_python_code)
    except Exception:  # noqa: BLE001
        return ""
    if not files:
        # 裸代码（未包代码块）也可直接作为基底
        return prior_python_code.strip()
    return "\n\n".join(f"```python:{path}\n{body}\n```" for path, body in files.items())


def _wrap_bare_python(text: str, app_framework: str) -> str:
    """
    LLM 有时不加代码块标记直接输出纯 Python。
    这里做三级处理：
      1. 若已有带路径的代码块 → 直接返回
      2. 若有无路径的 ```python 块 → 给第一个加上 :app.py
      3. 若是裸 Python → 整体包成 app.py
    同时补充 requirements.txt（若框架需要且缺失）。
    """
    files = parse_code_blocks(text)
    py_files = {p for p in files if p.endswith(".py")}
    if py_files:
        # 已有 .py 文件，检查是否还需要 requirements.txt
        return _ensure_requirements(text, files, app_framework)

    stripped = text.strip()

    # ── 情况 2：有无路径的 ```python 或 ```py 块 ──
    unnamed_re = re.compile(r"```(?:python|py)\s*\n([\s\S]*?)```", re.MULTILINE)
    matches = list(unnamed_re.finditer(stripped))
    if matches:
        body = matches[0].group(1).rstrip()
        wrapped = f"```python:app.py\n{body}\n```"
        new_files = parse_code_blocks(wrapped)
        return _ensure_requirements(wrapped, new_files, app_framework)

    # ── 情况 3：裸 Python ──
    if stripped.startswith(_PY_STARTERS) or "def " in stripped or "class " in stripped:
        wrapped = f"```python:app.py\n{stripped}\n```"
        new_files = parse_code_blocks(wrapped)
        return _ensure_requirements(wrapped, new_files, app_framework)

    return text


def _ensure_requirements(code_text: str, files: dict, app_framework: str) -> str:
    """如果框架需要第三方包且缺少 requirements.txt，自动补充（用正确的 PyPI 包名）。"""
    has_req = any("requirements" in p.lower() for p in files)
    # 仅 stdlib 框架（tkinter/plain）可无 requirements；其余框架都要确保依赖被写出
    if has_req or app_framework in _STDLIB_FRAMEWORKS:
        return code_text

    pkg = _FRAMEWORK_PKG.get(app_framework)
    if not pkg:
        return code_text

    return code_text + f"\n\n```txt:requirements.txt\n{pkg}\n```"


def _validate_syntax(code: str, file_path: str) -> list[str]:
    try:
        ast.parse(code)
        return []
    except SyntaxError as exc:
        return [f"{file_path} 第 {exc.lineno} 行语法错误：{exc.msg}"]


def _is_truncated(code: str) -> bool:
    """粗判断代码是否被截断（末尾无完整结构）。"""
    stripped = code.rstrip()
    if not stripped:
        return True
    # 末尾是操作符、逗号、点、未闭合括号 → 明显截断
    last_char = stripped[-1]
    if last_char in (".", ",", "(", "[", "{", "+", "-", "=", ":", "\\", "&", "|"):
        return True
    # 末行是未闭合的字符串/注释行开头等也常见，但交给语法检查兜底。
    # 较长文件却没有 if __name__ 入口，极可能是被截断（短脚本可豁免）。
    if len(stripped.splitlines()) > 80 and "if __name__" not in stripped:
        return True
    return False


# 框架 → 期望在代码中出现的 import 关键字（验证 SA/designer 选的库真的被用上）
_FRAMEWORK_IMPORT_HINT = {
    "pygame": "pygame",
    "ttkbootstrap": "ttkbootstrap",
    "customtkinter": "customtkinter",
    "pyqt5": "PyQt5",
    "pyside6": "PySide6",
    "flet": "flet",
    "dearpygui": "dearpygui",
}


def _validate_python_output(code_text: str, app_framework: str) -> list[str]:
    files = parse_code_blocks(code_text)
    issues: list[str] = []

    py_files = {p: c for p, c in files.items() if p.endswith(".py")}
    if not py_files:
        issues.append("未生成任何 Python 文件（.py）。")
        return issues

    truncated = False
    for path, content in py_files.items():
        issues.extend(_validate_syntax(content, path))
        if _is_truncated(content):
            issues.append(f"{path} 代码疑似被截断，请精简功能后重新生成完整版本。")
            truncated = True

    # 截断时 if __name__ 必然缺失，不重复报错
    if not truncated:
        has_main = any("if __name__" in c for c in py_files.values())
        if not has_main:
            issues.append("主文件缺少 if __name__ == '__main__': 入口。")

    # 选定的第三方框架必须真的被 import（否则是选了库却没用，UI 设计白做）
    import_hint = _FRAMEWORK_IMPORT_HINT.get(app_framework)
    if import_hint:
        all_code = "\n".join(py_files.values())
        if import_hint.lower() not in all_code.lower():
            issues.append(f"选用 {app_framework} 框架但代码中未 import {import_hint}。")

    # 第三方框架必须有 requirements.txt 且包名正确，否则用户 pip install 装不上
    issues.extend(_validate_requirements(files, app_framework))

    return issues


def _validate_requirements(files: dict[str, str], app_framework: str) -> list[str]:
    """校验 requirements.txt：第三方框架必须列出且包名拼写正确。"""
    if app_framework in _STDLIB_FRAMEWORKS:
        return []
    pkg_spec = _FRAMEWORK_PKG.get(app_framework)
    if not pkg_spec:
        return []
    pkg_name = re.split(r"[><=]", pkg_spec)[0].strip().lower()
    req_content = ""
    for path, content in files.items():
        if "requirements" in path.lower():
            req_content += "\n" + content
    if not req_content.strip():
        return []  # 缺失会由 _ensure_requirements 自动补全，这里不报
    # 包名归一：忽略大小写和 -/_ 差异（PyPI 视 - 与 _ 等价）
    norm_req = req_content.lower().replace("-", "").replace("_", "")
    norm_pkg = pkg_name.replace("-", "").replace("_", "")
    if norm_pkg not in norm_req:
        return [
            f"requirements.txt 缺少正确的 {app_framework} 包名（应为 '{pkg_name}'，"
            f"检查是否拼写错误如 ttk-bootstrap）。"
        ]
    return []


def _build_prompt(state: PipelineState) -> tuple[str, str]:
    blueprint = state.get("blueprint") or {}
    tech_stack = (blueprint.get("tech_stack") or {}) if isinstance(blueprint, dict) else {}
    app_framework = tech_stack.get("framework") or state.get("app_framework") or "tkinter"
    if app_framework == "plain":  # 强制 GUI：plain（纯 CLI）一律改回 tkinter
        app_framework = "tkinter"
    meta = _FRAMEWORK_META.get(app_framework, _FRAMEWORK_META["tkinter"])
    system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    user_prompt = user_template.format(
        user_input=state["user_input"],
        srs=state["srs"][:2000],
        ui_spec=state.get("ui_spec", "") or "（无专门设计规范，使用 ttkbootstrap + flatly 主题作为默认）",
        app_framework=app_framework,
        framework_imports=meta["imports"],
        framework_use_case=meta["use_case"],
        requirements_hint=meta["requirements_hint"],
    )
    return system_prompt, user_prompt


def python_developer_node(state: PipelineState) -> dict:
    node_name = "python_developer"
    blueprint = state.get("blueprint") or {}
    tech_stack = (blueprint.get("tech_stack") or {}) if isinstance(blueprint, dict) else {}
    app_type = state.get("app_type", "python_gui")
    # 所有 Python 程序一律带图形界面，默认 tkinter，绝不用 plain（纯 CLI）。
    app_framework = tech_stack.get("framework") or state.get("app_framework") or "tkinter"
    if app_framework == "plain":  # 兜底：blueprint/state 若残留 plain，强制改回 GUI
        app_framework = "tkinter"
    print(f"[{node_name}] 开始... framework={app_framework}")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    system_prompt, base_user_prompt = _build_prompt(state)

    # 返工模式（patch）：python_build_verification / quality_reviewer 把上一轮问题写进 pending_issues。
    # 读出 target=python 的问题，用强制措辞反馈 + 把上一轮代码作为 patch 基底喂回，让 LLM 最小改动、
    # 保留已实现的功能，而不是每轮从零重生成（避免恶化已通过部分、分数来回震荡）。与 web 路线一致。
    all_pending = state.get("pending_issues", [])
    rework_issues = [i for i in all_pending if i.get("target") == "python"]
    # 兜底：reviewer 偶把 python 项目的问题误标成 backend/frontend（prompt 通篇 web 示例）。
    # 路由只看 app_type 仍会进 q_python_rework，若按 target 过滤后为空就会带着零反馈盲目重生成、
    # 白烧一轮迭代。此时退化为使用全部 pending_issues，至少让评审意见传达到。
    if not rework_issues and all_pending:
        rework_issues = list(all_pending)
    if rework_issues:
        feedback = _build_rework_feedback(rework_issues)
        prior_code = _render_prior_python(state.get("python_code", ""))
        if prior_code:
            base_user_prompt += (
                "\n\n## 返工模式：上一轮的代码（在此基础上最小改动）\n"
                "下面是上一轮的完整代码，**只针对下列问题做最小必要修改**，保留其余已正确的实现：\n"
                f"{prior_code}\n"
            )
        base_user_prompt += (
            "\n\n## 上一轮发现的问题（逐条修复，产出完整可运行代码）\n"
            f"{feedback}"
        )

    last_code = ""
    last_issues: list[str] = []

    for attempt in range(2):
        user_prompt = base_user_prompt
        if attempt > 0 and last_issues:
            issue_text = "\n".join(f"- {issue}" for issue in last_issues)
            user_prompt += (
                "\n\n上一次生成的代码存在以下问题。请**精简功能实现**（可减少动画、样式细节、可选功能），"
                "确保核心功能完整且代码不被截断，`if __name__ == '__main__':` 必须出现在文件末尾：\n"
                f"{issue_text}"
            )

        try:
            raw_code = call_llm(
                AGENT_MODELS["python_developer"],
                system_prompt,
                user_prompt,
                role=node_name,
                max_retries=1,
                temperature=0.2,
                max_tokens=16000,
                timeout=300,  # 16000-token 长输出，对齐 SA/reviewer，避免 120s 默认在生成中途腰斩触发整轮重试
            )
        except Exception as exc:
            errors = list(state["errors"])
            errors.append(f"Python 代码生成失败：{exc}")
            print(f"[{node_name}] 完成")
            return {"python_code": last_code, "errors": errors}

        python_code = normalize_code_output(raw_code)
        python_code = _wrap_bare_python(python_code, app_framework)
        LAST_ATTEMPT_PATH.write_text(python_code, encoding="utf-8")
        last_code = python_code
        last_issues = _validate_python_output(python_code, app_framework)

        if not last_issues:
            print(f"[{node_name}] 完成")
            return {"python_code": python_code}

    errors = list(state["errors"])
    errors.append("Python 代码生成未通过校验。")
    errors.extend(last_issues)
    print(f"[{node_name}] 完成")
    return {"python_code": last_code, "errors": errors}
