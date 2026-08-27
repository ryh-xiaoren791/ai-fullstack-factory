"""FastAPI 服务：把全自动代码生成流水线包装成 HTTP + SSE 接口，供官网调用。

端点：
- POST /generate              提交需求，返回 {job_id}
- GET  /generate/{id}/stream  SSE 流式推送每个节点的完成事件 + 最终结果
- GET  /download/{id}         下载该 job 产物的 zip

设计：
- 流水线本身阻塞且重，全局 metrics 共享，因此用锁串行化，单并发执行。
- 后台线程跑 graph.stream(stream_mode=['updates','debug'])：debug 的 task 事件在节点**开始**时
  到达 → 推「运行中」；updates 在节点**完成**时到达 → 推「已完成」（带耗时/token）。
- 事件不进一次性队列，而是 append 到 job.events_log（只增）。SSE 端点用游标读取 log：
  先回放游标之前的历史、再阻塞等待新事件。这样刷新/断线重连时能把已发生的进度完整补回，
  且不会像「队列+日志」双写那样在重连时把同一事件重复下发。
"""
import io
import json
import logging
import os
import secrets
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from graph import build_pipeline
from state import create_initial_state
from utils.file_writer import write_pipeline_output, write_python_output
from utils.llm import clear_run_metrics, get_metrics, reset_metrics, set_run_id

ROOT = Path(__file__).resolve().parent
OUTPUT_ROOT = ROOT / "output_server"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("app_server")

# ── 鉴权开关（默认关，适配局域网/本机演示；公网上线时设 API_AUTH_KEY 即开启）──
# 设了 API_AUTH_KEY → POST /generate 必须带 X-API-Key 头；
# 每个 job 另发一个一次性 job_token，stream/download 必须带它，防止他人靠枚举 job_id 偷看/下载。
API_AUTH_KEY = os.getenv("API_AUTH_KEY", "").strip()
MAX_INPUT_CHARS = int(os.getenv("MAX_INPUT_CHARS", "4000"))
MAX_BODY_BYTES = int(os.getenv("MAX_BODY_BYTES", str(64 * 1024)))  # 64KB，user_input 远用不到

# 图节点名 → 官网展示用角色名（rework 节点归并到主角色，验证节点不单独展示）
NODE_TO_ROLE = {
    "requirements_analyst": "requirements_analyst",
    "system_architect": "system_architect",
    "uiux_designer": "uiux_designer",
    "backend_developer": "backend_developer",
    "backend_rework": "backend_developer",
    "frontend_developer": "frontend_developer",
    "frontend_rework": "frontend_developer",
    "design_enhance": "design_enhance",
    "tech_lead": "tech_lead",
    "rework_tech_lead": "tech_lead",
    "python_ui_designer": "python_ui_designer",
    "python_developer": "python_developer",
    # 质量评审回路：评审与文档各自独立展示；质量返工节点归并到对应开发角色
    "quality_reviewer": "quality_reviewer",
    "doc_writer": "doc_writer",
    "q_backend_rework": "backend_developer",
    "q_frontend_rework": "frontend_developer",
    "q_python_rework": "python_developer",
}

ROLE_LABELS = {
    "requirements_analyst": "需求分析",
    "system_architect": "系统架构",
    "uiux_designer": "UI 设计",
    "backend_developer": "后端开发",
    "frontend_developer": "前端开发",
    "design_enhance": "设计增强",
    "tech_lead": "质量审查",
    "python_ui_designer": "Python UI 设计",
    "python_developer": "Python 开发",
    "quality_reviewer": "质量评审",
    "doc_writer": "文档生成",
}

# 一个 role 可能对应多条 metric（如 frontend 的 scaffold + pages）
ROLE_METRIC_PREFIXES = {
    "frontend_developer": ("frontend_developer",),
}

# 质量返工节点 → 它实际重跑的开发角色。这些节点在 NODE_TO_ROLE 里被归并回原开发角色，
# 第一次之后会被 running_roles/done_roles 去重静默丢弃。为了让用户在官网看到「返工」发生，
# 这里单独识别它们，在节点开始时发一条不去重的 rework 事件。
Q_REWORK_NODES = {
    "q_backend_rework": "backend_developer",
    "q_frontend_rework": "frontend_developer",
    "q_python_rework": "python_developer",
}

