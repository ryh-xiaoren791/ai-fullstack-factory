import re
from typing import Any, List, TypedDict

from config import (
    MAX_PIPELINE_REVIEW_CYCLES,
    MAX_QUALITY_ITERATIONS,
    QUALITY_TARGET_SCORE,
)


class PipelineState(TypedDict):
    # === 用户输入 ===
    user_input: str

    # === 应用类型检测 ===
    app_type: str       # "web" | "python_gui" | "python_cli"
    app_framework: str  # "fastapi+sqlite" | "tkinter" | "pygame" | "plain"
    # 用户在官网显式选择的路线（web / python_gui）。非空时跳过 RA 的分类猜测，
    # 直接据此路由；为空则沿用 RA 从 architecture_brief 推断的 app_type（CLI 等仍走 RA）。
    forced_app_type: str

    # === 各阶段产出（web 路线） ===
    srs: str
    architecture_brief: str  # RA 提炼的架构摘要，SA 专用输入
    blueprint: dict[str, Any]   # ProjectBlueprint JSON：所有角色之间的唯一通信介质
    ui_spec: str
    frontend_code: str
    backend_code: str
    test_code: str
    review_report: str
    build_report: str

    # === 质量评审回路（管道末尾，迭代到 90 分）===
    quality_report: str          # quality_reviewer 输出的完整评审 JSON
    quality_score: int           # 最近一次综合评分 0-100
    quality_iteration: int       # 质量评审已进行的轮数（独立于 tech_lead 的 iteration）
    max_quality_iterations: int  # 质量返工硬上限（默认 3，防死循环）
    quality_target_score: int    # 达标分数线（默认 90）
    # 上一轮评审产出的 issues 全量记录，喂回评审 prompt 做「逐条复审上轮问题修没修」。
    # 独立于 pending_issues（后者会被返工/构建节点 merge 污染、will_stop 时清空），纯作跨轮记忆。
    last_quality_issues: List[dict[str, Any]]

    # === keep-best：返工分数会震荡（实测 71→84→72），保留历史最高分那版，收尾时回灌，
    #     避免交付比中间轮更差的产物。整组快照(代码+评审报告+构建报告)以免文档与代码错配。===
    best_quality_score: int
    best_frontend_code: str
    best_backend_code: str
    best_python_code: str
    best_quality_report: str
    best_review_report: str
    best_build_report: str

    # === 软件工程文档 ===
    project_docs: dict[str, str]  # 文件名(docs/xxx.md) → markdown 内容

    # === 各阶段产出（Python 路线） ===
    python_code: str

    # === 迭代控制 ===
    iteration: int
    max_iterations: int

    # === 审查回路用的修改指令 ===
    pending_issues: List[dict[str, Any]]
    build_issues: List[dict[str, Any]]
    placeholder_files: List[str]
    missing_files: List[str]

    # === 元数据 ===
    project_name: str
    errors: List[str]


def _derive_project_name(user_input: str) -> str:
    normalized = re.sub(r"\s+", "_", user_input.strip().lower())
    normalized = re.sub(r"[^a-z0-9_一-鿿]+", "", normalized)
    normalized = normalized.strip("_")
    return normalized[:32] or "generated_project"


def create_initial_state(
    user_input: str,
    max_iterations: int = MAX_PIPELINE_REVIEW_CYCLES,
    forced_app_type: str = "",
) -> PipelineState:
    return PipelineState(
        user_input=user_input,
        app_type="",
        app_framework="",
        forced_app_type=forced_app_type,
        srs="",
        architecture_brief="",
        blueprint={},
        ui_spec="",
        frontend_code="",
        backend_code="",
        test_code="",
        review_report="",
        build_report="",
        quality_report="",
        quality_score=0,
        quality_iteration=0,
        max_quality_iterations=MAX_QUALITY_ITERATIONS,
        quality_target_score=QUALITY_TARGET_SCORE,
        last_quality_issues=[],
        best_quality_score=-1,
        best_frontend_code="",
        best_backend_code="",
        best_python_code="",
        best_quality_report="",
        best_review_report="",
        best_build_report="",
        project_docs={},
        python_code="",
        iteration=0,
        max_iterations=max_iterations,
        pending_issues=[],
        build_issues=[],
        placeholder_files=[],
        missing_files=[],
        project_name=_derive_project_name(user_input),
        errors=[],
    )
