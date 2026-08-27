import argparse
import json
import sys
from pathlib import Path
import time

from graph import build_pipeline
from state import PipelineState, create_initial_state
from utils.file_writer import write_pipeline_output, write_python_output
from utils.llm import get_metrics, reset_metrics


def _log(message: str) -> None:
    print(message, flush=True)


def run_ai_pipeline(user_input: str) -> PipelineState:
    reset_metrics()
    pipeline = build_pipeline()
    initial_state = create_initial_state(user_input)
    # recursion_limit：加质量环后最坏路径约 22 步，默认 25 余量太小（审计 HIGH #2）。给到 60 留足缓冲。
    result = pipeline.invoke(initial_state, config={"recursion_limit": 60})
    return PipelineState(**result)


def write_variant_artifacts(state: PipelineState, output_root: Path, variant_name: str) -> Path:
    project_root = output_root / state["project_name"]
    project_root.mkdir(parents=True, exist_ok=True)
    app_type = state.get("app_type") or "web"
    if app_type == "web":
        write_pipeline_output(state, project_root, variant_name)
        variant_dir = project_root / variant_name
        (variant_dir / "review_report.json").write_text(state["review_report"], encoding="utf-8")
        (variant_dir / "test_code.md").write_text(state["test_code"], encoding="utf-8")
    else:
        write_python_output(state, project_root, variant_name)
        variant_dir = project_root / variant_name
    return variant_dir


def write_metrics_artifacts(output_dir: Path) -> Path:
    metrics_path = output_dir / "llm_metrics.json"
    metrics_path.write_text(json.dumps(get_metrics(), ensure_ascii=False, indent=2), encoding="utf-8")
    return metrics_path


