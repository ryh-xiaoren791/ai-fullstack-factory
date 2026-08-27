"""ProjectBlueprint - structured contract shared between all roles.

每个角色之间不再用 markdown 反解析互传信息，而是读写这份结构化 JSON 蓝图。
"""
from __future__ import annotations

import json
from typing import Any, TypedDict


class FieldSpec(TypedDict, total=False):
    name: str
    type: str       # "int" | "str" | "datetime" | "bool" | "float" | "text"
    primary_key: bool
    unique: bool
    nullable: bool
    foreign_key: str  # "User.id"
    description: str


class EntitySpec(TypedDict, total=False):
    name: str       # "User"
    table: str      # "users"
    fields: list[FieldSpec]
    description: str


class EndpointSpec(TypedDict, total=False):
    method: str     # "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "WS"
    path: str       # "/api/articles/{id}"
    auth_required: bool
    description: str
    request_schema: dict[str, Any]   # JSON-Schema-ish: {"title": "str", "content": "str"}
    response_schema: dict[str, Any]
    error_codes: list[int]
    handler_module: str  # "auth" -> backend/app/routes/auth.py
    protocol: str        # "http"(默认) | "ws"（WebSocket 实时端点）
    content_type: str    # "json"(默认) | "multipart"（文件上传）| "form"


class ServiceSpec(TypedDict, total=False):
    name: str            # "email_service"
    purpose: str         # 一句话职责描述
    external_deps: list[str]  # 第三方依赖名（如 ["smtplib"]）；保持可运行，优先标准库


class UIRouteSpec(TypedDict, total=False):
    path: str           # "/articles/:id"
    page: str           # "ArticleDetailPage"
    page_kind: str      # "list" | "detail" | "form" | "generic"
    bound_endpoints: list[str]  # ["GET /api/articles/{id}"]
    auth_required: bool
    title: str


class TechStack(TypedDict, total=False):
    app_type: str       # "web" | "python_gui" | "python_cli"
    backend: str        # "fastapi+sqlite" | "flask+sqlite" | ""
    frontend: str       # "react+vite+ts" | ""
    framework: str      # for python: 自由选 "tkinter"|"ttkbootstrap"|"customtkinter"|"pyqt5"|"pyside6"|"pygame"|"flet"|"dearpygui"|"plain"
    # ── web 路线结构化能力字段（可运行为界：默认值都能零外部服务一键跑通）──
    database: str       # "sqlite"(默认) | "postgresql" | "mysql"；非 sqlite 仅作生产目标，本地仍用 SQLite 跑
    realtime: str       # "none"(默认) | "websocket" | "sse"（FastAPI 原生，无需 broker）
    background_tasks: str  # "none"(默认) | "fastapi"（进程内 BackgroundTasks，不引入 Celery/Redis）
    file_storage: str   # "none"(默认) | "local"（本地目录存储，无需 S3/MinIO）
    runtime_notes: str  # 例如：使用 SQLite 文件 ./data.db，零外部依赖


class ProjectBlueprint(TypedDict, total=False):
    project_name: str
    user_input: str
    summary: str
    tech_stack: TechStack
    entities: list[EntitySpec]
    endpoints: list[EndpointSpec]
    ui_routes: list[UIRouteSpec]
    services: list[ServiceSpec]       # 独立业务逻辑模块（邮件/导出/第三方集成等），可选
    non_functional: dict[str, str]   # {"performance": "...", "security": "..."}


# ───────────────────── 校验 ─────────────────────

class BlueprintValidationError(ValueError):
    pass


_VALID_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "WS"}
_VALID_APP_TYPES = {"web", "python_gui", "python_cli"}
# web 结构化能力字段的合法枚举（默认值都保证零外部服务可运行）
_VALID_TECH_ENUMS = {
    "database": {"sqlite", "postgresql", "mysql"},
    "realtime": {"none", "websocket", "sse"},
    "background_tasks": {"none", "fastapi"},
    "file_storage": {"none", "local"},
}


def validate_blueprint(blueprint: dict[str, Any]) -> list[str]:
    """返回错误列表；空列表表示合法。"""
    issues: list[str] = []
    if not isinstance(blueprint, dict):
        return ["blueprint 不是 JSON 对象"]

    tech_stack = blueprint.get("tech_stack") or {}
    if not isinstance(tech_stack, dict):
        issues.append("tech_stack 必须是对象")
    else:
        app_type = tech_stack.get("app_type")
        if app_type not in _VALID_APP_TYPES:
            issues.append(f"tech_stack.app_type 非法: {app_type}")
        if app_type == "web":
            if not tech_stack.get("backend"):
                issues.append("web 应用必须指定 tech_stack.backend")
            if not tech_stack.get("frontend"):
                issues.append("web 应用必须指定 tech_stack.frontend")
            # 结构化能力字段：若填写则必须是合法枚举（缺省=默认值，合法）
            for field, valid in _VALID_TECH_ENUMS.items():
                val = tech_stack.get(field)
                if val is not None and val != "" and val not in valid:
                    issues.append(
                        f"tech_stack.{field} 非法: {val}（合法值: {', '.join(sorted(valid))}）"
                    )
        elif app_type in {"python_gui", "python_cli"}:
            if not tech_stack.get("framework"):
                issues.append(f"{app_type} 应用必须指定 tech_stack.framework")

    if (tech_stack.get("app_type") or "") == "web":
        endpoints = blueprint.get("endpoints") or []
        if not isinstance(endpoints, list) or len(endpoints) < 1:
            issues.append("web 应用必须至少包含 1 个 endpoint")
        else:
            for index, endpoint in enumerate(endpoints):
                prefix = f"endpoints[{index}]"
                if not isinstance(endpoint, dict):
                    issues.append(f"{prefix} 不是对象")
                    continue
                if endpoint.get("method") not in _VALID_METHODS:
                    issues.append(f"{prefix}.method 非法: {endpoint.get('method')}")
                path = endpoint.get("path") or ""
                if not isinstance(path, str) or not path.startswith("/"):
                    issues.append(f"{prefix}.path 必须以 / 开头")

        ui_routes = blueprint.get("ui_routes") or []
        if not isinstance(ui_routes, list) or len(ui_routes) < 1:
            issues.append("web 应用必须至少包含 1 个 ui_route")
        else:
            issues.extend(_validate_ui_routes(ui_routes, endpoints if isinstance(endpoints, list) else []))

    return issues


