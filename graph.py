"""Pipeline graph：把多 AI 角色组装成 LangGraph 工作流。

设计原则：
- requirements_analyst 输出 architecture_brief，其中包含应用类型，直接路由
- web 路线：SA(blueprint) → UIUX 与 backend 并行 → frontend → build_verify → tech_lead
- 返工：只重跑出问题的层（backend 错只重跑 backend；前端错只重跑 frontend）
"""
import json
import re

from langgraph.graph import END, StateGraph

from config import ENABLE_DESIGN_ENHANCE
from nodes import (
    backend_developer_node,
    build_verification_node,
    design_enhance_node,
    doc_writer_node,
    frontend_developer_node,
    python_build_verification_node,
    python_developer_node,
    python_ui_designer_node,
    quality_reviewer_node,
    requirements_analyst_node,
    system_architect_node,
    tech_lead_node,
    uiux_designer_node,
)
from state import PipelineState


# ───────────────────────── 路由函数 ─────────────────────────

def route_after_ra(state: PipelineState) -> str:
    """所有路线统一先经过 SA 做架构设计。

    SA 根据 RA 的 architecture_brief 输出 Blueprint（含 tech_stack.app_type），
    下游再按 app_type 决定走 Web 还是 Python 开发路线。
    """
    return "system_architect"


def route_after_sa(state: PipelineState) -> str:
    """SA 完成 Blueprint 后，按 forced_app_type > SA 判断 > 默认 web 决定路线。

    Web：fan-out 到 UIUX + Backend 并行
    Python：进 Python UI 设计师
    """
    # 用户在官网显式选择的路线优先
    forced = (state.get("forced_app_type") or "").strip()
    if forced in ("web", "python_gui", "python_cli"):
        state["app_type"] = forced
        return "python_ui_designer" if forced in ("python_gui", "python_cli") else "web_fanout"
    # 否则按 SA Blueprint 判断
    blueprint = state.get("blueprint") or {}
    tech_stack = blueprint.get("tech_stack") or {}
    app_type = tech_stack.get("app_type", state.get("app_type", "web"))
    state["app_type"] = app_type
    return "python_ui_designer" if app_type in ("python_gui", "python_cli") else "web_fanout"


def route_after_review(state: PipelineState) -> str:
    """根据评审报告决定确定性返工范围，或进入质量评审。

    注意（审计 HIGH #3）：原来这里所有终止分支返回 'END'，现在统一改成 'quality_reviewer'——
    tech_lead 与 rework_tech_lead 共用本函数，两处条件边都必须把 'quality_reviewer' 映射进去，
    否则"tech_lead passed=True"这类正常完成路径会直奔真 END、跳过质量评审与文档。
    """
    try:
        review = json.loads(state["review_report"])
    except (json.JSONDecodeError, KeyError):
        return "quality_reviewer"

    passed = review.get("passed", False)
    iteration = state["iteration"]
    print(f"[route_after_review] iteration={iteration} passed={passed} issues={len(review.get('issues', []))}")

    if passed:
        return "quality_reviewer"
    if iteration >= state["max_iterations"]:
        return "quality_reviewer"

    issues = review.get("issues", [])
    has_backend = any(i.get("target") == "backend" for i in issues)
    has_frontend = any(i.get("target") == "frontend" for i in issues)

    if has_backend:
        return "backend_rework"
    if has_frontend:
        return "frontend_rework"
    return "quality_reviewer"


def route_after_backend_rework(state: PipelineState) -> str:
    """后端返工后：只有当评审同时报了前端问题时才重跑前端，否则直接进构建验证，
    避免「后端单点问题却连带把整个前端重生成（2 次 LLM 调用）」的浪费。"""
    issues = state.get("pending_issues", [])
    has_frontend = any(i.get("target") == "frontend" for i in issues)
    return "frontend_rework" if has_frontend else "rework_build_verify"


def route_after_python_build(state: PipelineState) -> str:
    """Python 路线构建验证后：有未通过的问题且没到返工上限就回 python_developer 重做，
    否则进入质量评审（审计 HIGH #3：原 'END' 全部改成 'quality_reviewer'）。"""
    try:
        report = json.loads(state.get("build_report", "") or "{}")
    except json.JSONDecodeError:
        return "quality_reviewer"

    if report.get("passed", False):
        return "quality_reviewer"
    if state.get("iteration", 0) >= state.get("max_iterations", 0):
        return "quality_reviewer"
    if not state.get("build_issues"):
        return "quality_reviewer"
    return "python_rework"