def _summarize_metrics() -> dict:
    metrics = get_metrics()
    by_role: dict[str, dict[str, float | int | None]] = {}
    for item in metrics:
        role = str(item.get("role") or "unknown")
        summary = by_role.setdefault(
            role,
            {
                "calls": 0,
                "elapsed_sec": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
        summary["calls"] = int(summary["calls"]) + 1
        summary["elapsed_sec"] = round(float(summary["elapsed_sec"]) + float(item.get("elapsed_sec") or 0.0), 2)
        summary["prompt_tokens"] = int(summary["prompt_tokens"]) + int(item.get("prompt_tokens") or 0)
        summary["completion_tokens"] = int(summary["completion_tokens"]) + int(item.get("completion_tokens") or 0)
        summary["total_tokens"] = int(summary["total_tokens"]) + int(item.get("total_tokens") or 0)
    return {"items": metrics, "by_role": by_role}


def _print_metrics_table(by_role: dict, total_elapsed_sec: float) -> None:
    """在终端打印角色消耗汇总表。"""
    col_role  = 30
    col_calls =  5
    col_time  =  8
    col_pct   =  6
    col_in    =  8
    col_out   =  8
    col_total =  8

    header = (
        f"{'角色':<{col_role}} {'调用':>{col_calls}} {'用时(s)':>{col_time}} {'占比':>{col_pct}}"
        f" {'输入tok':>{col_in}} {'输出tok':>{col_out}} {'合计tok':>{col_total}}"
    )
    sep = "-" * len(header)

    print("\n" + sep)
    print(header)
    print(sep)

    total_tokens = 0
    total_in = 0
    total_out = 0
    total_calls = 0
    total_role_time = 0.0

    for role, m in by_role.items():
        elapsed = float(m.get("elapsed_sec") or 0)
        pct = f"{elapsed / total_elapsed_sec * 100:.1f}%" if total_elapsed_sec > 0 else "-"
        calls = int(m.get("calls") or 0)
        in_tok = int(m.get("prompt_tokens") or 0)
        out_tok = int(m.get("completion_tokens") or 0)
        tot_tok = int(m.get("total_tokens") or 0)

        print(
            f"{role:<{col_role}} {calls:>{col_calls}} {elapsed:>{col_time}.1f} {pct:>{col_pct}}"
            f" {in_tok:>{col_in},} {out_tok:>{col_out},} {tot_tok:>{col_total},}"
        )

        total_calls += calls
        total_role_time += elapsed
        total_in += in_tok
        total_out += out_tok
        total_tokens += tot_tok

    print(sep)
    wall_pct = f"{total_role_time / total_elapsed_sec * 100:.1f}%" if total_elapsed_sec > 0 else "-"
    print(
        f"{'合计':<{col_role}} {total_calls:>{col_calls}} {total_elapsed_sec:>{col_time}.1f} {wall_pct:>{col_pct}}"
        f" {total_in:>{col_in},} {total_out:>{col_out},} {total_tokens:>{col_total},}"
    )
    print(sep + "\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the AI full-stack pipeline and materialize output artifacts.")
    parser.add_argument("--user-input", default=None, help="直接传入需求字符串")
    parser.add_argument("--input-file", default=None, help="从 txt 文件读取需求（与 --user-input 二选一）")
    parser.add_argument("--output-root", default="output")
    return parser.parse_args()


def main() -> int:
    # Windows 终端统一用 UTF-8 输出，避免中文乱码
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()
    output_root = Path(args.output_root).resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    _log(f"[pipeline] output_root={output_root}")

    # 确定需求来源：txt 文件 > 命令行字符串 > 默认示例
    if args.input_file:
        input_path = Path(args.input_file)
        if not input_path.exists():
            _log(f"[pipeline] 错误：输入文件不存在 {input_path}")
            return 1
        user_requirement = input_path.read_text(encoding="utf-8").strip()
        _log(f"[pipeline] 从文件读取需求: {input_path}")
        scenarios = [user_requirement]
    elif args.user_input:
        scenarios = [args.user_input]
    else:
        scenarios = [
            "做一个简单的博客系统，支持注册登录和文章发布",
            "开发一个MP3播放软件，支持本地音乐导入、播放列表管理、播放控制与当前播放信息展示",
        ]
    exit_code = 0
    for scenario in scenarios:
        start_ts = time.perf_counter()
        _log(f"[pipeline] start user_input={scenario}")
        result_state = run_ai_pipeline(scenario)
        elapsed_sec = round(time.perf_counter() - start_ts, 2)
        _log(f"[pipeline] end user_input={scenario}")
        _log(f"[pipeline] total_elapsed_sec={elapsed_sec}")
        blueprint = result_state.get("blueprint") or {}
        tech_stack = blueprint.get("tech_stack") or {}
        effective_framework = (
            result_state.get("app_framework")
            or tech_stack.get("backend", "")
            or tech_stack.get("framework", "")
        )
        _log(f"[pipeline] branch app_type={result_state.get('app_type', '')} app_framework={effective_framework}")
        _log(f"[pipeline] errors={len(result_state['errors'])}")
        output_dir = write_variant_artifacts(result_state, output_root, "ai_fullstack")
        metrics_path = write_metrics_artifacts(output_dir)
        metrics_summary = _summarize_metrics()
        summary_path = output_dir / "run_summary.json"
        summary_path.write_text(
            json.dumps(
                {
                    "user_input": scenario,
                    "app_type": result_state.get("app_type", ""),
                    "app_framework": effective_framework,
                    "total_elapsed_sec": elapsed_sec,
                    "passed": (not result_state["errors"]) and (not result_state.get("build_issues")) and (not result_state.get("pending_issues")),
                    "metrics_by_role": metrics_summary["by_role"],
                    "placeholder_files": result_state["placeholder_files"],
                    "missing_files": result_state["missing_files"],
                    "build_issues_count": len(result_state.get("build_issues", [])),
                    "pending_issues_count": len(result_state.get("pending_issues", [])),
                    "errors": result_state["errors"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        _log(f"[pipeline] output_dir={output_dir}")
        _log(f"[pipeline] metrics={metrics_path}")
        _log(f"[pipeline] summary={summary_path}")
        _print_metrics_table(metrics_summary["by_role"], elapsed_sec)
        if result_state["errors"]:
            _log(f"[pipeline] error details={result_state['errors']}")
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
