"""Frontend Developer：读 blueprint 生成前端项目代码。

设计原则：
- 输入是结构化 blueprint，按 tech_stack.frontend 决定框架
- 不硬编码任何框架专属验证，只检查"有没有生成文件"
- 两阶段生成（scaffold + pages）仅适用于 React 类框架；其他框架一次生成
"""
import json
import re
import posixpath
from pathlib import Path

from config import AGENT_MODELS, NODE_ATTEMPT_LIMITS
from contract import ProjectBlueprint, blueprint_to_text
from state import PipelineState
from utils.code_output import normalize_code_output
from utils.llm import call_llm
from utils.parser import load_prompt_sections, parse_code_blocks

# 前端实际走两阶段生成，prompt 见 frontend_scaffold.md / frontend_pages.md（在 _generate_* 内按需加载）。
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "frontend_developer"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.md"


def _render_code_bundle(files: dict[str, str]) -> str:
    lang_map = {".tsx": "tsx", ".ts": "ts", ".json": "json", ".css": "css", ".html": "html"}
    lines: list[str] = []
    for file_path, content in files.items():
        ext = Path(file_path).suffix
        language = lang_map.get(ext, "txt")
        lines.extend([f"```{language}:{file_path}", content.strip(), "```", ""])
    return "\n".join(lines).strip()


def _normalize_rel_path(path: str) -> str:
    return posixpath.normpath(path).replace("\\", "/")


def _infer_frontend_file_path(content: str, fallback_path: str) -> str:
    if "ReactDOM.createRoot" in content and "BrowserRouter" in content:
        return "frontend/src/main.tsx"
    if "export default function App" in content and "<Routes>" in content:
        return "frontend/src/App.tsx"
    if "defineConfig(" in content and "@vitejs/plugin-react" in content:
        return "frontend/vite.config.ts"
    if "<!DOCTYPE html>" in content or "<!doctype html>" in content:
        return "frontend/index.html"
    if '"compilerOptions"' in content and '"jsx"' in content:
        return "frontend/tsconfig.json"
    stripped = content.strip()
    if '"dependencies"' in content and '"scripts"' in content and stripped.startswith("{"):
        return "frontend/package.json"
    if "API_BASE" in content and "fetch(" in content:
        return "frontend/src/services/api.ts"
    page_match = re.search(r"export function (\w+Page)\b", content)
    if page_match:
        return f"frontend/src/pages/{page_match.group(1)}.tsx"
    component_match = re.search(r"export function (LoadingSpinner|ErrorMessage|EmptyState|StatusBanner)\b", content)
    if component_match:
        return f"frontend/src/components/{component_match.group(1)}.tsx"
    if ":root" in content or ".app-shell" in content:
        return "frontend/src/index.css"
    return fallback_path


def _normalize_frontend_bundle(code_text: str) -> str:
    files = parse_code_blocks(code_text)
    normalized: dict[str, str] = {}
    for file_path, content in files.items():
        target = file_path
        if file_path.startswith("untitled_"):
            target = _infer_frontend_file_path(content, file_path)
        normalized[_normalize_rel_path(target)] = content
    return _render_code_bundle(normalized)