# 确定性构建返工节点（发生在质量评审之前）：构建验证发现问题 → 回开发角色重做一次。
# 这些节点在 NODE_TO_ROLE 里要么缺失（python_rework）、要么归并回主角色（backend/frontend_rework），
# 第一次之后都会被 running_roles/done_roles 去重静默吞掉，导致前端在「开发已完成」处冻结几十秒
# （重新生成可达 80s+），用户误以为卡死。这里单独识别，节点开始时发一条不去重的 rework 事件，
# round=0 表示「评审前的构建返工」（前端据此渲染为「构建返工」而非「返工 0」）。
DET_REWORK_NODES = {
    "backend_rework": "backend_developer",
    "frontend_rework": "frontend_developer",
    "python_rework": "python_developer",
}


def _rework_role_for(state: dict, issues: list[dict[str, Any]]) -> str:
    """按 app_type + issue.target 推断本轮将返工的开发角色（镜像 graph.route_after_quality）。"""
    app_type = state.get("app_type") or "web"
    if app_type in ("python_gui", "python_cli"):
        return "python_developer"
    if any(i.get("target") == "backend" for i in issues):
        return "backend_developer"
    return "frontend_developer"


@dataclass
class Job:
    id: str
    user_input: str
    app_type: str = ""  # 用户在官网选定的路线（web / python_gui），空则由 RA 推断
    token: str = ""  # 一次性访问令牌：创建时返回给提交者，stream/download 凭它访问
    # 只增的事件日志：每条进度/结果事件都 append 在此。SSE 端点用游标读取，
    # 因此刷新/断线重连时能从头回放、补回已发生的进度（问题3：刷新丢失进度）。
    events_log: list[dict[str, Any]] = field(default_factory=list)
    # 有新事件 append 时 notify_all，唤醒正在等待的 SSE 端点。
    cond: threading.Condition = field(default_factory=threading.Condition)
    # 取消标志：提交新任务时把旧的在跑任务标记取消，旧任务在下个节点边界优雅退出、
    # 释放 _PIPELINE_LOCK，新任务随即开始（避免「旧任务跑完前新任务第一步都不开始」）。
    cancelled: threading.Event = field(default_factory=threading.Event)
    status: str = "pending"  # pending | running | done | error | cancelled
    variant_dir: Path | None = None
    error: str = ""

    def emit(self, event: dict[str, Any]) -> None:
        """追加一条事件并唤醒所有等待者（线程安全）。"""
        with self.cond:
            self.events_log.append(event)
            self.cond.notify_all()

    def mark_terminal(self, status: str) -> None:
        """把 job 置为终态并唤醒所有等待的 SSE 端点（让它们结束流）。"""
        with self.cond:
            self.status = status
            self.cond.notify_all()


JOBS: dict[str, Job] = {}


def _cancel_active_jobs(except_id: str | None = None) -> None:
    """把所有未结束的 job 标记取消（提交新任务前调用）。

    现在新任务不再被旧任务阻塞（无全局锁），取消旧任务只是为了省下没人看的 LLM 调用开销，
    并让其 SSE 端点收到 cancelled 事件后尽快结束。被取消的 job 在下个节点边界优雅退出。
    """
    for jid, job in list(JOBS.items()):
        if jid == except_id:
            continue
        if job.status in ("pending", "running"):
            job.cancelled.set()
            # 主动唤醒可能在 cond.wait 上挂着的 SSE 端点，让它们尽快感知
            with job.cond:
                job.cond.notify_all()


def _require_api_key(x_api_key: str | None) -> None:
    """开启鉴权（设了 API_AUTH_KEY）时校验 X-API-Key 头；未开启则放行（局域网/本机演示）。"""
    if not API_AUTH_KEY:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, API_AUTH_KEY):
        raise HTTPException(status_code=401, detail="无效的 API Key")


def _authorize_job(job_id: str, token: str | None) -> Job:
    """取 job 并校验访问令牌。无论 job 不存在还是令牌不匹配都返回统一的 404，
    避免攻击者靠 404/403 差异枚举出有效 job_id（A1：防 job 枚举）。"""
    job = JOBS.get(job_id)
    unauthorized = job is None or (API_AUTH_KEY and not (
        token and secrets.compare_digest(token, job.token)
    ))
    if unauthorized:
        raise HTTPException(status_code=404, detail="job 不存在")
    return job


