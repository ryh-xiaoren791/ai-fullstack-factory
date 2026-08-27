"""第十二次会话优化的回归测试：tech_lead 假阳性修复、条件返工、prompt 裁剪、UIUX 设计通道。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ───────────── tech_lead 假阳性修复 ─────────────

def test_path_shape_param_name_agnostic():
    """/articles/{id} 与 /articles/:articleId 应视为同一形状（修死循环假阳性）。"""
    from nodes.tech_lead import _path_shape
    assert _path_shape("/articles/{id}") == _path_shape("/articles/:articleId")
    assert _path_shape("/users/{userId}/posts/{postId}") == _path_shape("/users/:a/posts/:b")
    # 不同静态段不能混为一谈
    assert _path_shape("/articles/{id}") != _path_shape("/users/{id}")


def test_react_route_extraction_matches_renamed_param():
    """前端用 :articleId，blueprint 用 {id}，不应再误报缺路由。"""
    from nodes.tech_lead import _extract_react_route_paths, _path_shape
    app = '<Route path="/" /><Route path="/articles/:articleId" element={<X/>} />'
    shapes = _extract_react_route_paths(app)
    assert _path_shape("/articles/{id}") in shapes


def test_backend_regex_matches_app_named_and_multiline():
    """@app.、path= 命名参数、多行装饰器都应能提取（修后端 signature 假阳性）。"""
    from nodes.tech_lead import _extract_backend_route_signatures
    files = {
        "backend/app/routes/health.py": '@app.get("/health")\ndef h(): ...',
        "backend/app/routes/tags.py": (
            'router = APIRouter(prefix="/api/tags")\n'
            '@router.get(path="")\ndef l(): ...\n'
            '@router.post(\n    ""\n)\ndef c(): ...'
        ),
    }
    sigs = _extract_backend_route_signatures(files)
    assert any("/health" in s for s in sigs)
    assert "GET /api/tags" in sigs
    assert "POST /api/tags" in sigs


def test_no_bad_escape_in_endpoint_markers():
    """_endpoint_markers 不应再含会抛 bad-escape 的正则项。"""
    from nodes.tech_lead import _endpoint_markers
    markers = _endpoint_markers("/api/articles/{id}")  # 不抛异常即通过
    assert "/api/articles/{id}" in markers


# ───────────── 条件返工 ─────────────

def test_backend_rework_skips_frontend_when_no_frontend_issue():
    from graph import route_after_backend_rework
    assert route_after_backend_rework({"pending_issues": [{"target": "backend"}]}) == "rework_build_verify"
    assert route_after_backend_rework({}) == "rework_build_verify"


def test_backend_rework_runs_frontend_when_frontend_issue_present():
    from graph import route_after_backend_rework
    state = {"pending_issues": [{"target": "backend"}, {"target": "frontend"}]}
    assert route_after_backend_rework(state) == "frontend_rework"


def test_pipeline_still_compiles():
    from graph import build_pipeline
    assert build_pipeline() is not None


# ───────────── 返工 patch 模式（避免全量重生成恶化） ─────────────

def test_rework_feedback_numbered_and_forceful():
    """前后端的 _build_rework_feedback 都应渲染编号清单 + 强制逐条修复抬头。"""
    from nodes.frontend_developer import _build_rework_feedback as fe
    from nodes.backend_developer import _build_rework_feedback as be
    issues = [
        {"severity": "high", "description": "缺少 loading", "fix_instruction": "补三态"},
        {"description": "类名漂移"},
    ]
    for build in (fe, be):
        out = build(issues)
        assert "逐条修复" in out and "2 条" in out
        assert "1. [high] 缺少 loading" in out
        assert "→ 修复要求：补三态" in out
        assert "2. 类名漂移" in out  # 无 severity 不带方括号
    assert fe([]) == "" and be([]) == ""


def test_backend_prior_code_injected_on_rework():
    """返工时上一轮 backend_code 应作为 patch 基底注入 prompt；非返工为「（无）」。"""
    from nodes.backend_developer import _build_prompt, _render_prior_backend
    bp = {"tech_stack": {"backend": "fastapi+sqlite"}, "entities": [], "endpoints": []}
    prior = "```python:backend/app/main.py\napp = FastAPI()\n```"
    rendered = _render_prior_backend(prior)
    assert "backend/app/main.py" in rendered and "FastAPI()" in rendered
    _, up = _build_prompt(bp, "fix X", rendered)
    assert "FastAPI()" in up
    # 非返工模式：占位「（无）」，不泄漏上一轮代码
    _, up_fresh = _build_prompt(bp, "", "")
    assert "（无）" in up_fresh
    # 空/坏输入不崩
    assert _render_prior_backend("") == ""
    assert _render_prior_backend("not code at all") == ""


def test_frontend_prior_pages_only_keeps_pages_and_css():
    """前端 patch 基底只保留 pages/*.tsx 与 index.css，不把整包 scaffold 塞回。"""
    from nodes.frontend_developer import _render_prior_pages
    code = (
        "```tsx:frontend/src/pages/HomePage.tsx\nexport function HomePage(){}\n```\n"
        "```css:frontend/src/index.css\n.app-shell{}\n```\n"
        "```json:frontend/package.json\n{}\n```\n"
        "```tsx:frontend/src/main.tsx\nReactDOM.createRoot\n```"
    )
    out = _render_prior_pages(code)
    assert "HomePage.tsx" in out and "index.css" in out
    assert "package.json" not in out and "main.tsx" not in out
    assert _render_prior_pages("") == ""


# ───────────── prompt 裁剪 ─────────────

def test_trim_keeps_matching_stack_drops_others():
    from utils.prompt_trim import trim_stack_sections
    from utils.parser import load_prompt_sections
    sysp, _ = load_prompt_sections(ROOT / "prompts" / "backend_developer.md")
    t = trim_stack_sections(sysp, "技术栈实现规范", "fastapi+sqlite")
    assert "### fastapi+sqlite" in t
    assert "### express+sqlite" not in t
    assert "### django+sqlite" not in t
    # 通用要求与关键约束必须保留
    assert "CORS" in t and "bcrypt==4.0.1" in t and "自检" in t
    assert len(t) < len(sysp)


def test_trim_no_match_returns_original():
    """命中不了任何小节时安全兜底，原样返回。"""
    from utils.prompt_trim import trim_stack_sections
    text = "# SYSTEM\n## 技术栈实现规范\n### fastapi\nx\n## 其他\ny"
    assert trim_stack_sections(text, "技术栈实现规范", "rust+actix") == text


def test_trim_missing_heading_returns_original():
    from utils.prompt_trim import trim_stack_sections
    text = "## 别的标题\n内容"
    assert trim_stack_sections(text, "技术栈实现规范", "fastapi+sqlite") == text


# ───────────── UIUX 设计通道 ─────────────

_UI_SPEC = """# UI 设计规范

## 1. 色彩系统
- 主色：`#0D9488`（hover 加深版：`#0F766E`，浅色背景版：`#F0FDFA`）
- 成功色：`#16A34A`（浅色：`#F0FDF4`）
- 错误色：`#DC2626`（浅色：`#FEF2F2`）

## 2. 视觉风格
专业深色系管理后台。
- 字体：`Sora, system-ui, sans-serif`
"""


def test_uiux_overrides_extracted():
    from nodes.frontend_developer import _extract_uiux_overrides
    ov = _extract_uiux_overrides(_UI_SPEC)
    assert ov["--color-primary"] == "#0D9488"
    assert ov["--color-primary-hover"] == "#0F766E"
    assert ov["--color-primary-light"] == "#F0FDFA"
    assert ov["--font-sans"] == "Sora, system-ui, sans-serif"


def test_uiux_font_lands_in_css():
    """UIUX 的字体过去被默认 Inter 覆盖、白做；现在应真正进入产物 CSS。"""
    import re
    from nodes.frontend_developer import _fill_missing_required
    bp = {"tech_stack": {"frontend": "react+vite+ts"}}
    files = {"frontend/src/index.css": "/* x */\n:root {\n  --color-primary: #111111;\n}"}
    out = _fill_missing_required(files, bp, _UI_SPEC)
    css = out["frontend/src/index.css"]
    assert "Sora" in re.search(r"--font-sans:\s*([^;]+);", css).group(1)


def test_llm_override_beats_uiux():
    """scaffold LLM 的显式 :root 覆盖优先级高于 UIUX 规范。"""
    import re
    from nodes.frontend_developer import _fill_missing_required
    bp = {"tech_stack": {"frontend": "react+vite+ts"}}
    files = {"frontend/src/index.css": ":root {\n  --color-primary: #ABCDEF;\n}"}
    out = _fill_missing_required(files, bp, _UI_SPEC)
    css = out["frontend/src/index.css"]
    assert "#ABCDEF" in re.search(r"--color-primary:\s*([^;]+);", css).group(1)


def test_empty_ui_spec_no_crash():
    from nodes.frontend_developer import _extract_uiux_overrides
    assert _extract_uiux_overrides("") == {}
