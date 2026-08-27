"""Quality Reviewer：管道末尾的 LLM 质量评审角色（两条路线共用）。

设计原则：
- 读 blueprint + 全部代码 + tech_lead 确定性评审，给 0-100 综合评分 + 可执行 issues。
- score < target(90) 且 quality_iteration < max(3) 时，issues 写进 pending_issues 驱动返工。
- **终止性保命点（审计 HIGH）**：quality_iteration 在函数最顶部无条件 +1，
  所有 return 分支（成功/非法JSON/LLM异常/兜底）都带上它——任何一条早返回漏带都会退化成死循环。
- LLM 失败/解析失败时给确定性兜底分（按 build/review 通过状态），绝不挂起或死循环。
"""
import json
from pathlib import Path
from typing import Any

from config import AGENT_MODELS
from contract import blueprint_to_text
from state import PipelineState
from utils.llm import call_llm
from utils.parser import load_prompt_sections, parse_json_safe

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "quality_reviewer.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "quality_reviewer"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.json"


def _gather_code(state: PipelineState) -> str:
    """拼接待评审代码：web 用 backend+frontend，python 用 python_code。"""
    app_type = state.get("app_type", "")
    if app_type in ("python_gui", "python_cli"):
        return state.get("python_code", "") or "（无 Python 代码）"
    parts = []
    if state.get("backend_code"):
        parts.append("# ===== 后端代码 =====\n" + state["backend_code"])
    if state.get("frontend_code"):
        parts.append("# ===== 前端代码 =====\n" + state["frontend_code"])
    return "\n\n".join(parts) or "（无代码）"


def _fallback_score(state: PipelineState) -> int:
    """LLM 不可用时的确定性兜底分：按已有的确定性验证结论保守给分。
    通过确定性检查则给达标分（放行，避免无意义返工）；有构建/评审问题则压到不达标。"""
    target = state.get("quality_target_score", 90)
    has_errors = bool(state.get("errors"))
    has_build_issues = bool(state.get("build_issues"))
    try:
        review = json.loads(state.get("review_report", "") or "{}")
        review_passed = review.get("passed", True)
    except (json.JSONDecodeError, ValueError):
        review_passed = True
    if has_errors or has_build_issues or not review_passed:
        return 70  # 确定性层面已有问题 → 不放行，但也不触发无意义的高分返工
    return target  # 确定性检查都过 → 按达标处理，优雅放行


def _render_prev_issues(state: PipelineState) -> str:
    """把上一轮评审产出的 issues 渲染成编号清单，喂回 prompt 让评审逐条对账修没修。
    首轮（无记录）返回「无」。复用 [target/severity] description 风格。"""
    prev = state.get("last_quality_issues") or []
    if not prev:
        return "无"
    lines = []
    for idx, i in enumerate(prev[:20], 1):
        if not isinstance(i, dict):
            continue
        tag = f"[{i.get('target','')}/{i.get('severity','')}] "
        desc = (i.get("description") or "").strip()
        lines.append(f"{idx}. {tag}{desc}".rstrip())
    return "\n".join(lines) or "无"


def _summarize_tech_lead(state: PipelineState) -> str:
    """把 tech_lead 的 review_report 压缩成 issues 列表文本，避免评审重复挑同样的问题。"""
    try:
        review = json.loads(state.get("review_report", "") or "{}")
    except (json.JSONDecodeError, ValueError):
        return "（无确定性评审报告）"
    issues = review.get("issues", [])
    if not issues:
        return "（确定性评审未发现问题）"
    lines = [f"- [{i.get('target','')}/{i.get('severity','')}] {i.get('description','')}" for i in issues[:20]]
    return "\n".join(lines)


def _try_review(model: str, system_prompt: str, user_prompt: str, node_name: str, target: int = 90) -> "dict | None":
    """用指定模型尝试评审，返回解析后的评审 dict 或 None（失败/截断）。

    截断检测（关键）：xplus 等 SSE 代理偶发流中断，末尾 chunk 丢失时 finish_reason 默认 'stop'，
    call_llm 会把半截内容当完整返回，parse_json_safe 再把截断 JSON 修复成「有 score、无 issues」的 dict。
    而 prompt 明确要求 score<90 必须列 issues——所以「score<target 却没有 issues」几乎必然是截断，
    这里当作失败返回 None，让上层切 fallback 模型重评，绝不拿半截评审去盲目返工（会漏掉后端/真问题）。
    """
    try:
        raw = call_llm(
            model, system_prompt, user_prompt,
            role=node_name, max_retries=2, temperature=0.2,
            max_tokens=16000, timeout=300,
        )
    except Exception:  # noqa: BLE001
        return None
    safe_model = model.replace("/", "_").replace("-", "_").replace(".", "_")
    (ATTEMPT_DIR / f"qr_{safe_model}.json").write_text(raw, encoding="utf-8")
    try:
        review = parse_json_safe(raw)
    except ValueError:
        return None
    if not isinstance(review, dict) or "score" not in review:
        return None
    try:
        sc = int(review.get("score"))
    except (TypeError, ValueError):
        sc = None
    if sc is not None and sc < target and not review.get("issues"):
        print(f"[{node_name}] 评审疑似截断（score={sc}<{target} 却无 issues），判为失败以触发重评/兜底")
        return None
    return review


def _coerce_score(review: dict, state: PipelineState) -> int:
    try:
        return max(0, min(100, int(review.get("score", _fallback_score(state)))))
    except (TypeError, ValueError):
        return _fallback_score(state)