def _aggregate_role_metrics(metrics: list[dict[str, Any]], role: str) -> dict[str, Any]:
    """从 metrics 列表里汇总归属于该 role 的耗时与 token。"""
    prefixes = ROLE_METRIC_PREFIXES.get(role, (role,))
    elapsed = 0.0
    total_tokens = 0
    calls = 0
    for m in metrics:
        m_role = str(m.get("role") or "")
        if any(m_role == p or m_role.startswith(p + "_") for p in prefixes):
            elapsed += float(m.get("elapsed_sec") or 0)
            total_tokens += int(m.get("total_tokens") or 0)
            calls += 1
    return {"elapsed_sec": round(elapsed, 1), "total_tokens": total_tokens, "calls": calls}


def _write_artifacts(state: dict, job: Job) -> Path:
    project_root = OUTPUT_ROOT / job.id
    project_root.mkdir(parents=True, exist_ok=True)
    app_type = state.get("app_type") or "web"
    if app_type == "web":
        write_pipeline_output(state, project_root, "ai_fullstack")
        variant_dir = project_root / "ai_fullstack"
        (variant_dir / "review_report.json").write_text(state.get("review_report", ""), encoding="utf-8")
        (variant_dir / "test_code.md").write_text(state.get("test_code", ""), encoding="utf-8")
    else:
        write_python_output(state, project_root, "ai_fullstack")
        variant_dir = project_root / "ai_fullstack"
    return variant_dir


