from pathlib import Path
import hashlib
import json
import shutil

from state import PipelineState
from .code_quality import fix_python_source, fix_requirements, ensure_gui_requirements
from .parser import parse_code_blocks


def _write_text_file(file_path: Path, content: str) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")


def _write_project_docs(variant_dir: Path, state: PipelineState) -> list[str]:
    """把 state['project_docs'] (文件名→markdown) 写到产物里（通常在 docs/ 下）。
    返回写出的相对路径列表，供 README/manifest 引用。"""
    docs = state.get("project_docs") or {}
    written: list[str] = []
    if not isinstance(docs, dict):
        return written
    # 清理上一次的 docs（幂等重跑）
    _remove_path(variant_dir / "docs")
    for rel_name, content in docs.items():
        if not isinstance(rel_name, str) or not isinstance(content, str) or not content.strip():
            continue
        safe_rel = rel_name.replace("\\", "/").lstrip("/")
        _write_text_file(variant_dir / Path(safe_rel), content)
        written.append(safe_rel)
    return sorted(written)


def clear_directory(directory: Path) -> None:
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True, exist_ok=True)


def _remove_path(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def _prepare_variant_directory(variant_dir: Path) -> None:
    variant_dir.mkdir(parents=True, exist_ok=True)
    # 清理上一次运行的代码产物（保留 run_summary.json 等元数据）
    for managed in ("backend", "frontend"):
        _remove_path(variant_dir / managed)
    for fixed_file in ("README.md", "manifest.json", "review_report.json",
                       "test_code.md", "start.bat", "start.sh"):
        _remove_path(variant_dir / fixed_file)
    for legacy in list(variant_dir.glob("untitled_*")):
        legacy.unlink(missing_ok=True)


def write_code_bundle(code_text: str, target_directory: Path) -> list[Path]:
    written_files: list[Path] = []
    seen_hashes: set[str] = set()
    # 先整体解析成 {路径: 内容}，应用 GUI 依赖防线（需跨文件：读 .py 的 import 决定补哪些库到
    # requirements.txt）。对 web 产物无副作用——只有 .py 真的 import ttkbootstrap/customtkinter 才动。
    parsed = ensure_gui_requirements(parse_code_blocks(code_text))
    for relative_path, content in parsed.items():
        if relative_path.endswith(".py"):
            content = fix_python_source(content)
        elif relative_path.endswith("requirements.txt"):
            content = fix_requirements(content)
        content_hash = hashlib.md5(content.encode("utf-8")).hexdigest()
        if content_hash in seen_hashes:
            continue
        seen_hashes.add(content_hash)
        # 路径分隔符统一用正斜杠交给 pathlib 解析：Windows 和 Linux 都能正确建出目录树。
        # （切勿手动把 "/" 换成 "\\"——在 Linux 容器里运行时 "\\" 是合法文件名字符，
        #  会把 backend/app/main.py 压成一个平铺文件，导致产物没有 backend 目录、起不来。）
        # 反向归一化：若 LLM 偶尔吐出反斜杠，也统一成正斜杠，再交给 pathlib。
        normalized_relative = relative_path.replace("\\", "/").lstrip("/")
        output_path = target_directory / Path(normalized_relative)
        _write_text_file(output_path, content)
        written_files.append(output_path)
    return written_files


def write_pipeline_output(state: PipelineState, output_directory: Path, variant_name: str) -> dict[str, str]:
    variant_dir = output_directory / variant_name
    _prepare_variant_directory(variant_dir)
    write_code_bundle(state["backend_code"], variant_dir)
    write_code_bundle(state["frontend_code"], variant_dir)

    blueprint = state.get("blueprint") or {}
    _write_launch_scripts(variant_dir, blueprint)

    readme = build_project_readme(state, variant_name)
    _write_text_file(variant_dir / "README.md", readme)

    doc_files = _write_project_docs(variant_dir, state)

    manifest = {
        "project_name": state["project_name"],
        "variant": variant_name,
        "has_errors": bool(state["errors"]),
        "pending_issues": len(state["pending_issues"]),
        "quality_score": state.get("quality_score", 0),
        "docs": doc_files,
        "files": sorted(
            str(path.relative_to(variant_dir)).replace("\\", "/")
            for path in variant_dir.rglob("*")
            if path.is_file()
            and "node_modules" not in path.parts
            and "dist" not in path.parts
            and "__pycache__" not in path.parts
        ),
    }
    _write_text_file(variant_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return {"variant_dir": str(variant_dir), "manifest_path": str(variant_dir / "manifest.json")}


def _write_launch_scripts(variant_dir: Path, blueprint: dict | None = None) -> None:
    tech_stack = (blueprint or {}).get("tech_stack") or {}
    backend_tech = tech_stack.get("backend", "fastapi+sqlite")
    frontend_tech = tech_stack.get("frontend", "react+vite+ts")

    # 后端启动命令
    if "express" in backend_tech or "node" in backend_tech:
        backend_install = "npm install"
        backend_start = "node src/index.js"
        backend_setup = f"""pushd "%ROOT%backend"
if not exist node_modules (
  call npm install
)
start "backend" cmd /k "node src/index.js"
popd"""
        backend_setup_sh = """cd "$ROOT/backend"
if [ ! -d node_modules ]; then npm install; fi
node src/index.js &
BACKEND_PID=$!"""
    elif "django" in backend_tech:
        backend_setup = f"""pushd "%ROOT%backend"
if not exist .venv (
  python -m venv .venv
)
call .venv\\Scripts\\activate.bat
python -m pip install --quiet -r requirements.txt
start "backend" cmd /k "call .venv\\Scripts\\activate.bat && python manage.py runserver 127.0.0.1:8000"
popd"""
        backend_setup_sh = """cd "$ROOT/backend"
if [ ! -d .venv ]; then python -m venv .venv; fi
source .venv/bin/activate
pip install --quiet -r requirements.txt
python manage.py runserver 127.0.0.1:8000 &
BACKEND_PID=$!"""
    else:
        # FastAPI / Flask 默认
        if "flask" in backend_tech:
            run_cmd = "flask run --host 127.0.0.1 --port 8000"
            run_cmd_sh = "flask run --host 127.0.0.1 --port 8000"
        else:
            run_cmd = "uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
            run_cmd_sh = "uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
        backend_setup = f"""pushd "%ROOT%backend"
if not exist .venv (
  python -m venv .venv
)
call .venv\\Scripts\\activate.bat
python -m pip install --quiet --disable-pip-version-check -r requirements.txt
start "backend" cmd /k "call .venv\\Scripts\\activate.bat && {run_cmd}"
popd"""
        backend_setup_sh = f"""cd "$ROOT/backend"
if [ ! -d .venv ]; then python -m venv .venv; fi
source .venv/bin/activate
pip install --quiet --disable-pip-version-check -r requirements.txt
{run_cmd_sh} &
BACKEND_PID=$!"""

    # 前端启动命令（所有 npm 项目都一样）
    frontend_setup = """pushd "%ROOT%frontend"
if not exist node_modules (
  call npm install
)
start "frontend" cmd /k "npm run dev"
popd"""
    frontend_setup_sh = """cd "$ROOT/frontend"
if [ ! -d node_modules ]; then npm install; fi
npm run dev &
FRONTEND_PID=$!"""

    start_bat = f"""@echo off
setlocal
set ROOT=%~dp0

{backend_setup}

{frontend_setup}

echo.
echo Backend:  http://127.0.0.1:8000
echo Frontend: http://127.0.0.1:5173
echo.
endlocal
"""

    start_sh = f"""#!/usr/bin/env bash
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"

{backend_setup_sh}

{frontend_setup_sh}

echo "Backend PID=$BACKEND_PID  http://127.0.0.1:8000"
echo "Frontend PID=$FRONTEND_PID http://127.0.0.1:5173"
trap 'kill $BACKEND_PID $FRONTEND_PID 2>/dev/null' EXIT
wait
"""

    (variant_dir / "start.bat").write_text(start_bat, encoding="utf-8")
    sh_path = variant_dir / "start.sh"
    sh_path.write_text(start_sh, encoding="utf-8")
    try:
        sh_path.chmod(0o755)
    except OSError:
        pass


def write_python_output(state: PipelineState, output_directory: Path, variant_name: str) -> dict[str, str]:
    """Write Python app output (app.py + requirements.txt + README)."""
    variant_dir = output_directory / variant_name
    variant_dir.mkdir(parents=True, exist_ok=True)

    # 清理旧 Web 管道遗留目录和 Python 文件
    for legacy_dir in ("backend", "frontend"):
        _remove_path(variant_dir / legacy_dir)
    for old in list(variant_dir.glob("*.py")) + list(variant_dir.glob("requirements.txt")):
        old.unlink(missing_ok=True)
    for old in variant_dir.glob("untitled_*"):
        old.unlink(missing_ok=True)

    written = write_code_bundle(state.get("python_code", ""), variant_dir)

    _write_python_launch_scripts(variant_dir, state)

    readme = _build_python_readme(state, variant_name)
    _write_text_file(variant_dir / "README.md", readme)

    doc_files = _write_project_docs(variant_dir, state)

    manifest = {
        "project_name": state["project_name"],
        "variant": variant_name,
        "app_type": state.get("app_type", "python_gui"),
        "app_framework": state.get("app_framework", ""),
        "has_errors": bool(state["errors"]),
        "quality_score": state.get("quality_score", 0),
        "docs": doc_files,
        "files": sorted(
            str(path.relative_to(variant_dir)).replace("\\", "/")
            for path in variant_dir.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        ),
    }
    _write_text_file(variant_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return {"variant_dir": str(variant_dir)}


def _write_python_launch_scripts(variant_dir: Path, state: PipelineState) -> None:
    framework = state.get("app_framework", "")
    has_requirements = (variant_dir / "requirements.txt").exists()

    if has_requirements:
        install_bat = "pip install -r requirements.txt\n"
        install_sh = "pip install -r requirements.txt\n"
    else:
        install_bat = ""
        install_sh = ""

    start_bat = f"""@echo off
{install_bat}python app.py
pause
"""
    start_sh = f"""#!/usr/bin/env bash
{install_sh}python app.py
"""
    (variant_dir / "start.bat").write_text(start_bat, encoding="utf-8")
    sh_path = variant_dir / "start.sh"
    sh_path.write_text(start_sh, encoding="utf-8")
    try:
        sh_path.chmod(0o755)
    except OSError:
        pass


def _build_python_readme(state: PipelineState, variant_name: str) -> str:
    framework = state.get("app_framework", "")
    run_hint = "python app.py"
    install_hint = ""
    if framework == "pygame":
        install_hint = "\n## 安装依赖\n```\npip install -r requirements.txt\n```\n"

    return f"""# {state["project_name"]} - {variant_name}

## 概览
- 需求输入：{state["user_input"]}
- 应用类型：{state.get("app_type", "")} / {framework}
- 当前错误数：{len(state["errors"])}
{install_hint}
## 一键启动
- Windows：双击 `start.bat`
- Linux / macOS：`bash start.sh`

## 手动运行
```
{run_hint}
```

## 项目文档（docs/）
- `docs/架构设计.md`、`docs/接口与数据.md`、`docs/测试与质量.md`、`docs/使用与部署.md`、`docs/运维手册.md`、`docs/用户手册.md`
- 质量评分：{state.get("quality_score", 0)} / 100

## SRS 摘要
{state["srs"][:600].strip()}
"""


def build_project_readme(state: PipelineState, variant_name: str) -> str:
    blueprint = state.get("blueprint") or {}
    tech_stack = blueprint.get("tech_stack", {}) if isinstance(blueprint, dict) else {}
    summary = blueprint.get("summary", "") if isinstance(blueprint, dict) else ""
    endpoint_lines = "\n".join(
        f"- {ep.get('method')} {ep.get('path')} — {ep.get('description', '')}"
        for ep in (blueprint.get("endpoints", []) if isinstance(blueprint, dict) else [])
    ) or "（无）"
    route_lines = "\n".join(
        f"- {r.get('path')} → {r.get('page')} ({r.get('page_kind')})"
        for r in (blueprint.get("ui_routes", []) if isinstance(blueprint, dict) else [])
    ) or "（无）"

    return f"""# {state["project_name"]} - {variant_name}

## 概览
- 需求输入：{state["user_input"]}
- 摘要：{summary}
- 技术栈：backend={tech_stack.get('backend', '')} | frontend={tech_stack.get('frontend', '')}
- 迭代次数：{state["iteration"]}
- 错误数：{len(state["errors"])}

## 一键启动
- Windows：双击 `start.bat`
- Linux / macOS：`bash start.sh`

启动后：
- 后端 http://127.0.0.1:8000  （Swagger UI: /docs）
- 前端 http://127.0.0.1:5173

## 项目文档（docs/）
- `docs/架构设计.md`、`docs/接口与数据.md`、`docs/测试与质量.md`、`docs/使用与部署.md`、`docs/运维手册.md`、`docs/用户手册.md`
- 质量评分：{state.get("quality_score", 0)} / 100

## 接口
{endpoint_lines}

## 页面路由
{route_lines}
"""
