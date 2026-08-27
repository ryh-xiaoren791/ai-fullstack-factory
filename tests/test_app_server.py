"""app_server 端点回归测试（第十四次会话）：

锁死 A1/A3 安全修复，并补上审计指出的"app_server 端点零确定性测试"缺口：
- 输入校验（空/超长 user_input 被拒）
- 鉴权开关：默认关时放行；开启时无 key 401、job_token 隔离他人 job
- B9 异常不泄露：错误信息为通用文案
注意：这些测试只打 HTTP 层，用 monkeypatch 截断真实流水线（不调 LLM）。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def client(monkeypatch):
    """构造 TestClient，并把后台流水线替换成 no-op，避免真实生成。

    注意：必须 patch `_run_pipeline` 本身，而不是 `threading.Thread`。
    `app_server.threading` 就是全局 threading 模块，替换它的 Thread 会连带
    打断 starlette TestClient 自己用来跑事件循环的 start_blocking_portal 线程，
    导致 TestClient 构造即死锁。这里只让后台线程的目标函数变成 no-op。
    """
    import app_server
    monkeypatch.setattr(app_server, "_run_pipeline", lambda job: None)
    from fastapi.testclient import TestClient
    return TestClient(app_server.app)


def test_health_ok(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_empty_input_rejected(client):
    # min_length=1 → Pydantic 422
    assert client.post("/generate", json={"user_input": ""}).status_code == 422


def test_overlong_input_rejected(client):
    import app_server
    payload = {"user_input": "x" * (app_server.MAX_INPUT_CHARS + 1)}
    assert client.post("/generate", json={"user_input": payload["user_input"]}).status_code == 422


def test_valid_input_creates_job_no_token_when_auth_off(client):
    """鉴权关闭（默认）时：正常创建 job，job_token 为空串。"""
    resp = client.post("/generate", json={"user_input": "做一个待办事项应用"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["job_id"]
    assert body["job_token"] == ""


def test_stream_unknown_job_returns_404(client):
    assert client.get("/generate/deadbeef/stream").status_code == 404


# ───────────── 鉴权开启场景 ─────────────

def _auth_headers(api_key: str) -> dict[str, str]:
    """测试客户端用的鉴权请求头（值来自参数，避免在源码里出现凭据字面量）。"""
    return {"X-API-Key": api_key}


def _auth_client(monkeypatch, key="test-auth-value"):
    import app_server
    monkeypatch.setattr(app_server, "API_AUTH_KEY", key)
    monkeypatch.setattr(app_server, "_run_pipeline", lambda job: None)
    from fastapi.testclient import TestClient
    return app_server, TestClient(app_server.app)


def test_generate_requires_api_key_when_auth_on(monkeypatch):
    _, c = _auth_client(monkeypatch)
    # 无 key → 401
    assert c.post("/generate", json={"user_input": "x"}).status_code == 401
    # 错 key → 401
    assert c.post("/generate", json={"user_input": "x"},
                  headers=_auth_headers("wrong")).status_code == 401
    # 对 key → 200 且返回 job_token
    resp = c.post("/generate", json={"user_input": "做个博客"},
                  headers=_auth_headers("test-auth-value"))
    assert resp.status_code == 200
    assert resp.json()["job_token"]


def test_job_token_isolates_other_users(monkeypatch):
    """开启鉴权时，没有正确 job_token 不能访问他人 job 的 stream（统一 404 防枚举）。"""
    app_server, c = _auth_client(monkeypatch)
    resp = c.post("/generate", json={"user_input": "做个博客"},
                  headers=_auth_headers("test-auth-value"))
    job_id = resp.json()["job_id"]
    # 不带 token → 404（而非 403，避免泄露 job 存在性）
    assert c.get(f"/generate/{job_id}/stream").status_code == 404
    # 错 token → 404
    assert c.get(f"/generate/{job_id}/stream?token=bad").status_code == 404


def test_pipeline_error_message_is_generic(monkeypatch):
    """B9：流水线异常时客户端只看到通用文案，不泄露内部异常详情。"""
    import app_server
    job = app_server.Job(id="t1", user_input="x")

    def boom():
        raise RuntimeError("secret path /etc/keys leaked")

    monkeypatch.setattr(app_server, "build_pipeline", boom)
    app_server._run_pipeline(job)
    assert job.status == "error"
    ev = job.events_log[-1]
    assert ev["type"] == "error"
    assert "secret path" not in ev["message"]
    assert ev["message"] == "生成失败，请稍后重试。"


# ───────────── app_type 直选路由（问题2） ─────────────

def test_generate_accepts_app_type(client, monkeypatch):
    """POST /generate 接受 app_type，并把它带进 Job，供 graph 直接路由。"""
    import app_server
    captured = {}

    def fake_run(job):
        captured["app_type"] = job.app_type

    monkeypatch.setattr(app_server, "_run_pipeline", fake_run)
    # _run_pipeline 在后台线程跑；这里 Thread 仍真实，但 fake_run 立即返回
    resp = client.post("/generate", json={"user_input": "做个番茄钟", "app_type": "python_gui"})
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    assert app_server.JOBS[job_id].app_type == "python_gui"


def test_generate_rejects_bad_app_type(client):
    """非法 app_type 被 Pydantic pattern 拒掉（422）。"""
    resp = client.post("/generate", json={"user_input": "x", "app_type": "android"})
    assert resp.status_code == 422


def test_generate_app_type_optional(client):
    """不传 app_type 时默认空串（命令行/旧前端仍由 RA 推断）。"""
    resp = client.post("/generate", json={"user_input": "随便做点啥"})
    assert resp.status_code == 200
    import app_server
    assert app_server.JOBS[resp.json()["job_id"]].app_type == ""


def test_forced_app_type_threads_into_initial_state():
    """create_initial_state 透传 forced_app_type，且 graph 路由据此分流。

    强制路线在 route_after_sa 处生效（RA 之后统一先经 SA，RA 不再直接分流）。
    """
    from state import create_initial_state
    from graph import route_after_ra, route_after_sa
    st = create_initial_state("x", forced_app_type="python_gui")
    assert st["forced_app_type"] == "python_gui"
    # 所有路线统一先经 SA
    assert route_after_ra(st) == "system_architect"
    # forced 优先于 brief 的相反推断，在 SA 之后的路由处分流到 Python 路线
    st["architecture_brief"] = "应用类型：web"
    st["blueprint"] = {"tech_stack": {"app_type": "web", "backend": "fastapi+sqlite",
                                      "frontend": "react"}}
    assert route_after_sa(st) == "python_ui_designer"


# ───────────── debug 模式：运行中/已完成两段事件（问题1） ─────────────

class _FakePipeline:
    """模拟 graph.stream(stream_mode=['updates','debug'])：每个节点先吐 task（开始）
    再吐 updates（完成），镜像真实 LangGraph 行为，但不调任何 LLM。"""

    def __init__(self, nodes):
        self._nodes = nodes

    def stream(self, state, stream_mode=None, **kwargs):
        assert stream_mode == ["updates", "debug"]
        for node in self._nodes:
            yield ("debug", {"type": "task", "payload": {"name": node}})
            yield ("updates", {node: {}})


def _patch_pipeline(monkeypatch, nodes):
    import app_server
    monkeypatch.setattr(app_server, "build_pipeline", lambda: _FakePipeline(nodes))
    monkeypatch.setattr(app_server, "reset_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "get_metrics", lambda *a, **k: [])
    monkeypatch.setattr(app_server, "set_run_id", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "clear_run_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "_write_artifacts", lambda state, job: app_server.Path("."))
    monkeypatch.setattr(app_server, "_count_files", lambda d: 3)
    return app_server


def test_run_pipeline_emits_running_then_done(monkeypatch):
    """每个节点先有 status=running，再有 status=done；最后一条是 done 汇总。"""
    app_server = _patch_pipeline(monkeypatch, ["requirements_analyst", "python_developer"])
    job = app_server.Job(id="r1", user_input="做个番茄钟", app_type="python_gui")
    app_server._run_pipeline(job)

    assert job.status == "done"
    node_events = [e for e in job.events_log if e["type"] == "node"]
    # 两个角色 × （running + done）
    statuses = [(e["role"], e["status"]) for e in node_events]
    assert ("requirements_analyst", "running") in statuses
    assert ("requirements_analyst", "done") in statuses
    assert ("python_developer", "running") in statuses
    assert ("python_developer", "done") in statuses
    # running 必须排在同角色 done 之前
    ra_running = statuses.index(("requirements_analyst", "running"))
    ra_done = statuses.index(("requirements_analyst", "done"))
    assert ra_running < ra_done
    assert job.events_log[-1]["type"] == "done"


# ───────────── 重连回放（问题3） ─────────────

def test_stream_replays_full_history_on_reconnect(monkeypatch):
    """job 跑完后再连 SSE，应能回放全部历史事件（含 done），模拟刷新后重连。

    直接驱动 stream_generation 返回的 body_iterator，避免 TestClient 的
    blocking-portal 在 SSE 同步流式下死锁（环境相关，与被测逻辑无关）。
    """
    app_server = _patch_pipeline(monkeypatch, ["requirements_analyst", "system_architect"])
    job = app_server.Job(id="rp1", user_input="做个博客", app_type="web",
                         token=app_server.secrets.token_urlsafe(8))
    app_server.JOBS[job.id] = job
    app_server._run_pipeline(job)  # 同步跑完，事件全在 events_log

    # 重连：直接同步消费事件生成器（done 后自然终止），绕开 TestClient 的 SSE portal 问题
    body = "".join(app_server._event_stream(job))

    assert '"type": "start"' in body
    assert '"app_type": "web"' in body  # start 事件带 app_type，前端据此选角色序列
    assert '"status": "running"' in body
    assert '"status": "done"' in body
    assert '"type": "done"' in body  # 完成汇总也被回放


# ───────────── 取代式并发：新任务取消旧任务（问题：刷新后无法重新生成） ─────────────

class _SlowPipe:
    """每个节点 task→sleep→updates，留出取消窗口（模拟正在跑的旧任务）。"""

    def __init__(self, nodes, delay=0.4):
        self._nodes = nodes
        self._delay = delay

    def stream(self, state, stream_mode=None, **kwargs):
        import time as _t
        for node in self._nodes:
            yield ("debug", {"type": "task", "payload": {"name": node}})
            _t.sleep(self._delay)
            yield ("updates", {node: {}})


def test_cancel_active_jobs_marks_running_cancelled(monkeypatch):
    """_cancel_active_jobs 把在跑的旧任务标记取消，旧任务在节点边界退出为 cancelled 态。"""
    import threading as _th
    import time as _t
    import app_server
    app_server.JOBS.clear()
    monkeypatch.setattr(app_server, "build_pipeline", lambda: _SlowPipe(["requirements_analyst", "python_developer"]))
    monkeypatch.setattr(app_server, "reset_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "get_metrics", lambda *a, **k: [])
    monkeypatch.setattr(app_server, "set_run_id", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "clear_run_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "_write_artifacts", lambda s, j: app_server.Path("."))
    monkeypatch.setattr(app_server, "_count_files", lambda d: 3)

    old = app_server.Job(id="old", user_input="旧", app_type="python_gui")
    app_server.JOBS["old"] = old
    _th.Thread(target=app_server._run_pipeline, args=(old,), daemon=True).start()
    _t.sleep(0.2)  # old 正跑第一个节点

    app_server._cancel_active_jobs(except_id="new")
    # 等 old 在下个节点边界退出
    t0 = _t.perf_counter()
    while old.status not in ("cancelled", "done", "error") and _t.perf_counter() - t0 < 3:
        _t.sleep(0.05)
    assert old.status == "cancelled"
    # 取消事件应已写入日志，供 SSE 通知前端
    assert any(e.get("type") == "cancelled" for e in old.events_log)
    app_server.JOBS.clear()


def test_new_job_starts_promptly_despite_running_old(monkeypatch):
    """旧任务在跑时提交新任务：新任务应在旧任务一个节点边界内开始，而非等整条管道。"""
    import threading as _th
    import time as _t
    import app_server
    app_server.JOBS.clear()
    monkeypatch.setattr(app_server, "build_pipeline", lambda: _SlowPipe(["requirements_analyst", "python_developer"]))
    monkeypatch.setattr(app_server, "reset_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "get_metrics", lambda *a, **k: [])
    monkeypatch.setattr(app_server, "set_run_id", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "clear_run_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "_write_artifacts", lambda s, j: app_server.Path("."))
    monkeypatch.setattr(app_server, "_count_files", lambda d: 3)

    old = app_server.Job(id="old", user_input="旧", app_type="python_gui")
    app_server.JOBS["old"] = old
    _th.Thread(target=app_server._run_pipeline, args=(old,), daemon=True).start()
    _t.sleep(0.2)

    # 模拟 POST /generate 的取代逻辑
    app_server._cancel_active_jobs(except_id="new")
    new = app_server.Job(id="new", user_input="新", app_type="python_gui")
    app_server.JOBS["new"] = new
    _th.Thread(target=app_server._run_pipeline, args=(new,), daemon=True).start()

    t0 = _t.perf_counter()
    while not (new.status == "running" and new.events_log) and _t.perf_counter() - t0 < 5:
        _t.sleep(0.05)
    elapsed = _t.perf_counter() - t0
    assert new.status == "running" and new.events_log, "新任务应已开始"
    assert elapsed < 2.0, f"新任务应立即开始（不依赖旧任务释放锁），实际等了 {elapsed:.2f}s"
    # old 最终会在某个节点边界被取消（best-effort，不再是 new 启动的前提）
    t1 = _t.perf_counter()
    while old.status not in ("cancelled", "done") and _t.perf_counter() - t1 < 3:
        _t.sleep(0.05)
    assert old.status in ("cancelled", "done")
    app_server.JOBS.clear()


def test_cancelled_job_stream_terminates(monkeypatch):
    """被取消的 job，其 SSE 流应能正常结束（不无限挂起）。"""
    import app_server
    app_server.JOBS.clear()
    job = app_server.Job(id="c1", user_input="x", app_type="python_gui")
    job.emit({"type": "node", "status": "running", "role": "requirements_analyst",
              "label": "需求分析", "elapsed_sec": 0, "total_tokens": 0})
    job.emit({"type": "cancelled", "message": "已被新的生成任务取代。"})
    job.mark_terminal("cancelled")
    body = "".join(app_server._event_stream(job))
    assert '"type": "cancelled"' in body
    assert '"type": "start"' in body


class _QualityLoopPipe:
    """模拟带质量评审循环的流水线：评审每轮带 score/quality_iteration 的 delta，
    中间夹质量返工节点。用来验证后端把每一轮评审/返工都透出（不去重）。"""

    def __init__(self, rounds, app_type="python_gui"):
        # rounds: [(score, target, max_iter), ...] 按轮次给分
        self._rounds = rounds
        self._app_type = app_type

    def stream(self, state, stream_mode=None, **kwargs):
        assert stream_mode == ["updates", "debug"]
        yield ("debug", {"type": "task", "payload": {"name": "requirements_analyst"}})
        yield ("updates", {"requirements_analyst": {"app_type": self._app_type}})
        yield ("debug", {"type": "task", "payload": {"name": "python_developer"}})
        yield ("updates", {"python_developer": {}})
        rework_node = "q_python_rework" if "python" in self._app_type else "q_frontend_rework"
        for i, (score, target, max_iter) in enumerate(self._rounds, start=1):
            yield ("debug", {"type": "task", "payload": {"name": "quality_reviewer"}})
            yield ("updates", {"quality_reviewer": {
                "quality_score": score,
                "quality_iteration": i,
                "quality_target_score": target,
                "max_quality_iterations": max_iter,
                "pending_issues": [] if score >= target else [{"target": "python", "severity": "high"}],
                "app_type": self._app_type,
            }})
            stopped = score >= target or i >= max_iter
            if not stopped:
                yield ("debug", {"type": "task", "payload": {"name": rework_node}})
                yield ("updates", {rework_node: {}})
        yield ("debug", {"type": "task", "payload": {"name": "doc_writer"}})
        yield ("updates", {"doc_writer": {}})


def test_run_pipeline_emits_each_quality_round(monkeypatch):
    """质量评审每轮都发一条不去重的 quality 事件，带 iteration/score/outcome；
    返工节点发独立 rework 事件。模拟 55→88→90 三轮（前两轮返工，末轮达标）。"""
    import app_server
    monkeypatch.setattr(app_server, "build_pipeline",
                        lambda: _QualityLoopPipe([(55, 90, 3), (88, 90, 3), (90, 90, 3)]))
    monkeypatch.setattr(app_server, "reset_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "get_metrics", lambda *a, **k: [])
    monkeypatch.setattr(app_server, "set_run_id", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "clear_run_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "_write_artifacts", lambda s, j: app_server.Path("."))
    monkeypatch.setattr(app_server, "_count_files", lambda d: 3)

    job = app_server.Job(id="q1", user_input="做个天气", app_type="python_gui")
    app_server._run_pipeline(job)

    quality_events = [e for e in job.events_log if e["type"] == "quality"]
    # 三轮评审，每轮一条且不被去重
    assert [e["iteration"] for e in quality_events] == [1, 2, 3]
    assert [e["score"] for e in quality_events] == [55, 88, 90]
    assert [e["outcome"] for e in quality_events] == ["rework", "rework", "passed"]
    # 前两轮未达标 → 标注返工角色为 python_developer
    assert quality_events[0]["rework_role"] == "python_developer"
    assert quality_events[2]["rework_role"] == ""  # 达标轮无返工

    rework_events = [e for e in job.events_log if e["type"] == "rework"]
    # 两次返工，round 跟随当时已完成的评审轮次
    assert [e["round"] for e in rework_events] == [1, 2]
    assert all(e["role"] == "python_developer" for e in rework_events)


def test_run_pipeline_quality_max_reached_outcome(monkeypatch):
    """到轮次上限仍未达标：末轮 outcome=max_reached（放行而非返工）。"""
    import app_server
    monkeypatch.setattr(app_server, "build_pipeline",
                        lambda: _QualityLoopPipe([(60, 90, 2), (70, 90, 2)]))
    monkeypatch.setattr(app_server, "reset_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "get_metrics", lambda *a, **k: [])
    monkeypatch.setattr(app_server, "set_run_id", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "clear_run_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "_write_artifacts", lambda s, j: app_server.Path("."))
    monkeypatch.setattr(app_server, "_count_files", lambda d: 3)

    job = app_server.Job(id="q2", user_input="x", app_type="python_gui")
    app_server._run_pipeline(job)
    quality_events = [e for e in job.events_log if e["type"] == "quality"]
    assert [e["outcome"] for e in quality_events] == ["rework", "max_reached"]


def test_run_pipeline_web_rework_role_targets_backend(monkeypatch):
    """web 路线评审报后端问题时，rework_role 标为 backend_developer。"""
    import app_server
    pipe = _QualityLoopPipe([(70, 90, 3), (92, 90, 3)], app_type="web")
    # web 的未达标轮 pending_issues 用 backend target
    monkeypatch.setattr(app_server, "build_pipeline", lambda: pipe)
    monkeypatch.setattr(app_server, "reset_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "get_metrics", lambda *a, **k: [])
    monkeypatch.setattr(app_server, "set_run_id", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "clear_run_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "_write_artifacts", lambda s, j: app_server.Path("."))
    monkeypatch.setattr(app_server, "_count_files", lambda d: 3)

    # 覆写首轮 pending_issues 为 backend
    job = app_server.Job(id="q3", user_input="做个博客", app_type="web")
    # 直接验证 _rework_role_for 的分派逻辑
    assert app_server._rework_role_for({"app_type": "web"},
                                       [{"target": "backend"}]) == "backend_developer"
    assert app_server._rework_role_for({"app_type": "web"},
                                       [{"target": "frontend"}]) == "frontend_developer"
    assert app_server._rework_role_for({"app_type": "python_gui"},
                                       [{"target": "python"}]) == "python_developer"


class _StuckLastNodePipe:
    """RA 秒过，python_developer 卡在节点内部 sleep（模拟最后一个角色的长阻塞调用）。
    取消标志在节点内部检查不到——这正是旧全局锁设计下新任务被卡死的根因场景。"""

    def __init__(self, block_sec=5.0):
        self._block = block_sec

    def stream(self, state, stream_mode=None, **kwargs):
        import time as _t
        yield ("debug", {"type": "task", "payload": {"name": "requirements_analyst"}})
        yield ("updates", {"requirements_analyst": {}})
        yield ("debug", {"type": "task", "payload": {"name": "python_developer"}})
        _t.sleep(self._block)  # 卡在最后一个长节点内部，循环回不来
        yield ("updates", {"python_developer": {}})


def test_new_job_runs_while_old_stuck_in_long_node(monkeypatch):
    """核心回归：旧任务卡在最后一个长节点内部（未到取消边界）时，
    新任务必须仍能立即并行启动并完成，而非被旧任务阻塞数分钟（用户实测的刷新卡死场景）。"""
    import threading as _th
    import time as _t
    import app_server
    app_server.JOBS.clear()
    monkeypatch.setattr(app_server, "reset_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "get_metrics", lambda *a, **k: [])
    monkeypatch.setattr(app_server, "set_run_id", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "clear_run_metrics", lambda *a, **k: None)
    monkeypatch.setattr(app_server, "_write_artifacts", lambda s, j: app_server.Path("."))
    monkeypatch.setattr(app_server, "_count_files", lambda d: 3)

    # 任务 old 卡在长节点里
    monkeypatch.setattr(app_server, "build_pipeline", lambda: _StuckLastNodePipe(block_sec=5.0))
    old = app_server.Job(id="old", user_input="旧", app_type="python_gui")
    app_server.JOBS["old"] = old
    _th.Thread(target=app_server._run_pipeline, args=(old,), daemon=True).start()
    _t.sleep(1.0)  # old 此刻卡在 python_developer 内部
    assert old.status == "running"

    # 任务 new：用快管道，必须立即跑完，不等 old 的长节点
    monkeypatch.setattr(app_server, "build_pipeline", lambda: _FakePipeline(["requirements_analyst", "python_developer"]))
    app_server._cancel_active_jobs(except_id="new")
    new = app_server.Job(id="new", user_input="新", app_type="python_gui")
    app_server.JOBS["new"] = new
    t0 = _t.perf_counter()
    _th.Thread(target=app_server._run_pipeline, args=(new,), daemon=True).start()
    while new.status not in ("done", "error") and _t.perf_counter() - t0 < 3:
        _t.sleep(0.02)
    elapsed = _t.perf_counter() - t0
    assert new.status == "done", f"新任务应完成，实际 {new.status}"
    assert elapsed < 2.0, f"新任务不应等旧任务的长节点（5s），实际 {elapsed:.2f}s"
    app_server.JOBS.clear()





