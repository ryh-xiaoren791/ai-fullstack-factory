"""Tech Lead：基于 blueprint + build_issues + 代码产物做确定性评审。

设计原则：
- 评审完全围绕 blueprint，不再解析 markdown
- deterministic（不调 LLM）—— 评审规则清晰且要在 CI 里能重现
- 输出 review_report.json + 简单的 test_code.md（让产物里有兜底测试文件）
"""
import json
import re
from pathlib import Path
from typing import Any

from contract import ProjectBlueprint, endpoint_signature, normalize_route_path
from state import PipelineState
from utils.parser import parse_code_blocks, parse_json_safe

ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "tech_lead"
LAST_REPORT_PATH = ATTEMPT_DIR / "review_report.json"
LAST_TEST_PATH = ATTEMPT_DIR / "test_code.md"


def _extract_backend_route_signatures(files: dict[str, str]) -> set[str]:
    signatures: set[str] = set()

    # 从 main.py 提取 include_router 的 prefix 映射：模块名 → prefix
    module_prefix: dict[str, str] = {}
    main_content = files.get("backend/app/main.py", "") or files.get("backend/src/index.js", "")
    for mod, prefix in re.findall(
        r'include_router\s*\(\s*(\w+)\.router[^)]*prefix\s*=\s*["\']([^"\']+)["\']',
        main_content,
    ):
        module_prefix[mod] = prefix
    # 也匹配 from app.routes.xxx import router as xxx_router 形式
    for alias, prefix in re.findall(
        r'include_router\s*\(\s*(\w+_router)[^)]*prefix\s*=\s*["\']([^"\']+)["\']',
        main_content,
    ):
        module_prefix[alias] = prefix

    for path, content in files.items():
        if not path.startswith("backend/app/routes/") or not path.endswith(".py") or path.endswith("__init__.py"):
            continue
        # 优先从路由文件自身的 APIRouter(prefix=...) 取
        prefix_match = re.search(r'APIRouter\(\s*[^)]*prefix\s*=\s*["\']([^"\']+)["\']', content)
        if prefix_match:
            prefix = prefix_match.group(1)
        else:
            # 从 main.py 的 include_router 里找对应模块的 prefix
            module_name = path.split("/")[-1].replace(".py", "")
            prefix = module_prefix.get(module_name, module_prefix.get(f"{module_name}_router", ""))

        # 宽松匹配装饰器：@router/@app 均可、装饰器与括号间可换行、路径可用命名参数 path=
        for method, route_path in re.findall(
            r'@(?:router|app)\.(get|post|put|patch|delete)\s*\(\s*(?:path\s*=\s*)?["\']([^"\']*)["\']',
            content,
        ):
            signatures.add(f"{method.upper()} {normalize_route_path((prefix or '') + route_path)}")
    return signatures


def _endpoint_markers(path: str) -> list[str]:
    """模糊匹配前端 api.ts 里可能用的写法。"""
    # 把 blueprint 的 {paramName} 统一替换成 {id}
    normalized = re.sub(r"\{[^}]+\}", "{id}", path)
    markers = {
        path,
        normalized,
        normalized.replace("{id}", "${id}"),
        normalized.replace("{id}", ":id"),
    }
    # 静态路径片段（去掉所有参数段后的路径）
    static_prefix = re.sub(r"/\{[^}]+\}", "", path).rstrip("/")
    if static_prefix and static_prefix != "/api":
        markers.add(static_prefix)
    # 最后一段路径名（如 /tasks、/comments）；若末尾是参数则取倒数第二段
    segments = [s for s in path.rstrip("/").split("/") if s]
    for seg in reversed(segments):
        if not seg.startswith("{"):
            markers.add("/" + seg)
            break
    return [m for m in markers if m]


def _path_shape(path: str) -> str:
    """把路由路径里的所有参数段（{id}/{articleId}/:id/:articleId）统一成占位符，
    只保留「静态段 + 参数位置」的结构。这样 /articles/{id} 与 /articles/:articleId
    视为同一形状，避免因参数命名不同产生假阳性返工。"""
    norm = path.strip().rstrip("/")
    # React Router 的 :param 段
    norm = re.sub(r":[A-Za-z_]\w*", "{*}", norm)
    # blueprint / 模板的 {param} 段
    norm = re.sub(r"\{[^}]+\}", "{*}", norm)
    return norm or "/"


def _extract_react_route_paths(app_content: str) -> set[str]:
    """提取 App.tsx 里所有 <Route path="..."> 的路径形状。"""
    shapes: set[str] = set()
    for raw in re.findall(r'<Route[^>]*\bpath\s*=\s*["\']([^"\']*)["\']', app_content):
        shapes.add(_path_shape(raw))
    return shapes