def _run_pipeline(job: Job) -> None:
    """后台线程：跑 graph.stream，逐节点把事件 append 进 job.events_log。

    用 stream_mode=['updates','debug'] 同时拿到两类事件：
    - debug 的 `task`：节点**开始**执行时到达 → 推「运行中」（让用户看到实时进度）；
    - `updates`：节点**完成**时到达（含 state_delta）→ 推「已完成」，带该角色耗时/token。

    并发模型：**不再用全局锁串行化**。每个 job 用自己的 run_id 隔离 metrics
    （set_run_id + get_metrics(job.id)），多个 job 可真正并行。这样用户在最后一个长节点
    （python_developer 单次调用可达数分钟）运行时刷新+重新提交，新 job 立即开始、不被旧 job 阻塞。
    取消：每次拿到事件时检查 job.cancelled，被取代则在节点边界优雅退出（Python 无法安全强杀线程）。
    """
    if job.cancelled.is_set():
        job.mark_terminal("cancelled")
        return
    set_run_id(job.id)  # 绑定本线程（含 LangGraph 子线程，ContextVar 会传播）到该 job 的 metrics 桶
    job.status = "running"
    try:
        pipeline = build_pipeline()
        reset_metrics(job.id)
        state = create_initial_state(job.user_input, forced_app_type=job.app_type)
        final_state: dict = dict(state)
        running_roles: set[str] = set()  # 已推过「运行中」的角色
        done_roles: set[str] = set()      # 已推过「已完成」的角色
        # 已完成的质量评审轮数（quality_reviewer 每完成一轮 +1）。在 debug 分支发「返工」
        # 事件时用它标注「第几轮返工」——返工节点总是紧跟在一次未达标的评审之后。
        state_quality_iter = 0
        start = time.perf_counter()

        for mode, payload in pipeline.stream(state, stream_mode=["updates", "debug"],
                                              config={"recursion_limit": 60}):
            if job.cancelled.is_set():
                job.emit({"type": "cancelled", "message": "已被新的生成任务取代。"})
                job.mark_terminal("cancelled")
                return
            if mode == "debug":
                # 节点开始：debug payload 形如 {type:'task', payload:{name, ...}}
                if payload.get("type") != "task":
                    continue
                node_name = (payload.get("payload") or {}).get("name", "")
                # 质量返工节点：在主角色去重之外，单独发一条不去重的「返工」事件，
                # 让用户看到第 N 轮返工真的在跑（否则会被 running_roles/done_roles 静默吞掉）。
                if node_name in Q_REWORK_NODES:
                    dev_role = Q_REWORK_NODES[node_name]
                    job.emit({
                        "type": "rework",
                        "role": dev_role,
                        "label": ROLE_LABELS.get(dev_role, dev_role),
                        "round": state_quality_iter,  # 当前已完成的评审轮次 = 本次返工序号
                    })
                    continue
                # 确定性构建返工：同样发不去重的 rework 事件，round=0 标记「评审前的构建返工」，
                # 让前端在重新生成的几十秒里有可见进度，而不是冻结在「开发已完成」。
                if node_name in DET_REWORK_NODES:
                    dev_role = DET_REWORK_NODES[node_name]
                    job.emit({
                        "type": "rework",
                        "role": dev_role,
                        "label": ROLE_LABELS.get(dev_role, dev_role),
                        "round": 0,
                    })
                    continue
                role = NODE_TO_ROLE.get(node_name)
                if not role or role in running_roles or role in done_roles:
                    continue
                running_roles.add(role)
                job.emit({
                    "type": "node",
                    "status": "running",
                    "role": role,
                    "label": ROLE_LABELS.get(role, role),
                    "elapsed_sec": 0,
                    "total_tokens": 0,
                })
                continue

            # mode == "updates"：节点完成，payload 形如 {node_name: {state_delta}}
            for node_name, delta in payload.items():
                if isinstance(delta, dict):
                    final_state.update(delta)
                # 质量评审完成：发一条不去重的 quality 事件，带本轮分数/轮次/达标结论。
                # 这是让「迭代返工」在官网可见的核心——每轮评审都单独透出，而不是被去重吞掉。
                if node_name == "quality_reviewer" and isinstance(delta, dict):
                    state_quality_iter = int(delta.get("quality_iteration", state_quality_iter + 1))
                    score = int(delta.get("quality_score", 0))
                    target = int(final_state.get("quality_target_score", 90))
                    max_iter = int(final_state.get("max_quality_iterations", 3))
                    pending = delta.get("pending_issues") or []
                    if score >= target:
                        outcome = "passed"          # 达标放行
                    elif state_quality_iter >= max_iter:
                        outcome = "max_reached"      # 到轮次上限放行
                    else:
                        outcome = "rework"           # 触发返工
                    agg = _aggregate_role_metrics(get_metrics(job.id), "quality_reviewer")
                    job.emit({
                        "type": "quality",
                        "role": "quality_reviewer",
                        "label": ROLE_LABELS.get("quality_reviewer", "质量评审"),
                        "iteration": state_quality_iter,
                        "score": score,
                        "target": target,
                        "outcome": outcome,
                        "rework_role": _rework_role_for(final_state, pending) if outcome == "rework" else "",
                        "elapsed_sec": agg["elapsed_sec"],
                        "total_tokens": agg["total_tokens"],
                    })
                    continue  # quality_reviewer 不再走下面的通用 node 去重逻辑
                role = NODE_TO_ROLE.get(node_name)
                if not role or role in done_roles:
                    continue
                done_roles.add(role)
                agg = _aggregate_role_metrics(get_metrics(job.id), role)
                job.emit({
                    "type": "node",
                    "status": "done",
                    "role": role,
                    "label": ROLE_LABELS.get(role, role),
                    "elapsed_sec": agg["elapsed_sec"],
                    "total_tokens": agg["total_tokens"],
                })

        total_elapsed = round(time.perf_counter() - start, 1)
        variant_dir = _write_artifacts(final_state, job)
        job.variant_dir = variant_dir
        metrics = get_metrics(job.id)
        blueprint = final_state.get("blueprint") or {}
        tech = blueprint.get("tech_stack") or {}
        framework = (
            final_state.get("app_framework")
            or tech.get("backend", "")
            or tech.get("framework", "")
        )
        job.emit({
            "type": "done",
            "app_type": final_state.get("app_type", ""),
            "app_framework": framework,
            "total_elapsed_sec": total_elapsed,
            "total_tokens": sum(int(m.get("total_tokens") or 0) for m in metrics),
            "file_count": _count_files(variant_dir),
            "errors": len(final_state.get("errors", [])),
        })
        job.mark_terminal("done")
    except Exception as exc:  # noqa: BLE001
        # 完整异常只记到服务端日志，不回传客户端（B9：避免泄露文件路径/内部实现/API 细节）
        logger.exception("pipeline failed for job %s", job.id)
        job.error = str(exc)
        job.emit({"type": "error", "message": "生成失败，请稍后重试。"})
        job.mark_terminal("error")
    finally:
        clear_run_metrics(job.id)  # 丢弃本 job 的 metrics 桶，避免长期累积


def _count_files(variant_dir: Path) -> int:
    if not variant_dir or not variant_dir.exists():
        return 0
    return sum(
        1 for p in variant_dir.rglob("*")
        if p.is_file() and "node_modules" not in p.parts and "__pycache__" not in p.parts
    )