_DEFAULT_INDEX_CSS = """:root {
  --color-primary: #2563EB;
  --color-primary-hover: #1D4ED8;
  --color-primary-light: #EFF6FF;
  --color-primary-text: #ffffff;
  --color-success: #10B981;
  --color-success-light: #ECFDF5;
  --color-warning: #F59E0B;
  --color-error: #EF4444;
  --color-error-light: #FEF2F2;
  --color-gray-900: #0F172A;
  --color-gray-700: #334155;
  --color-gray-500: #64748B;
  --color-gray-400: #94A3B8;
  --color-gray-200: #E2E8F0;
  --color-gray-100: #F1F5F9;
  --color-gray-50: #F8FAFC;
  --color-white: #ffffff;
  --font-sans: 'Inter', system-ui, -apple-system, sans-serif;
  --text-xs: 0.75rem; --text-sm: 0.875rem; --text-base: 1rem;
  --text-lg: 1.125rem; --text-xl: 1.25rem; --text-2xl: 1.5rem; --text-3xl: 1.875rem;
  --space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px;
  --space-5: 20px; --space-6: 24px; --space-8: 32px; --space-10: 40px;
  --space-12: 48px; --space-16: 64px;
  --radius-sm: 4px; --radius-md: 8px; --radius-lg: 12px; --radius-xl: 16px; --radius-full: 9999px;
  --shadow-sm: 0 1px 2px rgba(15,23,42,0.06), 0 1px 3px rgba(15,23,42,0.1);
  --shadow-md: 0 4px 6px rgba(15,23,42,0.07), 0 2px 4px rgba(15,23,42,0.06);
  --shadow-lg: 0 10px 15px rgba(15,23,42,0.1), 0 4px 6px rgba(15,23,42,0.05);
  --shadow-xl: 0 20px 25px rgba(15,23,42,0.1), 0 8px 10px rgba(15,23,42,0.04);
  --transition-fast: 150ms ease; --transition-base: 200ms ease;
  --layout-max-width: 1200px; --navbar-height: 64px; --content-padding: var(--space-6);
}
*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; font-family: var(--font-sans); font-size: var(--text-base); line-height: 1.5; color: var(--color-gray-900); background: var(--color-gray-50); -webkit-font-smoothing: antialiased; }
a { color: var(--color-primary); text-decoration: none; }
a:hover { color: var(--color-primary-hover); }
h1,h2,h3,h4 { margin: 0; line-height: 1.25; font-weight: 600; }
h1 { font-size: var(--text-3xl); } h2 { font-size: var(--text-2xl); } h3 { font-size: var(--text-xl); }
p { margin: 0; } ul,ol { margin: 0; padding: 0; list-style: none; }
.app-shell { min-height: 100vh; display: flex; flex-direction: column; }
.page-container { max-width: var(--layout-max-width); margin: 0 auto; padding: var(--space-8) var(--content-padding); width: 100%; flex: 1; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--space-6); }
.page-title { font-size: var(--text-2xl); font-weight: 700; }
.navbar { height: var(--navbar-height); background: var(--color-white); border-bottom: 1px solid var(--color-gray-200); box-shadow: var(--shadow-sm); position: sticky; top: 0; z-index: 100; }
.navbar-inner { max-width: var(--layout-max-width); margin: 0 auto; padding: 0 var(--content-padding); height: 100%; display: flex; align-items: center; justify-content: space-between; }
.navbar-brand { font-size: var(--text-xl); font-weight: 700; color: var(--color-primary); }
.navbar-links { display: flex; align-items: center; gap: var(--space-2); }
.nav-link { padding: var(--space-2) var(--space-3); border-radius: var(--radius-md); font-size: var(--text-sm); font-weight: 500; color: var(--color-gray-700); transition: background var(--transition-fast); }
.nav-link:hover { background: var(--color-gray-100); color: var(--color-gray-900); }
.nav-username { font-size: var(--text-sm); color: var(--color-gray-500); padding: 0 var(--space-2); }
.btn { display: inline-flex; align-items: center; justify-content: center; gap: var(--space-2); padding: var(--space-2) var(--space-4); border-radius: var(--radius-md); font-size: var(--text-sm); font-weight: 500; cursor: pointer; border: 1px solid transparent; transition: all var(--transition-fast); text-decoration: none; }
.btn:disabled { opacity: 0.5; cursor: not-allowed; pointer-events: none; }
.btn-primary { background: var(--color-primary); color: white; border-color: var(--color-primary); }
.btn-primary:hover { background: var(--color-primary-hover); }
.btn-secondary { background: var(--color-white); color: var(--color-gray-700); border-color: var(--color-gray-200); }
.btn-secondary:hover { background: var(--color-gray-100); }
.btn-ghost { background: transparent; color: var(--color-gray-700); }
.btn-ghost:hover { background: var(--color-gray-100); }
.btn-danger { background: var(--color-error); color: white; }
.btn-sm { padding: var(--space-1) var(--space-3); font-size: var(--text-xs); }
.btn-lg { padding: var(--space-3) var(--space-6); font-size: var(--text-base); }
.form-group { display: flex; flex-direction: column; gap: var(--space-2); margin-bottom: var(--space-5); }
.form-label { font-size: var(--text-sm); font-weight: 500; color: var(--color-gray-700); }
.form-label.required::after { content: ' *'; color: var(--color-error); }
.input,.textarea,.select { width: 100%; padding: var(--space-2) var(--space-3); border: 1.5px solid var(--color-gray-200); border-radius: var(--radius-md); font-size: var(--text-sm); font-family: var(--font-sans); color: var(--color-gray-900); background: var(--color-white); transition: border-color var(--transition-fast), box-shadow var(--transition-fast); outline: none; }
.input:focus,.textarea:focus,.select:focus { border-color: var(--color-primary); box-shadow: 0 0 0 3px rgba(37,99,235,0.1); }
.textarea { resize: vertical; min-height: 100px; }
.form-error { font-size: var(--text-xs); color: var(--color-error); margin-top: var(--space-1); }
.card { background: var(--color-white); border-radius: var(--radius-lg); border: 1px solid var(--color-gray-200); box-shadow: var(--shadow-sm); overflow: hidden; transition: box-shadow var(--transition-base), transform var(--transition-base); }
.card:hover { box-shadow: var(--shadow-md); }
.card-clickable { cursor: pointer; }
.card-clickable:hover { transform: translateY(-2px); box-shadow: var(--shadow-lg); }
.card-body { padding: var(--space-5); }
.card-header { padding: var(--space-4) var(--space-5); border-bottom: 1px solid var(--color-gray-100); display: flex; align-items: center; justify-content: space-between; }
.card-title { font-size: var(--text-lg); font-weight: 600; }
.card-meta { font-size: var(--text-xs); color: var(--color-gray-500); margin-top: var(--space-1); }
.list { display: flex; flex-direction: column; gap: var(--space-3); }
.list-item { background: var(--color-white); border: 1px solid var(--color-gray-200); border-radius: var(--radius-lg); padding: var(--space-4) var(--space-5); display: flex; align-items: flex-start; justify-content: space-between; gap: var(--space-4); transition: box-shadow var(--transition-fast), border-color var(--transition-fast); }
.list-item:hover { box-shadow: var(--shadow-md); border-color: var(--color-gray-400); }
.list-item-title { font-size: var(--text-base); font-weight: 600; }
.list-item-desc { font-size: var(--text-sm); color: var(--color-gray-500); margin-top: var(--space-1); }
.list-item-actions { display: flex; gap: var(--space-2); flex-shrink: 0; }
.auth-page { min-height: 100vh; display: flex; align-items: center; justify-content: center; background: linear-gradient(135deg, var(--color-primary-light) 0%, var(--color-gray-50) 100%); padding: var(--space-6); }
.auth-card { background: var(--color-white); border-radius: var(--radius-xl); box-shadow: var(--shadow-xl); padding: var(--space-10); width: 100%; max-width: 420px; }
.auth-title { font-size: var(--text-2xl); font-weight: 700; text-align: center; margin-bottom: var(--space-2); }
.auth-subtitle { font-size: var(--text-sm); color: var(--color-gray-500); text-align: center; margin-bottom: var(--space-8); }
.auth-footer { text-align: center; margin-top: var(--space-6); font-size: var(--text-sm); color: var(--color-gray-500); }
.badge { display: inline-flex; align-items: center; padding: 2px var(--space-2); border-radius: var(--radius-full); font-size: var(--text-xs); font-weight: 500; }
.badge-primary { background: var(--color-primary-light); color: var(--color-primary); }
.badge-success { background: var(--color-success-light); color: var(--color-success); }
.badge-error { background: var(--color-error-light); color: var(--color-error); }
.spinner-wrap { display: flex; flex-direction: column; align-items: center; justify-content: center; padding: var(--space-12); gap: var(--space-3); color: var(--color-gray-500); font-size: var(--text-sm); }
.spinner-ring { width: 36px; height: 36px; border: 3px solid var(--color-gray-200); border-top-color: var(--color-primary); border-radius: 50%; animation: spin 0.8s linear infinite; }
.spinner-inline-wrap { display: inline-flex; align-items: center; gap: var(--space-2); color: var(--color-gray-500); font-size: var(--text-sm); }
.spinner-ring-sm { width: 16px; height: 16px; border: 2px solid var(--color-gray-200); border-top-color: var(--color-primary); border-radius: 50%; animation: spin 0.8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.error-wrap { display: flex; align-items: flex-start; gap: var(--space-3); padding: var(--space-4); background: var(--color-error-light); border: 1px solid rgba(239,68,68,0.2); border-radius: var(--radius-lg); color: #991B1B; font-size: var(--text-sm); }
.error-icon { font-size: var(--text-lg); flex-shrink: 0; }
.error-inline-wrap { display: inline-flex; align-items: center; gap: var(--space-1); color: var(--color-error); font-size: var(--text-sm); }
.empty-wrap { display: flex; flex-direction: column; align-items: center; justify-content: center; padding: var(--space-16) var(--space-6); text-align: center; gap: var(--space-4); }
.empty-icon { font-size: 3rem; opacity: 0.3; }
.empty-title { font-size: var(--text-lg); font-weight: 600; color: var(--color-gray-700); }
.empty-desc { font-size: var(--text-sm); color: var(--color-gray-500); max-width: 320px; }
.flex { display: flex; } .flex-col { flex-direction: column; } .items-center { align-items: center; }
.justify-between { justify-content: space-between; } .gap-2 { gap: var(--space-2); } .gap-4 { gap: var(--space-4); }
.mt-4 { margin-top: var(--space-4); } .mt-6 { margin-top: var(--space-6); }
.mb-4 { margin-bottom: var(--space-4); } .mb-6 { margin-bottom: var(--space-6); }
.text-sm { font-size: var(--text-sm); } .text-muted { color: var(--color-gray-500); }
.font-semibold { font-weight: 600; } .w-full { width: 100%; }
.truncate { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
"""


