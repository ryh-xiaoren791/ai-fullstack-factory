"""从 output/ 的真实产物抽取精选案例 → website/src/data/cases.json。

官网展示页和生成器 Demo 都消费这份数据，确保展示的是真实运行指标，而非编造。
只收录无错误（passed 或 build/pending 问题为 0）的案例。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "output"
DATA_DIR = ROOT / "website" / "src" / "data"

ROLE_LABELS = {
    "requirements_analyst": "需求分析",
    "system_architect": "系统架构",
    "uiux_designer": "UI 设计",
    "backend_developer": "后端开发",
    "frontend_developer_scaffold": "前端骨架",
    "frontend_developer_pages": "前端页面",
    "frontend_developer": "前端开发",
    "python_developer": "Python 开发",
    "design_enhance": "设计增强",
}


def _clean_input(text: str) -> str:
    return " ".join((text or "").split())


def _aggregate_metrics(metrics_by_role: dict) -> dict:
    roles = []
    total_tokens = 0
    total_calls = 0
    for role, m in (metrics_by_role or {}).items():
        if not isinstance(m, dict):
            continue
        tokens = m.get("total_tokens") or 0
        total_tokens += tokens
        total_calls += m.get("calls") or 0
        roles.append({
            "role": role,
            "label": ROLE_LABELS.get(role, role),
            "calls": m.get("calls") or 0,
            "elapsed_sec": round(m.get("elapsed_sec") or 0, 1),
            "total_tokens": tokens,
        })
    return {"roles": roles, "total_tokens": total_tokens, "total_calls": total_calls}


def _load_case(summary_path: Path) -> dict | None:
    variant_dir = summary_path.parent
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    manifest_path = variant_dir / "manifest.json"
    files = []
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            files = [f for f in manifest.get("files", []) if "node_modules" not in f]
        except (json.JSONDecodeError, OSError):
            pass

    # 只收录干净的案例
    clean = (
        summary.get("passed")
        or (summary.get("build_issues_count", 0) == 0 and summary.get("pending_issues_count", 0) == 0)
    )
    if not clean:
        return None

    metrics = _aggregate_metrics(summary.get("metrics_by_role"))
    return {
        "user_input": _clean_input(summary.get("user_input", "")),
        "app_type": summary.get("app_type", ""),
        "app_framework": summary.get("app_framework", ""),
        "elapsed_sec": round(summary.get("total_elapsed_sec") or 0, 1),
        "file_count": len(files),
        "total_tokens": metrics["total_tokens"],
        "total_calls": metrics["total_calls"],
        "roles": metrics["roles"],
    }


def main() -> int:
    if not OUTPUT_DIR.exists():
        print(f"未找到 output 目录：{OUTPUT_DIR}")
        return 1

    cases = []
    for summary_path in sorted(OUTPUT_DIR.glob("*/ai_fullstack/run_summary.json")):
        case = _load_case(summary_path)
        if case:
            cases.append(case)

    # web 和 python 案例都保留，按文件数降序（更"丰满"的排前面）
    cases.sort(key=lambda c: c["file_count"], reverse=True)

    web = [c for c in cases if c["app_type"] == "web"]
    python = [c for c in cases if c["app_type"] != "web"]

    payload = {
        "stats": {
            "total_cases": len(cases),
            "web_cases": len(web),
            "python_cases": len(python),
            "avg_elapsed_sec": round(sum(c["elapsed_sec"] for c in cases) / len(cases), 1) if cases else 0,
        },
        "cases": cases,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DATA_DIR / "cases.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {out_path}：{len(cases)} 个案例（web={len(web)}, python={len(python)}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