# ───────────────────────── FastAPI 应用 ─────────────────────────

app = FastAPI(title="AI Fullstack Generator API")


@app.middleware("http")
async def _limit_body_size(request: Request, call_next):
    """拒绝超大请求体（A3：防 user_input 被灌入超大 payload 造成内存/带宽 DoS）。"""
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > MAX_BODY_BYTES:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=413, content={"detail": "请求体过大"})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 开发环境放开；同域反代上线后可收紧
    allow_methods=["*"],
    allow_headers=["*"],
)


class GenerateRequest(BaseModel):
    # 限长既防 DoS（超大请求体），也防把整篇文档当需求灌进 LLM
    user_input: str = Field(..., min_length=1, max_length=MAX_INPUT_CHARS)
    # 官网拆成 Web / Python 两个入口后，前端直接告诉后端走哪条路线，跳过 RA 的分类猜测。
    # 留空（如命令行或旧前端）则由 RA 从需求推断。
    app_type: str = Field(default="", pattern="^(web|python_gui|python_cli)?$")


@app.post("/generate")
def create_generation(req: GenerateRequest, request: Request,
                      x_api_key: str | None = Header(default=None)) -> dict[str, str]:
    _require_api_key(x_api_key)
    user_input = (req.user_input or "").strip()
    if not user_input:
        raise HTTPException(status_code=400, detail="user_input 不能为空")
    job = Job(
        id=uuid.uuid4().hex[:12],
        user_input=user_input,
        app_type=req.app_type or "",
        token=secrets.token_urlsafe(24),
    )
    # 取消仍在跑的旧任务（省下没人看的 LLM 开销）。新任务用独立 run_id 隔离 metrics，
    # 不依赖锁、可立即并行启动——刷新后重新生成时第一个角色会马上开始。
    _cancel_active_jobs(except_id=job.id)
    JOBS[job.id] = job
    logger.info("job created id=%s ip=%s input_len=%d app_type=%s", job.id,
                request.client.host if request.client else "?", len(user_input),
                job.app_type or "auto")
    threading.Thread(target=_run_pipeline, args=(job,), daemon=True).start()
    # 开启鉴权时返回 job_token，客户端须在 stream/download 带上；未开启时为空串
    return {"job_id": job.id, "job_token": job.token if API_AUTH_KEY else ""}


@app.get("/generate/{job_id}/stream")
def stream_generation(job_id: str, token: str | None = None) -> StreamingResponse:
    job = _authorize_job(job_id, token)
    return StreamingResponse(
        _event_stream(job),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _event_stream(job: "Job"):
    """SSE 事件生成器：先回放 events_log 历史（重连补进度），再阻塞 tail 新事件。

    用游标 + Condition：cursor 从 0 起 → 重连时把已发生的事件全部补发；
    追上后 wait 新事件，超时则发心跳防代理断连；遇 done/error 终止。
    抽成独立函数便于直接同步驱动测试（绕开 TestClient 在 SSE 下的 portal 问题）。
    """
    # 先告知客户端这是哪条 job、当前 app_type（前端据此渲染对应角色序列）
    yield _sse({"type": "start", "user_input": job.user_input, "app_type": job.app_type})
    cursor = 0
    terminated = False
    while not terminated:
        with job.cond:
            while cursor >= len(job.events_log) and job.status not in ("done", "error", "cancelled"):
                if not job.cond.wait(timeout=1.0):
                    break  # 超时：跳出去发一次心跳
            pending = job.events_log[cursor:]
            cursor = len(job.events_log)
            status = job.status
        if not pending:
            # 没有新事件：若 job 已进终态（如取消但没来得及 emit），结束流，否则发心跳
            if status in ("done", "error", "cancelled"):
                break
            yield ": keep-alive\n\n"  # 心跳
            continue
        for event in pending:
            yield _sse(event)
            if event.get("type") in ("done", "error", "cancelled"):
                terminated = True


@app.get("/download/{job_id}")
def download_artifacts(job_id: str, token: str | None = None):
    job = _authorize_job(job_id, token)
    if job.status != "done" or not job.variant_dir:
        raise HTTPException(status_code=409, detail="产物尚未就绪")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in job.variant_dir.rglob("*"):
            if not path.is_file():
                continue
            if "node_modules" in path.parts or "__pycache__" in path.parts:
                continue
            zf.write(path, path.relative_to(job.variant_dir))
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{job_id}.zip"'},
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