def route_after_build_verification(state: PipelineState) -> str:
    """首次构建通过后，决定是否进行设计增强。

    - 开关关闭时直接进 tech_lead，跳过 design_enhance 与多余的二次构建验证；
    - 开关开启时走 design_enhance → build_verification_2 → tech_lead。
    design_enhance_node 内部仍有 iteration/app_type 守卫作为兜底。
    """
    return "design_enhance" if ENABLE_DESIGN_ENHANCE else "tech_lead"


def route_after_quality(state: PipelineState) -> str:
    """质量评审后：达标(score>=target)或到轮次上限 → doc_writer 出文档收尾；
    否则按 app_type + issue.target 分派返工。

    终止性（审计 HIGH #1）：quality_reviewer 节点已无条件自增 quality_iteration，
    本函数只读不写计数器。所有返工分支最终都会回到 quality_reviewer（再 +1），故强有界。
    防御（审计 MEDIUM #5/#6）：score 读不到时默认按达标处理（让坏 reviewer 优雅收尾，
    不硬烧返工轮次）；app_type/target 无法识别时兜底直接 doc_writer（终止优先）。
    """
    score = state.get("quality_score", state.get("quality_target_score", 90))
    target = state.get("quality_target_score", 90)
    quality_iter = state.get("quality_iteration", 0)
    max_iter = state.get("max_quality_iterations", 3)

    if score >= target or quality_iter >= max_iter:
        return "doc_writer"

    issues = state.get("pending_issues", []) or []
    app_type = state.get("app_type", "") or "web"

    # 防御（截断/坏 reviewer）：score 未达标但没有任何可执行 issues 时，无法指导返工——
    # 盲目重跑 developer（空反馈）只会浪费一轮且可能让已通过的部分恶化。终止优先，直接出文档。
    # 注：真正的截断已在 quality_reviewer._try_review 处判失败并切 fallback，这里是最后一道兜底。
    if not issues:
        print("[route_after_quality] score<target 但无可执行 issues（疑似截断/坏评审）→ 终止出文档")
        return "doc_writer"

    if app_type in ("python_gui", "python_cli"):
        return "q_python_rework"
    if app_type == "web":
        has_backend = any(i.get("target") == "backend" for i in issues)
        has_frontend = any(i.get("target") == "frontend" for i in issues)
        if has_backend:
            return "q_backend_rework"
        if has_frontend:
            return "q_frontend_rework"
        # 有返工需求但 target 不明（reviewer 没标清）：默认重跑前端（质量问题多在前端）
        return "q_frontend_rework"
    # app_type 无法识别：终止优先，直接出文档
    return "doc_writer"


def route_after_q_backend_rework(state: PipelineState) -> str:
    """质量返工的后端返工后：镜像 route_after_backend_rework——只有评审也报了前端问题时
    才连带重跑前端，否则直接进质量构建验证，省一次前端 LLM 调用。"""
    issues = state.get("pending_issues", []) or []
    has_frontend = any(i.get("target") == "frontend" for i in issues)
    return "q_frontend_rework" if has_frontend else "q_build_verify"


# ───────────────────────── 图构建 ─────────────────────────

