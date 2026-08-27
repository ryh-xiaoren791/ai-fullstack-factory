"""contract / parser 回归测试：锁定 blueprint 校验和代码块解析的核心行为。"""
import pytest

from contract import (
    BlueprintValidationError,
    parse_blueprint,
    validate_blueprint,
    normalize_route_path,
    endpoint_signature,
)
from utils.parser import parse_code_blocks, parse_json_safe, load_prompt_sections


VALID_WEB_BLUEPRINT = {
    "tech_stack": {"app_type": "web", "backend": "fastapi+sqlite", "frontend": "react+vite+ts"},
    "summary": "测试用蓝图",
    "entities": [{"name": "Item", "table": "items", "fields": [{"name": "id", "type": "int"}]}],
    "endpoints": [{"method": "GET", "path": "/api/items", "handler_module": "items"}],
    "ui_routes": [{"path": "/", "page": "ItemListPage", "page_kind": "list",
                   "bound_endpoints": ["GET /api/items"]}],
}


def test_valid_web_blueprint_passes():
    assert validate_blueprint(VALID_WEB_BLUEPRINT) == []


# ───────────── B3 蓝图自校验 ─────────────

def test_bound_endpoint_must_exist():
    """bound_endpoints 引用不存在的 endpoint 应报错（校验期抓出，不拖到 tech_lead）。"""
    bad = {**VALID_WEB_BLUEPRINT,
           "ui_routes": [{"path": "/", "page": "P", "page_kind": "list",
                          "bound_endpoints": ["GET /api/ghosts"]}]}
    issues = validate_blueprint(bad)
    assert any("不存在的 endpoint" in i for i in issues)


def test_empty_bound_endpoints_fails():
    bad = {**VALID_WEB_BLUEPRINT,
           "ui_routes": [{"path": "/", "page": "P", "page_kind": "list", "bound_endpoints": []}]}
    issues = validate_blueprint(bad)
    assert any("bound_endpoints" in i for i in issues)


def test_form_page_needs_write_verb():
    """form 页只绑了 GET（没有写动词）应报错。"""
    bp = {**VALID_WEB_BLUEPRINT,
          "endpoints": [{"method": "GET", "path": "/api/items"}],
          "ui_routes": [{"path": "/", "page": "FormP", "page_kind": "form",
                         "bound_endpoints": ["GET /api/items"]}]}
    issues = validate_blueprint(bp)
    assert any("page_kind=form" in i for i in issues)


def test_path_param_rename_still_resolves():
    """bound 用 {id}、endpoint 用 :id（或反之）应归一化后匹配，不误报。"""
    bp = {**VALID_WEB_BLUEPRINT,
          "endpoints": [{"method": "GET", "path": "/api/items/:itemId"}],
          "ui_routes": [{"path": "/x", "page": "D", "page_kind": "detail",
                         "bound_endpoints": ["GET /api/items/{id}"]}]}
    assert validate_blueprint(bp) == []


def test_web_blueprint_missing_frontend_fails():
    bad = {**VALID_WEB_BLUEPRINT, "tech_stack": {"app_type": "web", "backend": "fastapi+sqlite"}}
    issues = validate_blueprint(bad)
    assert any("frontend" in i for i in issues)


def test_invalid_app_type_fails():
    bad = {**VALID_WEB_BLUEPRINT, "tech_stack": {"app_type": "mobile"}}
    issues = validate_blueprint(bad)
    assert any("app_type" in i for i in issues)


def test_invalid_method_fails():
    bad = {**VALID_WEB_BLUEPRINT, "endpoints": [{"method": "FETCH", "path": "/x"}]}
    issues = validate_blueprint(bad)
    assert any("method" in i for i in issues)


def test_parse_blueprint_from_fenced_json():
    text = '```json\n{"tech_stack": {"app_type": "web", "backend": "fastapi+sqlite", "frontend": "react+vite+ts"}, "endpoints": [{"method": "GET", "path": "/health"}], "ui_routes": [{"path": "/", "page": "Home", "page_kind": "generic", "bound_endpoints": ["GET /health"]}]}\n```'
    bp = parse_blueprint(text)
    assert bp["tech_stack"]["app_type"] == "web"


def test_parse_blueprint_rejects_garbage():
    with pytest.raises(BlueprintValidationError):
        parse_blueprint("这不是 JSON")


def test_normalize_route_path():
    assert normalize_route_path("/api/articles/{id}") == "/api/articles/{id}"
    assert normalize_route_path("/api/articles/:slug") == "/api/articles/{id}"
    assert endpoint_signature({"method": "GET", "path": "/api/x/:id"}) == "GET /api/x/{id}"


def test_parse_code_blocks_with_path():
    text = "```python:backend/app/main.py\nprint('hi')\n```"
    files = parse_code_blocks(text)
    assert files == {"backend/app/main.py": "print('hi')"}


def test_parse_json_safe_repairs_truncated():
    truncated = '{"a": 1, "b": 2, "c": 3'
    assert parse_json_safe(truncated) == {"a": 1, "b": 2, "c": 3}
