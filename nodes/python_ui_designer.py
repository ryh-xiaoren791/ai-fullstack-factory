"""Python UI Designer：为 tkinter/pygame 程序选定 GUI 库并输出视觉设计规范。

Web 路线的 uiux_designer 输出 CSS 导向规范（hex + box-shadow），不适用于桌面 GUI。
本节点专为 Python 桌面应用服务：先选库（ttkbootstrap/标准 ttk/customtkinter/pygame），
再给配色、字体、布局，写入 state["ui_spec"] 供 python_developer 落地。
"""
from pathlib import Path
import re

from config import AGENT_MODELS
from state import PipelineState
from utils.llm import call_llm
from utils.parser import load_prompt_sections

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "python_ui_designer.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "python_ui_designer"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.md"
REQUIRED_HEADINGS = ("## 1. GUI 库", "## 3. 色彩系统", "## 4. 字体与排版")

# ui_spec 里「选定库：X」的 X → 规范化框架键（与 python_developer._FRAMEWORK_META/_PKG 对齐）。
# 大小写、别名（如 PyQt5/标准 tkinter）都归一到这套键，下游据此补依赖 + 校验 import。
_LIB_ALIASES = {
    "ttkbootstrap": "ttkbootstrap",
    "tkinter": "tkinter",
    "标准tkinter": "tkinter",
    "标准tkinter+ttk": "tkinter",
    "tkinter+ttk": "tkinter",
    "customtkinter": "customtkinter",
    "pyqt5": "pyqt5",
    "pyqt": "pyqt5",
    "pyside6": "pyside6",
    "pyside": "pyside6",
    "flet": "flet",
    "dearpygui": "dearpygui",
    "pygame": "pygame",
}


def _parse_selected_framework(ui_spec: str) -> str:
    """从 ui_spec 的「选定库：X」行解析出规范化框架键；解析不到返回空串。

    python_ui_designer 在 prose 里选库，但若不回写 state['app_framework']，
    python_developer 会永远兜底 tkinter，导致 prompt 指引/依赖校验与实际生成代码用的库脱节。
    模型常给库名套 markdown（反引号/星号/引号）或加「标准」前缀，故按已知词表做包含匹配，
    且按关键词长度从长到短匹配，避免 customtkinter/ttkbootstrap 被 tkinter 子串误抢。
    """
    m = re.search(r"选定库[:：]\s*(.+)", ui_spec)
    if not m:
        return ""
    cleaned = m.group(1).lower().replace("-", "").replace(" ", "").replace("　", "")
    for kw in sorted(_LIB_ALIASES, key=len, reverse=True):
        if kw in cleaned:
            return _LIB_ALIASES[kw]
    return ""




_FALLBACK_UI_SPEC = """# Python UI 设计规范

## 1. GUI 库
选定库：ttkbootstrap
理由：基于 tkinter 的现代扁平主题，配色统一，落地稳定。
主题：flatly

## 2. 窗口
- 标题：应用主窗口
- 初始尺寸：900x650
- 大小可变：是

## 3. 色彩系统
- 主色：`#2563EB`（hover 加深：`#1D4ED8`）
- 成功色：`#16A34A` / 警告色：`#D97706` / 错误色：`#DC2626`
- 背景色：`#F8FAFC` / 前景文字色：`#0F172A` / 次要文字色：`#64748B`

## 4. 字体与排版
- 字体族：`Microsoft YaHei UI`
- 字号：标题 16pt / 正文 11pt / 辅助 9pt
- 控件内边距：padx=12, pady=6
- 控件外边距：pady=8

## 5. 逐区域布局方案
- 顶部工具栏：功能按钮区，Button 水平排布，pack(side="left", padx=4)
- 主内容区：数据展示/编辑区，Treeview 或 Entry+Button，grid(sticky="nsew")
- 底部状态栏：状态信息展示，Label，pack(side="bottom", fill="x")

## 6. 控件样式要点
- 主按钮用 bootstyle="success"
- 列表行高 28px
- 输入框宽度统一 280px
- 弹窗使用模态 Messagebox"""


def _validate_ui_spec(ui_spec: str) -> list[str]:
    issues: list[str] = []
    if not ui_spec.lstrip().startswith("# Python UI 设计规范"):
        issues.append("未以 `# Python UI 设计规范` 开头")
    for heading in REQUIRED_HEADINGS:
        if heading not in ui_spec:
            issues.append(f"缺少标题：{heading}")
    return issues


def python_ui_designer_node(state: PipelineState) -> dict:
    node_name = "python_ui_designer"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    app_type = state.get("app_type", "python_gui")
    # 所有 Python 程序一律带图形界面：默认 tkinter，绝不用 plain（纯 CLI）。
    app_framework = state.get("app_framework") or "tkinter"
    if app_framework == "plain":  # 兜底：上游若误传 plain，强制改回 GUI 框架
        app_framework = "tkinter"

    system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    blueprint = state.get("blueprint") or {}
    tech = blueprint.get("tech_stack") or {}
    summary = blueprint.get("summary", state.get("user_input", ""))
    modules_list = blueprint.get("modules") or blueprint.get("entities") or []
    modules_text = "\n".join(
        f"- {m.get('name', m) if isinstance(m, dict) else m}" for m in modules_list
    )[:800] or "（SA 未产出模块清单）"
    user_prompt = (
        user_template
        .replace("{user_input}", state["user_input"])
        .replace("{app_type}", app_type)
        .replace("{app_framework}", app_framework)
        .replace("{summary}", str(summary)[:300])
        .replace("{modules}", modules_text)
        .replace("{srs}", state.get("srs", "")[:1500])
    )

    try:
        ui_spec = call_llm(
            AGENT_MODELS["python_ui_designer"],
            system_prompt,
            user_prompt,
            role=node_name,
            max_retries=3,
            temperature=0.3,
            max_tokens=2048,
        )
    except Exception:  # noqa: BLE001
        # 不兜底—— LLM 真的调不通就让异常抛出去，LangGraph 标记失败
        raise RuntimeError(f"[{node_name}] LLM 调用失败（已重试3次），无法产出 UI 设计规范")

    ui_spec = ui_spec.strip()
    title_index = ui_spec.find("# Python UI 设计规范")
    if title_index != -1:
        ui_spec = ui_spec[title_index:]

    if _validate_ui_spec(ui_spec):
        raise RuntimeError(f"[{node_name}] LLM 输出未通过校验（缺少必要标题），无法产出有效 UI 设计规范")

    # 把设计师实际选定的库回写 state，下游 python_developer 据此给对的 prompt 指引 + 依赖/import 校验。
    # 解析不到就保留入参框架（兜底 tkinter），不至于更糟。
    chosen = _parse_selected_framework(ui_spec) or app_framework
    LAST_ATTEMPT_PATH.write_text(ui_spec, encoding="utf-8")
    print(f"[{node_name}] 完成（选定库={chosen}）")
    return {"ui_spec": ui_spec, "app_framework": chosen}