# 仅这些"内置"短类名当作工具类豁免，避免误报（实际类名以 index.css 为准）
_CSS_TAILWIND_LIKE = re.compile(r"^(?:flex|grid|block|hidden|w-|h-|m[trblxy]?-|p[trblxy]?-|gap-|text-|font-|bg-|rounded|border|shadow|items-|justify-|self-|col-|row-|space-|truncate|relative|absolute|fixed|sticky|z-|opacity-|cursor-)")


def _check_css_class_consistency(frontend_files: dict[str, str]) -> list[dict[str, Any]]:
    """确定性捕获「组件用的 className 在 index.css 里不存在」——历史真实 bug
    （spinner-wrapper vs spinner-wrap 类名漂移导致样式全失效）。
    只报"自定义类名完全没在 CSS 里定义"的高置信问题，工具类/动态拼接一律豁免，避免假阳性返工。"""
    css = frontend_files.get("frontend/src/index.css", "")
    if not css:
        return []
    defined = set(re.findall(r"\.([a-zA-Z][\w-]*)", css))
    if not defined:
        return []

    used: dict[str, str] = {}  # class -> 文件名（记一个代表位置即可）
    for path, content in frontend_files.items():
        if not (path.endswith(".tsx") or path.endswith(".jsx")):
            continue
        # 只取静态字符串字面量的 className，跳过 {表达式}（动态拼接无法静态判定）
        for literal in re.findall(r'className\s*=\s*"([^"{}]+)"', content):
            for cls in literal.split():
                if cls and cls not in defined and not _CSS_TAILWIND_LIKE.match(cls):
                    used.setdefault(cls, path.split("/")[-1])

    issues: list[dict[str, Any]] = []
    # 只报前若干个，且合并成一条，避免刷屏式返工
    if used:
        sample = ", ".join(sorted(used)[:12])
        issues.append({
            "target": "frontend",
            "severity": "high",
            "file": "frontend/src/index.css",
            "line": 1,
            "description": f"组件使用了未在 index.css 定义的 CSS 类（样式会失效）：{sample}",
            "fix_instruction": "让组件只用 index.css 已定义的类名，或在 index.css 补上这些类的样式定义；确保两边类名完全一致。",
        })
    return issues


def _check_backend_runnability(backend_files: dict[str, str], blueprint: ProjectBlueprint) -> list[dict[str, Any]]:
    """确定性捕获「能 build 但一跑就崩/联调失败」的高频后端问题。"""
    issues: list[dict[str, Any]] = []
    main_py = backend_files.get("backend/app/main.py", "")
    if not main_py:
        return issues  # 非标准 FastAPI 结构（如 express），跳过这组检查
    all_backend = "\n".join(backend_files.values())

    # 1. CORS：前端跨域请求必须有 CORSMiddleware，否则浏览器全阻断
    if "CORSMiddleware" not in all_backend:
        issues.append({
            "target": "backend", "severity": "high", "file": "backend/app/main.py", "line": 1,
            "description": "后端未配置 CORSMiddleware，前端跨域请求会被浏览器阻断（联调必失败）。",
            "fix_instruction": "在 main.py 用 app.add_middleware(CORSMiddleware, allow_origins=...) 配置 CORS。",
        })
    # 2. 建表：有实体却没 create_all / Alembic，启动后查表即 500
    has_entities = bool(blueprint.get("entities"))
    if has_entities and "create_all" not in all_backend and "alembic" not in all_backend.lower():
        issues.append({
            "target": "backend", "severity": "high", "file": "backend/app/main.py", "line": 1,
            "description": "定义了数据实体但未建表（缺 Base.metadata.create_all），启动后访问接口会因表不存在而 500。",
            "fix_instruction": "在应用启动时调用 Base.metadata.create_all(bind=engine) 自动建表。",
        })
    return issues


