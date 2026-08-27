import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from state import PipelineState
from utils.file_writer import write_code_bundle

ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "build_verification"
LAST_REPORT_PATH = ATTEMPT_DIR / "last_report.json"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_NPM_CACHE_DIR = _PROJECT_ROOT / ".npm_cache"
_PIP_CACHE_DIR = _PROJECT_ROOT / ".pip_cache"


def _run_process(command: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    resolved_command = list(command)
    if os.name == "nt" and resolved_command:
        if resolved_command[0] == "npm":
            resolved_command[0] = "npm.cmd"
        elif resolved_command[0] == "npx":
            resolved_command[0] = "npx.cmd"
    return subprocess.run(
        resolved_command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _to_relative_path(raw_path: str, project_root: Path, target: str) -> str:
    candidate = raw_path.strip().replace("\\", "/")
    if not candidate:
        return f"{target}/unknown"
    try:
        return str(Path(candidate).resolve().relative_to(project_root.resolve())).replace("\\", "/")
    except ValueError:
        if candidate.startswith("src/"):
            return f"frontend/{candidate}"
        if candidate.startswith("app/"):
            return f"backend/{candidate}"
        return candidate


def _fallback_issue(target: str, file_path: str, output: str, exit_code: int) -> dict[str, Any]:
    meaningful_lines = [line.strip() for line in output.splitlines() if line.strip()]
    message = meaningful_lines[-1] if meaningful_lines else f"{target} 构建失败，退出码 {exit_code}"
    return {
        "target": target,
        "severity": "high",
        "file": file_path,
        "line": 1,
        "description": f"编译器报错：{message}",
        "fix_instruction": "修复对应编译错误，确保项目可安装并通过构建验证。",
        "source": "build_verification",
    }


def _parse_frontend_build_output(output: str, project_root: Path) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    patterns = [
        re.compile(r"(?P<file>[^\r\n]+?)\((?P<line>\d+),(?P<column>\d+)\): error [A-Z0-9]+: (?P<message>.+)"),
        re.compile(r"(?P<file>[^\r\n]+?):(?P<line>\d+):(?P<column>\d+) - error [A-Z0-9]+: (?P<message>.+)"),
    ]
    seen: set[tuple[str, int, str]] = set()
    for line in output.splitlines():
        for pattern in patterns:
            match = pattern.search(line)
            if not match:
                continue
            file_path = _to_relative_path(match.group("file"), project_root, "frontend")
            line_no = int(match.group("line"))
            message = match.group("message").strip()
            key = (file_path, line_no, message)
            if key in seen:
                break
            seen.add(key)
            issues.append(
                {
                    "target": "frontend",
                    "severity": "high",
                    "file": file_path,
                    "line": line_no,
                    "description": f"编译器报错：{message}",
                    "fix_instruction": f"修复 TypeScript 编译错误：{message}",
                    "source": "build_verification",
                }
            )
            break
    return issues


def _parse_backend_build_output(output: str, project_root: Path) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    file_matches = list(re.finditer(r'File "([^"]+)", line (\d+)', output))
    meaningful_lines = [line.strip() for line in output.splitlines() if line.strip()]
    final_message = meaningful_lines[-1] if meaningful_lines else "后端导入验证失败"
    if not file_matches:
        return [_fallback_issue("backend", "backend/app/main.py", output, 1)]
    seen: set[tuple[str, int, str]] = set()
    for match in file_matches:
        file_path = _to_relative_path(match.group(1), project_root, "backend")
        line_no = int(match.group(2))
        key = (file_path, line_no, final_message)
        if key in seen:
            continue
        seen.add(key)
        issues.append(
            {
                "target": "backend",
                "severity": "high",
                "file": file_path,
                "line": line_no,
                "description": f"编译器报错：{final_message}",
                "fix_instruction": "修复 Python 导入/语法/依赖错误，确保 `from app.main import app` 可成功执行。",
                "source": "build_verification",
            }
        )
    return issues


def _verify_frontend(frontend_dir: Path, project_root: Path, tech_stack: str = "") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not (frontend_dir / "package.json").exists():
        issue = _fallback_issue("frontend", "frontend/package.json", "缺少 frontend/package.json", 1)
        return [issue], {"target": "frontend", "install_exit_code": 1, "build_exit_code": None}

    install_proc = _run_process(
        ["npm", "install", "--no-audit", "--no-fund", "--cache", str(_NPM_CACHE_DIR)],
        cwd=frontend_dir,
        timeout=300,
    )
    if install_proc.returncode != 0:
        issue = _fallback_issue(
            "frontend",
            "frontend/package.json",
            install_proc.stdout + "\n" + install_proc.stderr,
            install_proc.returncode,
        )
        return [issue], {
            "target": "frontend",
            "install_exit_code": install_proc.returncode,
            "build_exit_code": None,
        }

    # 根据技术栈选择构建命令：TypeScript 项目用 tsc --noEmit，其他用 npm run build
    has_ts = (frontend_dir / "tsconfig.json").exists()
    if has_ts:
        build_proc = _run_process(["npx", "tsc", "--noEmit"], cwd=frontend_dir, timeout=300)
    else:
        build_proc = _run_process(["npm", "run", "build"], cwd=frontend_dir, timeout=300)

    if build_proc.returncode == 0:
        return [], {"target": "frontend", "install_exit_code": 0, "build_exit_code": 0}

    output = build_proc.stdout + "\n" + build_proc.stderr
    issues = _parse_frontend_build_output(output, project_root)
    if not issues:
        entry = "frontend/src/main.tsx" if has_ts else "frontend/src/index.js"
        issues = [_fallback_issue("frontend", entry, output, build_proc.returncode)]
    return issues, {
        "target": "frontend",
        "install_exit_code": 0,
        "build_exit_code": build_proc.returncode,
    }


def _verify_backend(backend_dir: Path, project_root: Path, tech_stack: str = "") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    # Node.js 后端（Express 等）
    if (backend_dir / "package.json").exists() and not (backend_dir / "requirements.txt").exists():
        install_proc = _run_process(
            ["npm", "install", "--no-audit", "--no-fund", "--prefer-offline", "--cache", str(_NPM_CACHE_DIR)],
            cwd=backend_dir,
            timeout=600,
        )
        if install_proc.returncode != 0:
            issue = _fallback_issue("backend", "backend/package.json", install_proc.stdout + "\n" + install_proc.stderr, install_proc.returncode)
            return [issue], {"target": "backend", "install_exit_code": install_proc.returncode, "build_exit_code": None}
        # Node.js 语法检查：用 node --check 检查入口文件
        entry_candidates = ["src/index.js", "src/app.js", "index.js", "app.js"]
        entry = next((e for e in entry_candidates if (backend_dir / e).exists()), None)
        if entry:
            check_proc = _run_process(["node", "--check", entry], cwd=backend_dir, timeout=60)
            if check_proc.returncode != 0:
                issue = _fallback_issue("backend", f"backend/{entry}", check_proc.stdout + "\n" + check_proc.stderr, check_proc.returncode)
                return [issue], {"target": "backend", "install_exit_code": 0, "build_exit_code": check_proc.returncode}
        return [], {"target": "backend", "install_exit_code": 0, "build_exit_code": 0}

    # Python 后端（FastAPI / Flask / Django 等）
    if not (backend_dir / "requirements.txt").exists():
        issue = _fallback_issue("backend", "backend/requirements.txt", "缺少 backend/requirements.txt", 1)
        return [issue], {"target": "backend", "install_exit_code": 1, "build_exit_code": None}

    install_proc = _run_process(
        [sys.executable, "-m", "pip", "install",
         "-i", "https://pypi.tuna.tsinghua.edu.cn/simple",
         "--trusted-host", "pypi.tuna.tsinghua.edu.cn",
         "-r", "requirements.txt",
         "--cache-dir", str(_PIP_CACHE_DIR)],
        cwd=backend_dir,
        timeout=120,
    )
    if install_proc.returncode != 0:
        issue = _fallback_issue(
            "backend",
            "backend/requirements.txt",
            install_proc.stdout + "\n" + install_proc.stderr,
            install_proc.returncode,
        )
        return [issue], {
            "target": "backend",
            "install_exit_code": install_proc.returncode,
            "build_exit_code": None,
        }

    import_proc = _run_process([sys.executable, "-c", "from app.main import app"], cwd=backend_dir)
    if import_proc.returncode == 0:
        return [], {"target": "backend", "install_exit_code": 0, "build_exit_code": 0}

    output = import_proc.stdout + "\n" + import_proc.stderr
    issues = _parse_backend_build_output(output, project_root)
    return issues, {
        "target": "backend",
        "install_exit_code": 0,
        "build_exit_code": import_proc.returncode,
    }


def build_verification_node(state: PipelineState) -> dict:
    node_name = "build_verification"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    build_issues: list[dict[str, Any]] = []
    report_items: list[dict[str, Any]] = []

    blueprint = state.get("blueprint") or {}
    tech_stack = blueprint.get("tech_stack") or {}
    frontend_tech = tech_stack.get("frontend", "")
    backend_tech = tech_stack.get("backend", "")

    with tempfile.TemporaryDirectory(prefix="pipeline_build_verify_") as temp_dir:
        temp_root = Path(temp_dir)
        project_root = temp_root / "project"
        project_root.mkdir(parents=True, exist_ok=True)

        write_code_bundle(state["frontend_code"], project_root)
        write_code_bundle(state["backend_code"], project_root)

        frontend_issues, frontend_report = _verify_frontend(project_root / "frontend", project_root, frontend_tech)
        backend_issues, backend_report = _verify_backend(project_root / "backend", project_root, backend_tech)
        build_issues.extend(frontend_issues)
        build_issues.extend(backend_issues)
        report_items.extend([frontend_report, backend_report])

    build_report = json.dumps(
        {
            "passed": not build_issues,
            "issues_count": len(build_issues),
            "reports": report_items,
        },
        ensure_ascii=False,
        indent=2,
    )
    LAST_REPORT_PATH.write_text(build_report, encoding="utf-8")
    iteration = state.get("iteration", 0)
    iter_path = ATTEMPT_DIR / f"report_iter{iteration}.json"
    iter_path.write_text(build_report, encoding="utf-8")
    print(f"[{node_name}] 完成")
    merged_pending_issues = list(state["pending_issues"]) + build_issues
    return {
        "build_report": build_report,
        "build_issues": build_issues,
        "pending_issues": merged_pending_issues,
    }
