"""单节点冒烟运行器 —— 合并自原根目录散装 test_ra/sa/uiux/backend/frontend/tech_lead.py。

用途：在不跑完整流水线（约 6 分钟）的前提下，单独调用某个节点调试。会调真实 API。
注意：这不是 CI 测试（那是 tests/ 下的确定性套件）。产物写到 logs/smoke/ 而非项目根目录。

用法：
    python scripts/smoke_node.py ra            # 只跑 requirements_analyst
    python scripts/smoke_node.py sa            # 只跑 system_architect
    python scripts/smoke_node.py uiux          # 需要 logs/system_architect/last_attempt.json
    python scripts/smoke_node.py backend
    python scripts/smoke_node.py frontend
    python scripts/smoke_node.py tech_lead
    python scripts/smoke_node.py all           # 依次跑全部（每步用上一步的 logs 产物）
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from state import create_initial_state
from utils.llm import get_metrics, reset_metrics

SAMPLE = "做一个简单的博客系统，支持注册登录和文章发布"
LOGS = ROOT / "logs"
SMOKE_OUT = LOGS / "smoke"

SA_BLUEPRINT = LOGS / "system_architect" / "last_attempt.json"
RA_SRS = LOGS / "requirements_analyst" / "last_attempt.md"
UI_SPEC = LOGS / "uiux_designer" / "last_attempt.md"


def _load_blueprint() -> dict:
    if not SA_BLUEPRINT.exists():
        raise SystemExit(f"缺少 {SA_BLUEPRINT}，请先运行：python scripts/smoke_node.py sa")
    return json.loads(SA_BLUEPRINT.read_text(encoding="utf-8"))


def run_ra(state: dict) -> dict:
    from nodes.requirements_analyst import requirements_analyst_node
    return requirements_analyst_node(state)


def run_sa(state: dict) -> dict:
    from nodes.system_architect import system_architect_node
    if not state.get("srs") and RA_SRS.exists():
        state["srs"] = RA_SRS.read_text(encoding="utf-8")
    return system_architect_node(state)


def run_uiux(state: dict) -> dict:
    from nodes.uiux_designer import uiux_designer_node
    state["blueprint"] = state.get("blueprint") or _load_blueprint()
    return uiux_designer_node(state)


def run_backend(state: dict) -> dict:
    from nodes.backend_developer import backend_developer_node
    state["blueprint"] = state.get("blueprint") or _load_blueprint()
    return backend_developer_node(state)


def run_frontend(state: dict) -> dict:
    from nodes.frontend_developer import frontend_developer_node
    state["blueprint"] = state.get("blueprint") or _load_blueprint()
    if not state.get("ui_spec") and UI_SPEC.exists():
        state["ui_spec"] = UI_SPEC.read_text(encoding="utf-8")
    return frontend_developer_node(state)


def run_tech_lead(state: dict) -> dict:
    from nodes.tech_lead import tech_lead_node
    state["blueprint"] = state.get("blueprint") or _load_blueprint()
    return tech_lead_node(state)


RUNNERS = {
    "ra": run_ra,
    "sa": run_sa,
    "uiux": run_uiux,
    "backend": run_backend,
    "frontend": run_frontend,
    "tech_lead": run_tech_lead,
}
SEQUENCE = ["ra", "sa", "uiux", "backend", "frontend", "tech_lead"]


def _dump(node: str, result: dict) -> None:
    SMOKE_OUT.mkdir(parents=True, exist_ok=True)
    out = SMOKE_OUT / f"{node}.json"
    serializable = {k: v for k, v in result.items() if k != "errors"}
    out.write_text(json.dumps(serializable, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[{node}] errors={len(result.get('errors', []))} -> {out}")


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else "all"
    nodes = SEQUENCE if target == "all" else [target]
    if any(n not in RUNNERS for n in nodes):
        raise SystemExit(f"未知节点 {target}，可选：{', '.join(RUNNERS)} 或 all")

    state = create_initial_state(SAMPLE)
    reset_metrics()
    exit_code = 0
    for node in nodes:
        print(f"\n=== 运行 {node} ===")
        result = RUNNERS[node](state)
        state.update(result)
        _dump(node, result)
        if result.get("errors"):
            exit_code = 1
    print("\nmetrics=", json.dumps(get_metrics(), ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