def _build_review_report(state: PipelineState) -> dict[str, Any]:
    blueprint: ProjectBlueprint = state.get("blueprint") or {}
    backend_files = parse_code_blocks(state["backend_code"])
    frontend_files = parse_code_blocks(state["frontend_code"])
    issues: list[dict[str, Any]] = [dict(item) for item in state.get("build_issues", [])]

    endpoints = blueprint.get("endpoints", [])
    ui_routes = blueprint.get("ui_routes", [])

    # 跨层一致性检查
    backend_signatures = _extract_backend_route_signatures(backend_files)
    frontend_api = frontend_files.get("frontend/src/services/api.ts", "")
    frontend_app = frontend_files.get("frontend/src/App.tsx", "")
    react_route_shapes = _extract_react_route_paths(frontend_app)

    for endpoint in endpoints:
        sig = endpoint_signature(endpoint)
        if sig not in backend_signatures:
            issues.append(
                {
                    "target": "backend",
                    "severity": "high",
                    "file": "backend/app/routes/",
                    "line": 1,
                    "description": f"后端未实现 endpoint：{sig}",
                    "fix_instruction": f"在对应路由文件中实现 {sig}",
                }
            )
        ep_path = endpoint.get("path", "")
        # 跳过纯后端内部接口（健康检查等），前端不需要调用
        if ep_path in ("/health", "/metrics", "/ping", "/ready", "/live"):
            continue
        # 跳过子资源日志/历史类接口（路径以 /logs、/history、/audit 结尾），前端通常不直接调用
        if any(ep_path.rstrip("/").endswith(suffix) for suffix in ("/logs", "/history", "/audit", "/events")):
            continue
        if not any(m in frontend_api for m in _endpoint_markers(ep_path)):
            issues.append(
                {
                    "target": "frontend",
                    "severity": "medium",
                    "file": "frontend/src/services/api.ts",
                    "line": 1,
                    "description": f"前端 api.ts 未覆盖 endpoint：{sig}",
                    "fix_instruction": f"补充 {sig} 的请求函数",
                }
            )

    for route in ui_routes:
        route_path = route.get("path", "")
        if not route_path:
            continue
        # 按「路径形状」比对：把 {id}/{articleId}/:id/:articleId 都归一成占位符，
        # 只要静态段与参数位置一致即视为已实现，避免参数命名不同导致的假阳性返工。
        if _path_shape(route_path) not in react_route_shapes:
            issues.append(
                {
                    "target": "frontend",
                    "severity": "medium",
                    "file": "frontend/src/App.tsx",
                    "line": 1,
                    "description": f"App.tsx 缺少路由：{route['path']}",
                    "fix_instruction": f"补充 <Route path=\"{route['path']}\" .../>",
                }
            )

    # 确定性「可运行性」检查：CSS 类名一致性 + 后端 CORS/建表
    issues.extend(_check_css_class_consistency(frontend_files))
    issues.extend(_check_backend_runnability(backend_files, blueprint))

    dimensions = {
        "blueprint_alignment": {"passed": len(issues) == 0, "issues": len(issues)},
        "build_verification": {
            "passed": len(state.get("build_issues", [])) == 0,
            "issues": len(state.get("build_issues", [])),
        },
    }
    passed = not issues
    summary = (
        "blueprint 对齐与构建验证均通过，可进入部署。"
        if passed
        else "存在 blueprint 偏离或构建错误，需要 backend/frontend 返工。"
    )
    return {
        "passed": passed,
        "dimensions": dimensions,
        "issues": issues,
        "build_report": state.get("build_report", ""),
        "placeholder_files": state.get("placeholder_files", []),
        "missing_files": state.get("missing_files", []),
        "summary": summary,
    }


def _build_test_code() -> str:
    return """```python:backend/tests/test_healthcheck.py
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
```

```tsx:frontend/src/__tests__/app.smoke.test.tsx
import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import App from '../App';

describe('App', () => {
  it('renders', () => {
    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );
  });
});
```"""


def _validate_review(review_report: str, test_code: str) -> list[str]:
    issues: list[str] = []
    try:
        parse_json_safe(review_report)
    except ValueError:
        issues.append("review_report 非法 JSON")
    files = parse_code_blocks(test_code)
    if "backend/tests/test_healthcheck.py" not in files:
        issues.append("缺少后端冒烟测试")
    return issues


def tech_lead_node(state: PipelineState) -> dict:
    node_name = "tech_lead"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    review = _build_review_report(state)
    review_report = json.dumps(review, ensure_ascii=False, indent=2)
    test_code = _build_test_code()

    LAST_REPORT_PATH.write_text(review_report, encoding="utf-8")
    iter_path = ATTEMPT_DIR / f"review_iter{state.get('iteration', 0)}.json"
    iter_path.write_text(review_report, encoding="utf-8")
    LAST_TEST_PATH.write_text(test_code, encoding="utf-8")

    issues = _validate_review(review_report, test_code)
    print(f"[{node_name}] 完成")
    if issues:
        errors = list(state["errors"])
        errors.append("tech_lead 输出未通过自检")
        errors.extend(issues)
        return {
            "review_report": review_report,
            "test_code": test_code,
            "pending_issues": review["issues"],
            "iteration": state["iteration"] + 1,
            "errors": errors,
        }
    return {
        "review_report": review_report,
        "test_code": test_code,
        "pending_issues": review["issues"],
        "iteration": state["iteration"] + 1,
    }
