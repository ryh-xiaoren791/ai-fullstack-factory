"""第十三次会话新增：Python UI 设计师角色 + GUI 依赖确定性防线 的回归测试。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ───────────── python_ui_designer 节点 ─────────────

def test_plain_framework_forced_to_gui(monkeypatch):
    """硬约束：所有 Python 程序一律带 GUI。即便上游残留 app_framework='plain'（旧 CLI 路径），
    也不再跳过 UI 设计，而是强制改回 GUI 框架并正常设计。守护「不生成纯命令行程序」不变量。"""
    import nodes.python_ui_designer as uid
    spec = (
        "# Python UI 设计规范\n\n"
        "## 1. GUI 库\n选定库：`ttkbootstrap`\n理由：现代外观。\n\n"
        "## 2. 窗口\n标题：批量重命名工具\n初始尺寸：900x650\n大小可变：是\n\n"
        "## 3. 色彩系统\n主色 #1f6aa5。\n\n"
        "## 4. 字体与排版\n标题 24pt。\n"
    )
    calls = {"n": 0}

    def fake(*a, **k):
        calls["n"] += 1
        return spec

    monkeypatch.setattr(uid, "call_llm", fake)
    out = uid.python_ui_designer_node({
        "user_input": "做一个批量重命名工具",
        "app_type": "python_gui",   # 已被 RA 的 _force_gui 归一化
        "app_framework": "plain",   # 残留 plain 必须被强制改回 GUI，而非跳过设计
        "srs": "需求",
    })
    assert calls["n"] == 1, "不再跳过 UI 设计——必须真的为 GUI 设计规范"
    assert out["ui_spec"].strip()                       # 有设计规范产出
    assert out.get("app_framework") not in ("", "plain", None)  # 框架是 GUI 库


def test_validate_ui_spec_accepts_wellformed():
    from nodes.python_ui_designer import _validate_ui_spec, _FALLBACK_UI_SPEC
    assert _validate_ui_spec(_FALLBACK_UI_SPEC) == []


def test_validate_ui_spec_flags_missing_headings():
    from nodes.python_ui_designer import _validate_ui_spec
    issues = _validate_ui_spec("# 错误标题\n随便写点")
    assert any("开头" in i for i in issues)
    assert any("GUI 库" in i for i in issues)


def test_fallback_spec_is_wellformed_and_picks_library():
    """兜底规范本身必须合法且明确选了一个库（保证 python_developer 总有方向）。"""
    from nodes.python_ui_designer import _FALLBACK_UI_SPEC, _validate_ui_spec
    assert _validate_ui_spec(_FALLBACK_UI_SPEC) == []
    assert "选定库：" in _FALLBACK_UI_SPEC


def test_gui_node_propagates_chosen_framework_to_state(monkeypatch):
    """端到端实跑发现的核心 bug 守护：设计师选的库（含反引号包裹）必须回写 state['app_framework']，
    否则 python_developer 永远兜底 tkinter。用桩 LLM 返回真实格式的 ui_spec 验证。"""
    import nodes.python_ui_designer as uid
    spec = (
        "# Python UI 设计规范\n\n"
        "## 1. GUI 库\n选定库：`customtkinter`\n理由：现代外观。\n\n"
        "## 2. 窗口\n标题：番茄钟\n初始尺寸：900x650\n大小可变：是\n\n"
        "## 3. 色彩系统\n主色 #1f6aa5。\n\n"
        "## 4. 字体与排版\n标题 24pt。\n"
    )
    monkeypatch.setattr(uid, "call_llm", lambda *a, **k: spec)
    out = uid.python_ui_designer_node({
        "user_input": "做个番茄钟", "app_type": "python_gui",
        "app_framework": "tkinter", "srs": "需求",
    })
    assert out.get("app_framework") == "customtkinter", "设计师选的库必须传到 developer"
    assert "customtkinter" in out["ui_spec"]


def test_python_developer_prompt_forces_plain_to_gui():
    """硬约束兜底：python_developer 构建 prompt 时，state 残留 app_framework='plain' 也要改回 tkinter，
    绝不按 plain（纯 CLI）的元数据提示生成命令行程序。"""
    from nodes.python_developer import _build_prompt, _FRAMEWORK_META
    _, user_prompt = _build_prompt({
        "user_input": "重命名工具", "srs": "需求", "app_framework": "plain",
    })
    # plain 的 use_case 提示不应出现；tkinter 的框架提示应被注入
    assert _FRAMEWORK_META["tkinter"]["imports"] in user_prompt


# ───────────── GUI 依赖确定性防线 ─────────────

def test_ttkbootstrap_import_adds_dependency():
    from utils.code_quality import ensure_gui_requirements
    out = ensure_gui_requirements({
        "app.py": "import ttkbootstrap as ttk\nprint(1)",
        "requirements.txt": "",
    })
    assert "ttkbootstrap>=1.10.1" in out["requirements.txt"]


def test_customtkinter_from_import_adds_dependency():
    from utils.code_quality import ensure_gui_requirements
    out = ensure_gui_requirements({"app.py": "from customtkinter import CTk\nx=1"})
    # 没有 requirements.txt 时应新建一条
    assert "customtkinter>=5.2.0" in out["requirements.txt"]


def test_stdlib_tkinter_adds_nothing():
    """标准库 tkinter/ttk 不需要任何第三方依赖，requirements 应保持不变。"""
    from utils.code_quality import ensure_gui_requirements
    out = ensure_gui_requirements({
        "app.py": "import tkinter as tk\nfrom tkinter import ttk\nx=1",
        "requirements.txt": "",
    })
    assert out["requirements.txt"] == ""


def test_gui_requirements_idempotent():
    """已 pin 的库不应被重复追加（幂等）。"""
    from utils.code_quality import ensure_gui_requirements
    files = {"app.py": "import ttkbootstrap\n", "requirements.txt": "ttkbootstrap>=1.10.1\n"}
    out = ensure_gui_requirements(files)
    assert out["requirements.txt"].count("ttkbootstrap") == 1


def test_gui_requirements_preserves_existing_version():
    """已有任意 ttkbootstrap 行（即使版本不同）就不动，避免覆盖用户/LLM 的选择。"""
    from utils.code_quality import ensure_gui_requirements
    files = {"app.py": "import ttkbootstrap\n", "requirements.txt": "ttkbootstrap==1.9.0\n"}
    out = ensure_gui_requirements(files)
    assert out["requirements.txt"].count("ttkbootstrap") == 1
    assert "1.9.0" in out["requirements.txt"]


def test_no_py_files_noop():
    from utils.code_quality import ensure_gui_requirements
    files = {"requirements.txt": "requests\n"}
    assert ensure_gui_requirements(files) == files


# ───────────── ttkbootstrap 控件命名分歧（运行时 AttributeError，py_compile 查不出）─────────────

def test_ttkbootstrap_panedwindow_renamed_when_imported():
    """文件 import ttkbootstrap 时，ttk.PanedWindow 应改成 ttk.Panedwindow。"""
    from utils.code_quality import fix_ttkbootstrap_widgets
    src = "import ttkbootstrap as ttk\np = ttk.PanedWindow(root, orient='horizontal')"
    out = fix_ttkbootstrap_widgets(src)
    assert "ttk.Panedwindow(" in out
    assert "ttk.PanedWindow(" not in out


def test_ttkbootstrap_rename_respects_alias():
    """别名不是 ttk 时也要正确处理。"""
    from utils.code_quality import fix_ttkbootstrap_widgets
    src = "import ttkbootstrap as tb\nx = tb.PanedWindow(root)"
    assert "tb.Panedwindow(" in fix_ttkbootstrap_widgets(src)


def test_stdlib_tkinter_panedwindow_untouched():
    """标准库 tkinter.ttk 里 PanedWindow 合法，绝不能误伤。"""
    from utils.code_quality import fix_python_source
    src = "from tkinter import ttk\np = ttk.PanedWindow(root)"
    assert "ttk.PanedWindow(" in fix_python_source(src)


def test_ttkbootstrap_rename_idempotent():
    from utils.code_quality import fix_ttkbootstrap_widgets
    src = "import ttkbootstrap as ttk\np = ttk.PanedWindow(root)"
    once = fix_ttkbootstrap_widgets(src)
    assert fix_ttkbootstrap_widgets(once) == once


# ───────────── 图接线 ─────────────

def test_python_branch_routes_through_ui_designer():
    """SA 识别出 python 应用后，web/python 分叉处应先进 python_ui_designer。"""
    from graph import route_after_sa
    state = {"blueprint": {"tech_stack": {"app_type": "python_gui", "framework": "tkinter"}}}
    assert route_after_sa(state) == "python_ui_designer"


def test_web_branch_unchanged():
    from graph import route_after_ra
    assert route_after_ra({"architecture_brief": "应用类型：web"}) == "system_architect"


def test_python_ui_designer_model_resolves():
    """新角色的模型必须能在 PROVIDERS 中找到归属。"""
    import config
    from utils.llm import _resolve_provider
    _resolve_provider(config.AGENT_MODELS["python_ui_designer"])


# ───────────── 自由技术栈（PyQt5/PySide6/flet/dearpygui）+ 可运行保障 ─────────────

def test_qt_framework_requirements_autofilled():
    """选 PyQt5 但没写 requirements 时，_ensure_requirements 应自动补正确包名。"""
    from nodes.python_developer import _ensure_requirements
    code = "```python:app.py\nfrom PyQt5.QtWidgets import QApplication\n```"
    out = _ensure_requirements(code, {"app.py": "x"}, "pyqt5")
    assert "PyQt5>=5.15" in out


def test_all_free_frameworks_have_pkg_and_meta():
    """白名单里每个非 stdlib 框架都必须有包名映射和元数据（否则下游拿不到依赖提示）。"""
    from nodes.python_developer import _FRAMEWORK_META, _FRAMEWORK_PKG, _STDLIB_FRAMEWORKS
    for fw in _FRAMEWORK_META:
        if fw in _STDLIB_FRAMEWORKS:
            continue
        assert fw in _FRAMEWORK_PKG, f"{fw} 缺 PyPI 包名映射"


def test_wrong_pkg_name_flagged():
    """requirements 写了但框架包名缺失（如只写 requests）应被校验拦截。"""
    from nodes.python_developer import _validate_requirements
    files = {"app.py": "import flet", "requirements.txt": "requests\n"}
    assert _validate_requirements(files, "flet"), "应报缺 flet 包"


def test_framework_import_must_be_used():
    """选了 dearpygui 却没 import，应报『选了库没用』。"""
    from nodes.python_developer import _validate_python_output
    code = "```python:app.py\nimport tkinter as tk\nif __name__=='__main__':\n    pass\n```"
    issues = _validate_python_output(code, "dearpygui")
    assert any("dearpygui" in i for i in issues)


def test_truncation_long_file_without_main():
    from nodes.python_developer import _is_truncated
    assert _is_truncated("\n".join(f"a={i}" for i in range(90)))
    assert not _is_truncated("print('hi')")


def test_ttk_padding_static_detection():
    """容器无显示时冒烟跳过，padding 误用必须靠静态正则兜底拦截。"""
    from nodes.python_build_verification import _TTK_PADDING_RE
    assert _TTK_PADDING_RE.search("ttk.Entry(root, padding=5)")
    assert _TTK_PADDING_RE.search("ttk.Combobox(\n  root,\n  padding=(2,4))")
    assert not _TTK_PADDING_RE.search("ttk.Frame(root, padding=8)")
    assert not _TTK_PADDING_RE.search("ttk.LabelFrame(root, padding=8)")


def test_qt_imports_autofilled_by_code_quality():
    """code_quality 的 GUI 依赖防线也要覆盖 Qt 系。"""
    from utils.code_quality import ensure_gui_requirements
    out = ensure_gui_requirements({"app.py": "from PySide6.QtWidgets import QApplication\n"})
    assert "PySide6>=6.5" in out["requirements.txt"]


# ───────────── 框架选择回写 state（设计师选的库要传到 developer）─────────────

def test_parse_selected_framework_variants():
    from nodes.python_ui_designer import _parse_selected_framework
    assert _parse_selected_framework("选定库：ttkbootstrap") == "ttkbootstrap"
    assert _parse_selected_framework("选定库: PyQt5") == "pyqt5"
    assert _parse_selected_framework("选定库：标准 tkinter+ttk") == "tkinter"
    assert _parse_selected_framework("选定库：pygame（自绘）") == "pygame"
    assert _parse_selected_framework("选定库：PySide6") == "pyside6"
    assert _parse_selected_framework("没有这一行") == ""
    # 模型实际输出常给库名套 markdown 包裹（端到端实跑发现的真实格式），必须能解析：
    assert _parse_selected_framework("选定库：`customtkinter`") == "customtkinter"
    assert _parse_selected_framework("选定库：**ttkbootstrap**") == "ttkbootstrap"
    # customtkinter 含子串 tkinter，长度优先匹配确保不被误判成 tkinter：
    assert _parse_selected_framework("选定库：`customtkinter` 现代外观") == "customtkinter"


def test_fallback_spec_parses_to_a_known_framework():
    """兜底规范必须能解析出一个 _FRAMEWORK_PKG/_STDLIB 认识的框架键。"""
    from nodes.python_ui_designer import _parse_selected_framework, _FALLBACK_UI_SPEC
    from nodes.python_developer import _FRAMEWORK_META
    fw = _parse_selected_framework(_FALLBACK_UI_SPEC)
    assert fw in _FRAMEWORK_META


# ───────────── CLI / plain 运行期冒烟（旧实现只 py_compile，import 崩溃漏过）─────────────

def test_cli_smoke_flags_import_error(tmp_path):
    from nodes.python_build_verification import _cli_smoke_run
    f = tmp_path / "app.py"
    f.write_text("import definitely_not_a_real_pkg_zzz\n", encoding="utf-8")
    issues = _cli_smoke_run(f)
    assert issues and issues[0]["severity"] == "high"
    assert issues[0]["target"] == "python"


def test_cli_smoke_clean_with_input_does_not_hang(tmp_path):
    """import-only 冒烟不进入 __main__，所以 main() 里的 input() 不会被触发而卡死。"""
    from nodes.python_build_verification import _cli_smoke_run
    f = tmp_path / "app.py"
    f.write_text(
        "import argparse\n"
        "def main():\n    x = input('name? ')\n    print(x)\n"
        "if __name__ == '__main__':\n    main()\n",
        encoding="utf-8",
    )
    assert _cli_smoke_run(f) == []


def test_pick_entry_prefers_main_over_helper(tmp_path):
    from nodes.python_build_verification import _pick_entry_file
    (tmp_path / "config.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "main.py").write_text(
        "if __name__ == '__main__':\n    print('hi')\n", encoding="utf-8"
    )
    pick = _pick_entry_file(tmp_path)
    assert pick is not None and pick.name == "main.py"


def test_pick_entry_uses_dunder_main_when_no_standard_name(tmp_path):
    from nodes.python_build_verification import _pick_entry_file
    (tmp_path / "aaa_helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "zzz_entry.py").write_text(
        "if __name__ == '__main__':\n    pass\n", encoding="utf-8"
    )
    pick = _pick_entry_file(tmp_path)
    assert pick is not None and pick.name == "zzz_entry.py"


# ───────────── Python 返工 patch 模式 + 误标兜底 ─────────────

def test_python_rework_feedback_forceful_and_numbered():
    from nodes.python_developer import _build_rework_feedback
    out = _build_rework_feedback([
        {"severity": "high", "description": "启动崩溃", "fix_instruction": "修 init"},
        {"description": "无类名"},
    ])
    assert "逐条修复" in out and "保留" in out
    assert "1. [high] 启动崩溃" in out and "→ 修复要求：修 init" in out
    assert "2. 无类名" in out
    assert _build_rework_feedback([]) == ""


def test_render_prior_python_codeblock_and_bare():
    from nodes.python_developer import _render_prior_python
    cb = _render_prior_python("```python:app.py\nprint(1)\n```")
    assert "app.py" in cb and "print(1)" in cb
    assert "import x" in _render_prior_python("import x\ny=1")  # 裸代码也作基底
    assert _render_prior_python("") == "" and _render_prior_python("   ") == ""


def test_python_rework_falls_back_when_target_mislabeled(monkeypatch):
    """reviewer 把 python 问题误标 backend/frontend 时，过滤后为空应退化为用全部 pending_issues，
    而不是带零反馈盲目重生成。用桩 call_llm 捕获最终 prompt 验证反馈确实被带上。"""
    import nodes.python_developer as pd
    captured = {}

    def fake_call_llm(model, system, user, **kw):
        captured["user"] = user
        return "```python:app.py\nif __name__=='__main__':\n    print('x')\n```"

    monkeypatch.setattr(pd, "call_llm", fake_call_llm)
    state = {
        "user_input": "做个工具", "srs": "需求", "ui_spec": "",
        "app_type": "python_cli", "app_framework": "plain",
        "python_code": "```python:app.py\nprint('old')\n```",
        "pending_issues": [
            {"target": "backend", "severity": "high",
             "description": "命令行参数解析有误", "fix_instruction": "修 argparse"},
        ],
    }
    pd.python_developer_node(state)
    # 误标成 backend 的问题也应出现在返工 prompt 里（兜底生效）
    assert "命令行参数解析有误" in captured["user"]
    # 且把上一轮代码作为 patch 基底带上
    assert "print('old')" in captured["user"]


# ───────────── 应用内配置约束（prompt 内容守护） ─────────────

def test_python_developer_prompt_has_in_app_config_constraint():
    """python_developer.md 必须含「默认开箱即用 + 应用内可改」硬约束：首启零配置走免 key
    默认源就能用，需 key 服务做成可选升级，配置应用内改+本地持久化+不弹阻塞 modal。
    锁死该约束不被后续编辑误删。"""
    text = (ROOT / "prompts" / "python_developer.md").read_text(encoding="utf-8")
    # 核心：默认开箱即用
    assert "默认开箱即用" in text
    assert "首启零配置即可用" in text
    assert "免 key" in text                         # 默认走免 key 公共数据源
    # 可选升级而非唯一通路（避免「不填 key 就完全不可用」）
    assert "升级" in text
    assert "不填也能用" in text
    # 应用内可改 + 立即生效 + 持久化 + 不阻塞 + 不硬编码
    assert "立即生效" in text
    assert "config.json" in text                    # 本地持久化
    assert "modal" in text                          # 禁止启动弹阻塞 modal


def test_quality_reviewer_prompt_checks_in_app_config():
    """quality_reviewer.md 的 UX 维度要检查「首启零配置可用 + 应用内可改」。"""
    text = (ROOT / "prompts" / "quality_reviewer.md").read_text(encoding="utf-8")
    assert "零配置就能跑通核心功能" in text
    assert "在应用内修改" in text
    assert "用户体验" in text