def quality_reviewer_node(state: PipelineState) -> dict:
    node_name = "quality_reviewer"
    # ── 终止性保命点（审计 HIGH #1）：无条件自增，置于任何 LLM 调用之前。
    #    下面每一个 return 都必须带上 new_iter，漏一个就会退化成死循环。
    new_iter = state.get("quality_iteration", 0) + 1
    print(f"[{node_name}] 开始... (第 {new_iter} 轮)")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    target = state.get("quality_target_score", 90)
    app_type = state.get("app_type", "") or "web"

    try:
        system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    except Exception:  # noqa: BLE001  prompt 模板缺失/损坏 → 确定性兜底分，不崩溃、照常自增计数器
        score = _fallback_score(state)
        report = json.dumps(
            {"score": score, "dimensions": {}, "issues": [],
             "summary": f"评审 prompt 模板不可用，按确定性检查兜底给分 {score}。"},
            ensure_ascii=False, indent=2,
        )
        print(f"[{node_name}] 完成（prompt 模板异常，兜底分 {score}）")
        return {"quality_report": report, "quality_score": score,
                "quality_iteration": new_iter, "pending_issues": []}
    prev = state.get("quality_score", 0)
    user_prompt = (
        user_template
        .replace("{app_type}", app_type)
        .replace("{prev_score}", str(prev) if state.get("quality_iteration", 0) > 0 else "无")
        .replace("{prev_issues}", _render_prev_issues(state) if state.get("quality_iteration", 0) > 0 else "无")
        .replace("{user_input}", state.get("user_input", ""))
        .replace("{srs}", (state.get("srs", "") or "")[:2500])
        .replace("{blueprint_json}", blueprint_to_text(state.get("blueprint") or {}))
        .replace("{code}", _gather_code(state))
        .replace("{tech_lead_report}", _summarize_tech_lead(state))
    )

    primary = AGENT_MODELS["quality_reviewer"]
    fallback = AGENT_MODELS.get("quality_reviewer_fallback")
    review = _try_review(primary, system_prompt, user_prompt, node_name, target)
    if review is None and fallback and fallback != primary:
        print(f"[{node_name}] 主模型失败，切换 fallback: {fallback}")
        review = _try_review(fallback, system_prompt, user_prompt, node_name, target)

    if review is None:
        # 两个模型都失败：确定性兜底分，照常自增计数器、不挂起管道。
        score = _fallback_score(state)
        report = json.dumps(
            {"score": score, "dimensions": {}, "issues": [],
             "summary": f"评审模型不可用，按确定性检查兜底给分 {score}。"},
            ensure_ascii=False, indent=2,
        )
        LAST_ATTEMPT_PATH.write_text(report, encoding="utf-8")
        print(f"[{node_name}] 完成（LLM 失败，兜底分 {score}）")
        return {"quality_report": report, "quality_score": score,
                "quality_iteration": new_iter, "pending_issues": []}

    score = _coerce_score(review, state)
    review["score"] = score
    report = json.dumps(review, ensure_ascii=False, indent=2)
    LAST_ATTEMPT_PATH.write_text(report, encoding="utf-8")
    (ATTEMPT_DIR / f"qr_iter{new_iter}.json").write_text(report, encoding="utf-8")

    # 达标 / 到上限 / 无改进即止 → 不再返工，pending_issues 清空（避免把评审 issues 误带进文档/产物元数据）。
    reached = score >= target
    hit_limit = new_iter >= state.get("max_quality_iterations", 3)
    # 无改进早停：仅在「已逼近达标线」时才用——高位震荡(如 84→72)再返工是边际递减，提前收尾省一轮，
    # keep-best 保证交付历史最高分那版。但低分卡住(如 50→50)绝不能早停：那不是收敛，是真没修好，
    # 必须继续返工冲分。阈值 target-10：离达标 10 分内才允许无改进早停。
    near_target = prev >= (target - 10)
    no_improve = new_iter >= 2 and score <= prev and near_target
    will_stop = reached or hit_limit or no_improve
    all_issues = [dict(i) for i in review.get("issues", []) if isinstance(i, dict)]
    issues = [] if will_stop else all_issues
    stop_reason = "达标" if reached else ("到上限" if hit_limit else ("无改进早停" if no_improve else ""))
    print(f"[{node_name}] 完成 score={score} target={target} iter={new_iter} "
          f"{(stop_reason + '→放行') if will_stop else '→返工'}")

    # last_quality_issues 记录本轮全量 issues（不随 will_stop 清空），供下一轮评审逐条复审。
    out = {"quality_report": report, "quality_score": score,
           "quality_iteration": new_iter, "pending_issues": issues,
           "last_quality_issues": all_issues}

    # ── keep-best：返工分数会震荡（实测 71→84→72），避免交付比中间轮更差的产物。
    #    当前这版代码已过构建验证；若刷新历史最高分，整组快照（代码+评审+构建报告，防文档与代码错配）。
    best_score = state.get("best_quality_score", -1)
    if score > best_score:
        out.update({
            "best_quality_score": score,
            "best_frontend_code": state.get("frontend_code", ""),
            "best_backend_code": state.get("backend_code", ""),
            "best_python_code": state.get("python_code", ""),
            "best_quality_report": report,
            "best_review_report": state.get("review_report", ""),
            "best_build_report": state.get("build_report", ""),
        })
        best_score = score
    # 收尾时若历史最优严格优于本轮，回灌最优版本作为最终交付产物。
    elif will_stop and best_score > score:
        out.update({
            "quality_score": best_score,
            "quality_report": state.get("best_quality_report", report),
            "frontend_code": state.get("best_frontend_code", ""),
            "backend_code": state.get("best_backend_code", ""),
            "python_code": state.get("best_python_code", ""),
            "review_report": state.get("best_review_report", ""),
            "build_report": state.get("best_build_report", ""),
        })
        print(f"[{node_name}] keep-best 回灌：交付历史最优 {best_score} 分（本轮仅 {score}）")

    return out