def build_pipeline():
    workflow = StateGraph(PipelineState)

    workflow.add_node("requirements_analyst", requirements_analyst_node)

    # Web 路线
    workflow.add_node("system_architect", system_architect_node)
    workflow.add_node("uiux_designer", uiux_designer_node)
    workflow.add_node("backend_developer", backend_developer_node)
    workflow.add_node("frontend_developer", frontend_developer_node)
    workflow.add_node("build_verification", build_verification_node)
    workflow.add_node("design_enhance", design_enhance_node)
    workflow.add_node("build_verification_2", build_verification_node)
    workflow.add_node("tech_lead", tech_lead_node)
    workflow.add_node("backend_rework", backend_developer_node)
    workflow.add_node("frontend_rework", frontend_developer_node)
    workflow.add_node("rework_build_verify", build_verification_node)
    workflow.add_node("rework_tech_lead", tech_lead_node)

    # Python 路线
    workflow.add_node("python_ui_designer", python_ui_designer_node)
    workflow.add_node("python_developer", python_developer_node)
    workflow.add_node("python_build_verification", python_build_verification_node)
    workflow.add_node("python_rework", python_developer_node)
    workflow.add_node("python_rework_verify", python_build_verification_node)

    # 质量评审回路（两条路线共用末尾）：评审打分 → 不达标则按 target 返工 → 达标/到上限出文档。
    # 返工节点复用现有 developer/verify 函数，但作为独立图节点，避免与 tech_lead 的 iteration 纠缠。
    workflow.add_node("quality_reviewer", quality_reviewer_node)
    workflow.add_node("q_backend_rework", backend_developer_node)
    workflow.add_node("q_frontend_rework", frontend_developer_node)
    workflow.add_node("q_build_verify", build_verification_node)
    workflow.add_node("q_python_rework", python_developer_node)
    # 注：q_python_verify 复用 python_build_verification_node（会 iteration+=1，对质量环终止无害——
    # 终止只看 quality_iteration）；其唯一出边是 quality_reviewer，切勿误接回 route_after_python_build。
    workflow.add_node("q_python_verify", python_build_verification_node)
    workflow.add_node("doc_writer", doc_writer_node)

    # 入口：RA 完成后统一进 SA
    workflow.set_entry_point("requirements_analyst")
    workflow.add_edge("requirements_analyst", "system_architect")

    # SA 完成后：web → web_fanout（并行到 UIUX + backend），python → python_ui_designer
    workflow.add_node("web_fanout", lambda s: {})  # 纯路由节点，不做任何事
    workflow.add_edge("web_fanout", "uiux_designer")
    workflow.add_edge("web_fanout", "backend_developer")
    workflow.add_conditional_edges(
        "system_architect",
        route_after_sa,
        {
            "python_ui_designer": "python_ui_designer",
            "web_fanout": "web_fanout",
        },
    )

    # Python 路线
    workflow.add_edge("python_ui_designer", "python_developer")
    workflow.add_edge("python_developer", "python_build_verification")
    workflow.add_conditional_edges(
        "python_build_verification",
        route_after_python_build,
        {"python_rework": "python_rework", "quality_reviewer": "quality_reviewer"},
    )
    workflow.add_edge("python_rework", "python_rework_verify")
    # 原来 python_rework_verify → END；现改为先进质量评审（保持单次确定性返工的原拓扑，不新增循环）。
    workflow.add_edge("python_rework_verify", "quality_reviewer")

    # Web 路线（SA 之后经 web_fanout 并行到 uiux/backend）
    workflow.add_edge(["uiux_designer", "backend_developer"], "frontend_developer")
    workflow.add_edge("frontend_developer", "build_verification")
    workflow.add_conditional_edges(
        "build_verification",
        route_after_build_verification,
        {"design_enhance": "design_enhance", "tech_lead": "tech_lead"},
    )
    workflow.add_edge("design_enhance", "build_verification_2")
    workflow.add_edge("build_verification_2", "tech_lead")
    workflow.add_conditional_edges(
        "tech_lead",
        route_after_review,
        {
            "backend_rework": "backend_rework",
            "frontend_rework": "frontend_rework",
            "quality_reviewer": "quality_reviewer",
        },
    )

    # 返工链：后端返工后按需决定是否连带重跑前端（只有前端也有问题才跑）
    workflow.add_conditional_edges(
        "backend_rework",
        route_after_backend_rework,
        {"frontend_rework": "frontend_rework", "rework_build_verify": "rework_build_verify"},
    )
    workflow.add_edge("frontend_rework", "rework_build_verify")
    workflow.add_edge("rework_build_verify", "rework_tech_lead")
    workflow.add_conditional_edges(
        "rework_tech_lead",
        route_after_review,
        {
            "backend_rework": "backend_rework",
            "frontend_rework": "frontend_rework",
            "quality_reviewer": "quality_reviewer",
        },
    )

    # ───────── 质量评审回路（两条路线汇入；唯一连 END 的是 doc_writer）─────────
    workflow.add_conditional_edges(
        "quality_reviewer",
        route_after_quality,
        {
            "q_backend_rework": "q_backend_rework",
            "q_frontend_rework": "q_frontend_rework",
            "q_python_rework": "q_python_rework",
            "doc_writer": "doc_writer",
        },
    )
    # web 质量返工链（严格串行，绝不并行化——并行写 pending_issues 会 InvalidUpdateError）
    workflow.add_conditional_edges(
        "q_backend_rework",
        route_after_q_backend_rework,
        {"q_frontend_rework": "q_frontend_rework", "q_build_verify": "q_build_verify"},
    )
    workflow.add_edge("q_frontend_rework", "q_build_verify")
    workflow.add_edge("q_build_verify", "quality_reviewer")
    # python 质量返工链
    workflow.add_edge("q_python_rework", "q_python_verify")
    workflow.add_edge("q_python_verify", "quality_reviewer")
    # 全图唯一的终点
    workflow.add_edge("doc_writer", END)

    return workflow.compile()