def _extract_css_class_list(css: str) -> str:
    """从实际生效的 index.css 动态提取所有 class 选择器，作为权威清单注入 pages prompt。

    这样 _DEFAULT_INDEX_CSS 任何修改都自动同步到 LLM，不再靠人工维护静态列表
    （历史上 spinner-wrapper vs spinner-wrap 类名漂移导致样式全失效，根因即静态列表与实际 CSS 不一致）。
    """
    names = sorted(set(re.findall(r"\.([a-zA-Z][\w-]*)", css)))
    return ", ".join(f".{n}" for n in names) if names else "（无）"


def _build_rework_feedback(issues: list[dict]) -> str:
    """把返工问题清单渲染成强制措辞的编号清单，喂给前端返工 prompt。

    每条渲染为 `N. [severity] description` + 换行 `→ 修复要求：fix_instruction`。
    抬头强制要求逐条修复、只动相关代码、不要重写已通过的正确部分——
    配合 _render_prior_pages 的 patch 基底，让返工是最小修改而非推倒重写（避免恶化已通过分数）。
    """
    if not issues:
        return ""
    lines: list[str] = [
        f"你必须逐条修复以下 {len(issues)} 条问题，每条都要有对应的代码改动。"
        "只修改与问题相关的代码，不要重写已经正确的部分。",
        "⚠️ 防回退铁律：这是在一份已通过构建的代码上做返工。**只准做让问题清单变好的最小改动**，"
        "严禁删减/简化已实现且正常的页面、组件、交互或三态处理；未在问题清单里点名的文件保持原样。"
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


def _render_prior_pages(prior_frontend_code: str) -> str:
    """返工时，从上一轮已通过的 frontend_code 里抽出页面文件（pages/*.tsx）+ index.css，
    作为 patch 基底喂回 pages 调用——让 LLM 在现有代码上改而非推倒重写（避免改坏已通过的部分）。
    只取页面相关文件，避免把整包 scaffold 也塞进去撑大 prompt。"""
    if not prior_frontend_code:
        return ""
    try:
        files = parse_code_blocks(prior_frontend_code)
    except Exception:
        return ""
    keep = {
        p: c for p, c in files.items()
        if ("/pages/" in p or p.endswith("index.css")) and c.strip()
    }
    if not keep:
        return ""
    blocks = []
    for path in sorted(keep):
        lang = "css" if path.endswith(".css") else "tsx"
        blocks.append(f"```{lang}:{path}\n{keep[path]}\n```")
    return "\n\n".join(blocks)


def _dedupe_browser_router(files: dict[str, str]) -> dict[str, str]:
    """去掉 App.tsx 里多余的 <BrowserRouter>，保留 main.tsx 里的那个（规范位置）。

    两阶段前端生成：main.tsx（骨架阶段）按规范放 BrowserRouter；App.tsx（页面阶段）
    有时也自作主张再包一层。React Router v6 不允许 <Router> 套 <Router>——运行时直接抛
    "You cannot render a <Router> inside another <Router>"，整页白屏，而 tsc/vite build 都过
    （类型合法），属于"构建通过但运行崩"的隐蔽 bug。这里确定性地剥掉 App 里的那层：
    main.tsx 有 BrowserRouter 时，把 App.tsx 的 <BrowserRouter>…</BrowserRouter> 外壳换成 Fragment，
    并从其 react-router-dom import 里删掉 BrowserRouter。仅当两边都各有一个时才动手。
    """
    main_key = next((k for k in files if k.endswith("src/main.tsx")), None)
    app_key = next((k for k in files if k.endswith("src/App.tsx")), None)
    if not main_key or not app_key:
        return files
    if "BrowserRouter" not in files[main_key]:
        return files  # 规范位置没有，不擅自改 App
    app = files[app_key]
    if "BrowserRouter" not in app:
        return files
    new_app = app
    # 1) 外壳标签 → Fragment（保留内部 Routes/副作用组件不动）
    new_app = re.sub(r"<BrowserRouter\s*>", "<>", new_app)
    new_app = re.sub(r"</BrowserRouter>", "</>", new_app)
    # 2) 从 react-router-dom 的具名 import 里移除 BrowserRouter
    def _strip_import(m: "re.Match") -> str:
        names = [n.strip() for n in m.group(1).split(",") if n.strip() and n.strip() != "BrowserRouter"]
        return f"import {{ {', '.join(names)} }} from 'react-router-dom'" if names else ""
    new_app = re.sub(
        r"import\s*\{([^}]*)\}\s*from\s*['\"]react-router-dom['\"];?",
        _strip_import,
        new_app,
    )
    if new_app != app:
        files = dict(files)
        files[app_key] = new_app
    return files


def _fix_common_import_typos(files: dict[str, str]) -> dict[str, str]:
    """修正 React 项目中 LLM 常见的 import 路径错误（仅对 .ts/.tsx 文件生效）。"""
    fixed = dict(files)
    for path, content in list(fixed.items()):
        if not path.endswith((".ts", ".tsx")):
            continue
        new_content = content
        # 删除多余的 import React（tsconfig 用 react-jsx 不需要）
        new_content = re.sub(r"^import React from ['\"]react['\"];\n?", "", new_content, flags=re.MULTILINE)
        # 路径中明显错误的 api 引用
        if path.startswith("frontend/src/pages/"):
            new_content = re.sub(
                r'(from\s+["\'])\.\./api(["\'])',
                r"\1../services/api\2",
                new_content,
            )
            new_content = re.sub(
                r'(from\s+["\'])\.\./([A-Z]\w+)(["\'])',
                lambda m: f"{m.group(1)}../components/{m.group(2)}{m.group(3)}"
                if m.group(2) in {"LoadingSpinner", "ErrorMessage", "EmptyState", "StatusBanner"}
                else m.group(0),
                new_content,
            )
        if new_content != content:
            fixed[path] = new_content
    return fixed


def _extract_uiux_overrides(ui_spec: str) -> dict[str, str]:
    """从 UIUX 的设计规范 markdown 里确定性地提取可落地的 CSS 变量值。

    UIUX 节点辛苦设计的主色/字体过去会被默认设计系统覆盖、白做了。这里把它的产出
    解析成 `--color-primary` / `--font-sans` 等覆盖项，交给 _fill_missing_required 合并进
    默认设计系统，确保 UIUX 的设计真正生效。只提取「零歧义、可机械解析」的项，提不到就跳过。
    """
    overrides: dict[str, str] = {}
    if not ui_spec:
        return overrides

    # 主色 + hover + 浅色背景：取「主色：`#XXXXXX`（hover...：`#YYYYYY`，浅色...：`#ZZZZZZ`）」
    primary_line = re.search(r"主色[：:][^\n]*", ui_spec)
    if primary_line:
        hexes = re.findall(r"#[0-9A-Fa-f]{6}", primary_line.group(0))
        if len(hexes) >= 1:
            overrides["--color-primary"] = hexes[0]
        if len(hexes) >= 2:
            overrides["--color-primary-hover"] = hexes[1]
        if len(hexes) >= 3:
            overrides["--color-primary-light"] = hexes[2]

    # 语义色：成功/警告/错误，各取该行第一个 hex
    for label, var in (("成功色", "--color-success"), ("警告色", "--color-warning"), ("错误色", "--color-error")):
        line = re.search(rf"{label}[：:][^\n]*", ui_spec)
        if line:
            m = re.search(r"#[0-9A-Fa-f]{6}", line.group(0))
            if m:
                overrides[var] = m.group(0)

    # 字体栈：取「字体：`...`」反引号里的内容
    font_line = re.search(r"字体[：:]\s*`([^`]+)`", ui_spec)
    if font_line:
        overrides["--font-sans"] = font_line.group(1).strip()

    return overrides


def _fill_missing_required(
    files: dict[str, str],
    blueprint: ProjectBlueprint,
    ui_spec: str = "",
) -> dict[str, str]:
    """对 React+Vite+TS 框架，补齐或合并 index.css。

    合并优先级（后者覆盖前者）：默认设计系统 < UIUX 设计规范 < LLM 输出的 :root 覆盖。
    这样 UIUX 的主色/字体能真正落地，同时 scaffold LLM 若有更具体的覆盖仍生效。
    """
    tech = (blueprint.get("tech_stack") or {}).get("frontend", "")
    if "react" not in tech.lower() and "vite" not in tech.lower():
        return files
    filled = dict(files)
    existing_css = filled.get("frontend/src/index.css", "")

    import re as _re

    def _apply_overrides(base_css: str, overrides: dict[str, str]) -> str:
        for var_name, var_value in overrides.items():
            pattern = rf'({_re.escape(var_name)}\s*:\s*)[^;]+;'
            if _re.search(pattern, base_css):
                base_css = _re.sub(pattern, rf'\g<1>{var_value};', base_css)
        return base_css

    uiux_overrides = _extract_uiux_overrides(ui_spec)
    has_root_override = bool(_re.search(r":root\s*\{[^}]*--[\w-]+\s*:", existing_css, _re.DOTALL))

    if not has_root_override and (not existing_css or len(existing_css.strip()) < 50):
        # LLM 没生成有效 :root 覆盖（空/占位），用默认设计系统 + UIUX 覆盖
        filled["frontend/src/index.css"] = _apply_overrides(_DEFAULT_INDEX_CSS, uiux_overrides)
        return filled

    # LLM 只输出了颜色变量覆盖（不含完整设计系统），合并进默认设计系统
    if ".app-shell" not in existing_css and ".btn" not in existing_css:
        # 提取 LLM 输出的 :root 变量
        root_match = _re.search(r":root\s*\{([^}]+)\}", existing_css, _re.DOTALL)
        llm_overrides: dict[str, str] = {}
        if root_match:
            for line in root_match.group(1).strip().split('\n'):
                line = line.strip()
                var_match = _re.match(r'(--[\w-]+)\s*:\s*([^;]+);?', line)
                if var_match:
                    llm_overrides[var_match.group(1)] = var_match.group(2).strip()
        # 先套 UIUX 设计规范，再套 LLM 显式覆盖（LLM 优先级更高）
        merged = _apply_overrides(_DEFAULT_INDEX_CSS, uiux_overrides)
        merged = _apply_overrides(merged, llm_overrides)
        filled["frontend/src/index.css"] = merged
    # 如果 LLM 生成了完整设计系统（含 .app-shell），保留原样
    return filled


def _validate_frontend_output(code_text: str, blueprint: ProjectBlueprint) -> list[str]:
    """检查入口文件、页面完整性和基本质量。"""
    files = parse_code_blocks(code_text)
    if not files:
        return ["前端代码为空，未生成任何文件"]
    has_entry = any(
        "package.json" in p or "requirements.txt" in p or "setup.py" in p
        for p in files
    )
    if not has_entry:
        return ["前端代码缺少入口配置文件（package.json 等）"]

    issues = []
    for route in blueprint.get("ui_routes") or []:
        page = route.get("page")
        if not page:
            continue
        expected = f"frontend/src/pages/{page}.tsx"
        if expected not in files:
            issues.append(f"缺少页面文件：{expected}（路由 {route.get('path', '')}）")
            continue
        # 检查页面是否有三态处理（loading/error 状态）
        content = files[expected]
        if "loading" not in content.lower() and "isLoading" not in content:
            issues.append(f"{expected} 缺少 loading 状态处理")
        if "error" not in content.lower():
            issues.append(f"{expected} 缺少 error 状态处理")
    return issues


def frontend_developer_node(state: PipelineState) -> dict:
    node_name = "frontend_developer"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    blueprint = state.get("blueprint") or {}
    if not blueprint:
        errors = list(state["errors"])
        errors.append("frontend_developer 收到空 blueprint")
        return {"frontend_code": "", "errors": errors}

    rework_feedback = ""
    prior_code = ""
    if state.get("pending_issues"):
        frontend_issues = [i for i in state["pending_issues"] if i.get("target") == "frontend"]
        if frontend_issues:
            rework_feedback = _build_rework_feedback(frontend_issues)
            # patch 模式：把上一轮已通过的页面代码喂回，让 LLM 最小改动而非推倒重写
            prior_code = _render_prior_pages(state.get("frontend_code", ""))

    last_code = ""
    last_issues: list[str] = []
    last_scaffold_files: dict[str, str] = {}
    last_page_files: dict[str, str] = {}
    max_attempts = NODE_ATTEMPT_LIMITS["frontend_developer"]
    for attempt in range(max_attempts):
        feedback = rework_feedback
        if attempt > 0 and last_issues:
            feedback = (feedback + "\n" if feedback else "") + "\n".join(f"- {i}" for i in last_issues)

        # 如果上一轮只是漏了页面文件，跳过 scaffold 重新生成，节省时间
        only_missing_pages = attempt > 0 and all("缺少页面文件" in i for i in last_issues)
        if only_missing_pages and last_scaffold_files:
            scaffold_files = last_scaffold_files
        else:
            try:
                scaffold_code = _generate_scaffold(blueprint, state.get("ui_spec", ""), feedback, node_name)
            except Exception as exc:  # noqa: BLE001
                # scaffold 失败时不要带着空 scaffold 继续浪费一次 pages 调用；
                # 记录原因并直接重试本循环（与 backend 节点一致），重试耗尽后在循环外带错误返回。
                last_issues = [f"scaffold 生成调用失败：{exc}"]
                print(f"[{node_name}] scaffold 调用失败：{exc}（继续重试）")
                continue
            scaffold_files = parse_code_blocks(_normalize_frontend_bundle(scaffold_code)) if scaffold_code else {}
            last_scaffold_files = scaffold_files

        # 重试时只生成漏掉的页面
        missing_pages = None
        if only_missing_pages and last_issues:
            missing_pages = [
                i.split("缺少页面文件：")[1].split("（")[0].strip()
                for i in last_issues if "缺少页面文件" in i
            ]

        try:
            pages_code = _generate_pages(blueprint, state.get("ui_spec", ""), feedback, node_name, scaffold_files, missing_pages, prior_code=prior_code)
        except Exception as exc:  # noqa: BLE001
            last_issues = [f"pages 生成调用失败：{exc}"]
            print(f"[{node_name}] pages 调用失败：{exc}（继续重试）")
            continue

        new_page_files = parse_code_blocks(_normalize_frontend_bundle(pages_code)) if pages_code else {}
        # 重试时合并新生成的页面到上一轮的页面集合
        if only_missing_pages:
            page_files = {**last_page_files, **new_page_files}
        else:
            page_files = new_page_files
        last_page_files = page_files

        merged = {**scaffold_files, **page_files}
        merged = _fix_common_import_typos(merged)
        # 去掉 App.tsx 多余的 BrowserRouter（main.tsx 已有一个）——双 Router 运行时白屏，
        # 但 tsc/vite build 都过，必须确定性兜底。
        merged = _dedupe_browser_router(merged)
        merged = _fill_missing_required(merged, blueprint, state.get("ui_spec", ""))
        frontend_code = _render_code_bundle(merged)
        LAST_ATTEMPT_PATH.write_text(frontend_code, encoding="utf-8")
        last_code = frontend_code
        last_issues = _validate_frontend_output(frontend_code, blueprint)
        if not last_issues:
            print(f"[{node_name}] 完成")
            return {"frontend_code": frontend_code, "placeholder_files": [], "missing_files": []}

    errors = list(state["errors"])
    errors.append("frontend_developer 输出未通过校验")
    errors.extend(last_issues)
    print(f"[{node_name}] 完成（带错误）")
    return {"frontend_code": last_code, "errors": errors, "placeholder_files": [], "missing_files": []}


def _scaffold_view(blueprint: ProjectBlueprint) -> str:
    """scaffold 需要：tech_stack.frontend + ui_routes（生成路由）+ endpoints（生成 api.ts）
    + entities（让 api.ts 返回具体 TypeScript interface 而非 any，字段名与后端一致）。"""
    view = {
        "tech_stack": {
            "frontend": (blueprint.get("tech_stack") or {}).get("frontend", "react+vite+ts"),
        },
        "entities": blueprint.get("entities") or [],
        "ui_routes": blueprint.get("ui_routes") or [],
        "endpoints": blueprint.get("endpoints") or [],
    }
    return json.dumps(view, ensure_ascii=False, indent=2)


def _pages_view(blueprint: ProjectBlueprint) -> str:
    """pages 需要：ui_routes（知道要生成哪些页面及其 bound_endpoints）
    + entities（基于实际数据模型声明 interface，避免 snake_case/camelCase 拼错）。api.ts 已单独传入。"""
    view = {
        "entities": blueprint.get("entities") or [],
        "ui_routes": blueprint.get("ui_routes") or [],
    }
    return json.dumps(view, ensure_ascii=False, indent=2)


def _generate_scaffold(blueprint: ProjectBlueprint, ui_spec: str, rework_feedback: str, role: str) -> str:
    """第一轮：生成项目骨架（package.json/tsconfig/vite/index.html/main.tsx/App.tsx/api.ts/components/index.css）。"""
    SCAFFOLD_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "frontend_scaffold.md"
    system_prompt, user_template = load_prompt_sections(SCAFFOLD_PROMPT_PATH)
    user_prompt = (
        user_template
        .replace("{blueprint_json}", _scaffold_view(blueprint))
        .replace("{ui_spec}", ui_spec or "（UI 规范未提供）")
        .replace("{rework_feedback}", rework_feedback or "（无）")
    )
    raw = call_llm(
        AGENT_MODELS["frontend_developer"],
        system_prompt,
        user_prompt,
        role=role + "_scaffold",
        max_retries=1,
        temperature=0.1,
        max_tokens=16000,
        timeout=300,  # 16000-token 长输出，对齐 SA/reviewer，避免 120s 默认在生成中途腰斩触发整轮重试
    )
    return normalize_code_output(raw)


def _generate_pages(
    blueprint: ProjectBlueprint,
    ui_spec: str,
    rework_feedback: str,
    role: str,
    scaffold_files: dict[str, str],
    missing_pages: list[str] | None = None,
    prior_code: str = "",
) -> str:
    """第二轮：基于已经生成的 scaffold（特别是 api.ts 函数签名），生成所有页面文件。

    missing_pages: 若指定，只生成这些页面（重试时用）。
    """
    PAGES_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "frontend_pages.md"
    system_prompt, user_template = load_prompt_sections(PAGES_PROMPT_PATH)
    api_content = (
        scaffold_files.get("frontend/src/services/api.ts")
        or scaffold_files.get("frontend/src/api.ts")
        or scaffold_files.get("frontend/src/utils/api.ts")
        or next(
            (c for p, c in scaffold_files.items()
             if p.endswith((".ts", ".js")) and ("fetch(" in c or "axios" in c or "apiRequest" in c)),
            ""
        )
    )
    # 重试时只生成漏掉的页面
    routes_to_generate = blueprint.get("ui_routes", [])
    if missing_pages:
        missing_set = set(missing_pages)
        routes_to_generate = [
            r for r in routes_to_generate
            if f"frontend/src/pages/{r.get('page')}.tsx" in missing_set
        ]
    pages_to_make = "\n".join(
        f"- frontend/src/pages/{r.get('page')}.tsx | 路由 {r.get('path')} | 类型 {r.get('page_kind')} | 绑定 {', '.join(r.get('bound_endpoints', []))}"
        for r in routes_to_generate
    )
    # 从 ui_spec 提取布局建议（## 3. 页面布局建议 部分）
    ui_layout_hint = "（无布局建议）"
    if ui_spec:
        import re as _re
        layout_match = _re.search(r"## 3\. 页面布局建议([\s\S]*?)(?=##|\Z)", ui_spec)
        if layout_match:
            ui_layout_hint = layout_match.group(1).strip() or "（无布局建议）"

    user_prompt = (
        user_template
        .replace("{blueprint_json}", _pages_view(blueprint))
        .replace("{api_content}", api_content)
        .replace("{pages_to_make}", pages_to_make)
        .replace("{ui_layout_hint}", ui_layout_hint)
        .replace("{available_css_classes}", _extract_css_class_list(_DEFAULT_INDEX_CSS))
        .replace("{current_code}", prior_code or "（非返工模式，无现有代码，请按需求全新生成）")
        .replace("{rework_feedback}", rework_feedback or "（无）")
    )
    raw = call_llm(
        AGENT_MODELS["frontend_developer"],
        system_prompt,
        user_prompt,
        role=role + "_pages",
        max_retries=1,
        temperature=0.1,
        max_tokens=16000,
        timeout=300,  # 16000-token 长输出，对齐 SA/reviewer，避免 120s 默认在生成中途腰斩触发整轮重试
    )
    return normalize_code_output(raw)


def frontend_developer_experimental_node(state: PipelineState) -> dict:
    return frontend_developer_node(state)