# page_kind → 该类页面至少应绑定的 HTTP 方法（任一即可），用于在校验期就抓出
# 「列表页没绑读接口」「表单页没绑写接口」这类下游要返工一整轮才发现的契约漏洞。
_PAGE_KIND_REQUIRED_METHODS = {
    "list": {"GET"},
    "detail": {"GET"},
    "form": {"POST", "PUT", "PATCH"},
}


def _validate_ui_routes(ui_routes: list[Any], endpoints: list[Any]) -> list[str]:
    issues: list[str] = []
    # 真实存在的 endpoint 签名集合（方法 + 归一化路径）
    known: set[str] = set()
    for ep in endpoints:
        if isinstance(ep, dict) and ep.get("method") and ep.get("path"):
            known.add(f"{str(ep['method']).upper()} {normalize_route_path(str(ep['path']))}")

    for index, route in enumerate(ui_routes):
        prefix = f"ui_routes[{index}]"
        if not isinstance(route, dict):
            issues.append(f"{prefix} 不是对象")
            continue
        bound = route.get("bound_endpoints") or []
        if not isinstance(bound, list) or not bound:
            issues.append(f"{prefix}.bound_endpoints 不能为空（页面会没有数据）")
            continue

        bound_methods: set[str] = set()
        for sig in bound:
            if not isinstance(sig, str) or " " not in sig:
                issues.append(f"{prefix}.bound_endpoints 格式应为 '方法 路径': {sig}")
                continue
            method, _, path = sig.partition(" ")
            bound_methods.add(method.upper())
            norm = f"{method.upper()} {normalize_route_path(path)}"
            if norm not in known:
                issues.append(f"{prefix}.bound_endpoints 引用了不存在的 endpoint: {sig}")

        required = _PAGE_KIND_REQUIRED_METHODS.get(route.get("page_kind") or "")
        if required and not (bound_methods & required):
            issues.append(
                f"{prefix} page_kind={route.get('page_kind')} 至少需绑定 {'/'.join(sorted(required))} 之一"
            )
    return issues


def parse_blueprint(text: str) -> ProjectBlueprint:
    """把 LLM 的输出（可能包含围栏代码块、解释文字）解析成 blueprint。"""
    from utils.parser import parse_json_safe

    try:
        data = parse_json_safe(text)
    except ValueError as exc:
        raise BlueprintValidationError(f"无法解析 blueprint JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise BlueprintValidationError("blueprint 顶层必须是对象")

    issues = validate_blueprint(data)
    if issues:
        raise BlueprintValidationError("blueprint 校验失败: " + "; ".join(issues))
    return data  # type: ignore[return-value]


# ───────────────────── 衍生工具 ─────────────────────

def normalize_route_path(path: str) -> str:
    """把 /api/articles/{id} 与 /api/articles/:id 归一化。"""
    import re
    normalized = re.sub(r"\{[^}]+\}", "{id}", path)
    normalized = re.sub(r":[a-zA-Z_][a-zA-Z0-9_]*", "{id}", normalized)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    return normalized.rstrip("/") or "/"


def endpoint_signature(endpoint: EndpointSpec) -> str:
    return f"{endpoint['method']} {normalize_route_path(endpoint['path'])}"


def derive_handler_module(path: str) -> str:
    segments = [s for s in path.strip("/").split("/") if s and s != "api"]
    return segments[0] if segments else "misc"


def backend_route_files(blueprint: ProjectBlueprint) -> list[str]:
    seen: set[str] = set()
    files: list[str] = []
    for endpoint in blueprint.get("endpoints", []):
        module = endpoint.get("handler_module") or derive_handler_module(endpoint.get("path", ""))
        path = f"backend/app/routes/{module}.py"
        if path not in seen:
            seen.add(path)
            files.append(path)
    return files


def required_backend_files(blueprint: ProjectBlueprint) -> list[str]:
    """根据蓝图推断后端需要的文件清单（框架无关，仅用于 prompt 提示，不做强制校验）。"""
    tech = (blueprint.get("tech_stack") or {}).get("backend", "fastapi+sqlite")
    if "express" in tech or "node" in tech:
        base = ["backend/package.json", "backend/src/index.js"]
    elif "django" in tech:
        base = ["backend/requirements.txt", "backend/manage.py"]
    else:
        # fastapi / flask 等 Python 框架
        base = ["backend/requirements.txt", "backend/app/main.py"]
    return base


def blueprint_to_text(blueprint: ProjectBlueprint) -> str:
    return json.dumps(blueprint, ensure_ascii=False, indent=2)
