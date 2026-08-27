"""质量评审回路 + 文档生成的回归测试（第二十次会话新增）。

重点守护审计发现的三个致命不变量：
1. quality_iteration 无条件自增（含 LLM 失败兜底分支）→ 强有界、不死循环。
2. 全图唯一连 END 的节点是 doc_writer（漏改 END 映射会跳过评审/文档）。
3. route_after_quality 按 app_type 分派 + catch-all 到 doc_writer（终止优先）。
"""
import json

import pytest

import config
from nodes import quality_reviewer, doc_writer
from graph import route_after_quality, route_after_q_backend_rework, build_pipeline


def _base_state(**over):
    s = {
        "app_type": "web", "user_input": "做个博客", "srs": "需求", "blueprint": {},
        "backend_code": "", "frontend_code": "", "python_code": "",
        "review_report": "", "build_report": "", "build_issues": [], "errors": [],
        "quality_report": "", "quality_score": 0, "quality_iteration": 0,
        "max_quality_iterations": 3, "quality_target_score": 90, "pending_issues": [],
    }
    s.update(over)
    return s


# ───────────── 终止性：quality_iteration 无条件自增 ─────────────

def test_quality_iteration_increments_on_llm_failure(monkeypatch):
    """审计 HIGH #1：LLM 两个模型都失败时，quality_iteration 仍必须 +1，否则死循环。"""
    monkeypatch.setattr(quality_reviewer, "_try_review", lambda *a, **k: None)
    out = quality_reviewer.quality_reviewer_node(_base_state(quality_iteration=0))
    assert out["quality_iteration"] == 1
    assert "quality_score" in out  # 兜底分存在
    assert out["pending_issues"] == []  # 失败兜底不带返工 issues


def test_quality_iteration_increments_on_success(monkeypatch):
    monkeypatch.setattr(quality_reviewer, "_try_review",
                        lambda *a, **k: {"score": 60, "issues": [{"target": "frontend", "severity": "high",
                                                                  "description": "x", "fix_instruction": "y"}]})
    out = quality_reviewer.quality_reviewer_node(_base_state(quality_iteration=1))
    assert out["quality_iteration"] == 2
    assert out["quality_score"] == 60
    # 未达标且未到上限 → 带 issues 触发返工
    assert len(out["pending_issues"]) == 1


def test_quality_clears_issues_when_reaching_limit(monkeypatch):
    """到轮次上限即使低分也清空 issues（放行，不再返工）。"""
    monkeypatch.setattr(quality_reviewer, "_try_review",
                        lambda *a, **k: {"score": 50, "issues": [{"target": "frontend"}]})
    out = quality_reviewer.quality_reviewer_node(_base_state(quality_iteration=2, max_quality_iterations=3))
    assert out["quality_iteration"] == 3
    assert out["pending_issues"] == []  # 第3轮即上限 → 放行


def test_quality_clears_issues_when_score_reaches_target(monkeypatch):
    monkeypatch.setattr(quality_reviewer, "_try_review",
                        lambda *a, **k: {"score": 92, "issues": []})
    out = quality_reviewer.quality_reviewer_node(_base_state(quality_iteration=0))
    assert out["quality_score"] == 92
    assert out["pending_issues"] == []


def test_score_clamped(monkeypatch):
    monkeypatch.setattr(quality_reviewer, "_try_review", lambda *a, **k: {"score": 250})
    out = quality_reviewer.quality_reviewer_node(_base_state())
    assert out["quality_score"] == 100
    monkeypatch.setattr(quality_reviewer, "_try_review", lambda *a, **k: {"score": -5})
    out = quality_reviewer.quality_reviewer_node(_base_state())
    assert out["quality_score"] == 0


# ───────────── route_after_quality 分派 ─────────────

def test_route_quality_stops_at_target():
    assert route_after_quality(_base_state(quality_score=90, quality_iteration=1)) == "doc_writer"
    assert route_after_quality(_base_state(quality_score=95, quality_iteration=1)) == "doc_writer"


def test_route_quality_stops_at_max_iter():
    """到上限即便低分也去 doc_writer（终止）。"""
    assert route_after_quality(_base_state(quality_score=40, quality_iteration=3,
                                           max_quality_iterations=3)) == "doc_writer"


def test_route_quality_web_dispatch_by_target():
    st = _base_state(quality_score=50, quality_iteration=1,
                     pending_issues=[{"target": "backend"}])
    assert route_after_quality(st) == "q_backend_rework"
    st = _base_state(quality_score=50, quality_iteration=1,
                     pending_issues=[{"target": "frontend"}])
    assert route_after_quality(st) == "q_frontend_rework"


def test_route_quality_python_always_python_rework():
    """python 路线忽略 target 细分（即便 reviewer 误标 frontend），一律 q_python_rework。"""
    st = _base_state(app_type="python_gui", quality_score=50, quality_iteration=1,
                     pending_issues=[{"target": "frontend"}])
    assert route_after_quality(st) == "q_python_rework"


def test_route_quality_unknown_apptype_terminates():
    """app_type 无法识别 → 终止优先，直接 doc_writer。"""
    st = _base_state(app_type="weird", quality_score=10, quality_iteration=1,
                     pending_issues=[{"target": "backend"}])
    assert route_after_quality(st) == "doc_writer"


def test_route_quality_missing_score_treated_as_pass():
    """审计 MEDIUM：score 读不到时默认按达标，让坏 reviewer 优雅收尾、不硬烧返工。"""
    st = _base_state(quality_iteration=1)
    del st["quality_score"]
    assert route_after_quality(st) == "doc_writer"


def test_route_quality_empty_issues_terminates():
    """截断/坏评审兜底：score<target 但 pending_issues 为空时，无反馈可指导返工，
    必须终止去 doc_writer，绝不盲目重跑 developer（空反馈会浪费一轮且可能恶化已通过部分）。
    这是真实复现过的 bug：reviewer 输出被 SSE 流截断 → issues 丢失 → 曾错误地盲跑前端。"""
    st = _base_state(quality_score=50, quality_iteration=1, pending_issues=[])
    assert route_after_quality(st) == "doc_writer"
    # python 路线同样：空 issues 不应触发 q_python_rework
    st_py = _base_state(app_type="python_gui", quality_score=30, quality_iteration=1, pending_issues=[])
    assert route_after_quality(st_py) == "doc_writer"


def test_try_review_rejects_truncated_review(monkeypatch):
    """_try_review 截断检测：LLM 返回「score<target 却无 issues」（典型截断特征）时判失败返回 None，
    以触发 fallback 重评，而不是把半截评审当成功（会导致 pending_issues 为空、漏掉真问题）。"""
    monkeypatch.setattr(quality_reviewer, "call_llm",
                        lambda *a, **k: '{"score": 82, "dimensions": {"功能完整性": {"score": 78, "comment": "x"}}}')
    out = quality_reviewer._try_review("m", "sys", "usr", "quality_reviewer", target=90)
    assert out is None  # 无 issues 的低分 = 截断 → 失败
    # 完整评审（带 issues）应正常通过
    monkeypatch.setattr(quality_reviewer, "call_llm",
                        lambda *a, **k: '{"score": 82, "issues": [{"target": "backend", "severity": "high", "description": "d", "fix_instruction": "f"}]}')
    out2 = quality_reviewer._try_review("m", "sys", "usr", "quality_reviewer", target=90)
    assert out2 is not None and len(out2["issues"]) == 1
    # 达标分(>=target)即使无 issues 也合法（放行态）
    monkeypatch.setattr(quality_reviewer, "call_llm", lambda *a, **k: '{"score": 92, "issues": []}')
    out3 = quality_reviewer._try_review("m", "sys", "usr", "quality_reviewer", target=90)
    assert out3 is not None and out3["score"] == 92


def test_truncated_review_falls_back_then_terminates(monkeypatch):
    """端到端：主模型返回截断评审 → _try_review 判失败 → 切 fallback；
    若 fallback 也截断 → 兜底分 + 空 issues → route 终止。不死循环、不盲返工。"""
    monkeypatch.setattr(quality_reviewer, "call_llm",
                        lambda *a, **k: '{"score": 70, "dimensions": {}}')  # 两个模型都"截断"
    out = quality_reviewer.quality_reviewer_node(_base_state(quality_iteration=0))
    assert out["quality_iteration"] == 1          # 计数器仍自增（终止性）
    assert out["pending_issues"] == []            # 无半截 issues 泄漏
    st = {**_base_state(), **out}
    assert route_after_quality(st) == "doc_writer"  # 空 issues → 终止


def test_route_q_backend_rework_skips_frontend_when_no_frontend_issue():
    assert route_after_q_backend_rework(_base_state(pending_issues=[{"target": "backend"}])) == "q_build_verify"
    assert route_after_q_backend_rework(_base_state(pending_issues=[{"target": "frontend"}])) == "q_frontend_rework"


# ───────────── 图拓扑：唯一 END 是 doc_writer ─────────────

def test_only_doc_writer_connects_to_end():
    """审计 HIGH #3：全图连 END 的入边有且仅有 doc_writer。"""
    g = build_pipeline().get_graph()
    end_sources = sorted({e.source for e in g.edges if e.target == "__end__"})
    assert end_sources == ["doc_writer"]


def test_pipeline_compiles():
    assert build_pipeline() is not None


# ───────────── 全循环终止性（最坏情况必收敛）─────────────

def test_full_loop_terminates_with_low_scores(monkeypatch):
    """模拟 reviewer 永远给同样的【低分】（持平且远未达标）：不能早停——低分卡住不是收敛而是真没修好，
    必须继续返工，靠硬上限 max_quality_iterations 兜底终止（绝不无限循环）。
    （这正是用户实测 50→50 被错误早停的反例：低分持平必须继续冲分到上限。）"""
    monkeypatch.setattr(quality_reviewer, "_try_review",
                        lambda *a, **k: {"score": 10, "issues": [{"target": "frontend"}]})
    st = _base_state(quality_iteration=0)  # max_quality_iterations=3
    seen_iters = []
    for _ in range(10):  # 远超 max，验证有界
        out = quality_reviewer.quality_reviewer_node(st)
        st = {**st, **out}
        seen_iters.append(st["quality_iteration"])
        decision = route_after_quality(st)
        if decision == "doc_writer":
            break
    assert st["quality_iteration"] == 3  # 低分不早停，跑满硬上限才停
    assert decision == "doc_writer"
    assert seen_iters == [1, 2, 3]


def test_full_loop_early_stops_on_high_plateau(monkeypatch):
    """高位持平（逼近达标线 target-10 内）才触发无改进早停：避免高位震荡空耗，
    keep-best 保证交付历史最高分那版。如 85→85（target=90）应在第 2 轮早停。"""
    monkeypatch.setattr(quality_reviewer, "_try_review",
                        lambda *a, **k: {"score": 85, "issues": [{"target": "frontend"}]})
    st = _base_state(quality_iteration=0)
    seen_iters = []
    for _ in range(10):
        out = quality_reviewer.quality_reviewer_node(st)
        st = {**st, **out}
        seen_iters.append(st["quality_iteration"])
        if route_after_quality(st) == "doc_writer":
            break
    assert st["quality_iteration"] == 2  # 高位持平 → 第2轮早停
    assert seen_iters == [1, 2]


def test_full_loop_runs_to_max_when_improving(monkeypatch):
    """分数持续改进但始终不达标：无改进早停不触发，跑满 max 轮才收尾。
    守护「早停只在停滞/倒退时触发，不误杀仍在爬升的循环」这一不变量。"""
    scores = iter([40, 55, 70, 80, 85])  # 单调递增、始终 <90
    monkeypatch.setattr(quality_reviewer, "_try_review",
                        lambda *a, **k: {"score": next(scores), "issues": [{"target": "frontend"}]})
    st = _base_state(quality_iteration=0, max_quality_iterations=5)
    decision = None
    for _ in range(10):
        out = quality_reviewer.quality_reviewer_node(st)
        st = {**st, **out}
        decision = route_after_quality(st)
        if decision == "doc_writer":
            break
    assert st["quality_iteration"] == 5  # 改进中不早停，跑满 max
    assert decision == "doc_writer"


# ───────────── 文档组装（web / python）─────────────

def test_doc_assembly_web():
    bp = {"tech_stack": {"backend": "fastapi+sqlite", "frontend": "react+vite+ts"},
          "entities": [{"name": "User", "table": "users",
                        "fields": [{"name": "id", "type": "int", "primary_key": True}]}],
          "endpoints": [{"method": "GET", "path": "/api/users", "description": "列表"}],
          "ui_routes": [{"path": "/", "page": "Home", "page_kind": "list", "bound_endpoints": ["GET /api/users"]}]}
    st = _base_state(blueprint=bp, quality_report=json.dumps({"score": 91, "summary": "ok",
                     "dimensions": {"功能完整性": {"score": 90, "comment": "c"}}}))
    api = doc_writer._doc_api_and_data(st)
    assert "User" in api and "/api/users" in api  # 实体表 + 接口表
    tq = doc_writer._doc_test_and_quality(st)
    assert "91" in tq and "功能完整性" in tq
    dep = doc_writer._doc_deploy(st)
    assert "fastapi+sqlite" in dep
    ops = doc_writer._doc_operations(st)
    assert "运维手册" in ops and "故障排查" in ops and "CORS" in ops  # web 运维含故障表


def test_doc_assembly_renders_doc_completeness_dimension():
    """七维度评审里新增的「文档完整度」应被测试与质量文档原样渲染。"""
    st = _base_state(quality_report=json.dumps({"score": 88, "summary": "ok", "dimensions": {
        "文档完整度": {"score": 75, "comment": "README 缺启动说明"}}}))
    tq = doc_writer._doc_test_and_quality(st)
    assert "文档完整度" in tq and "README 缺启动说明" in tq


def test_doc_assembly_python_no_api():
    st = _base_state(app_type="python_gui", blueprint={"tech_stack": {"framework": "tkinter"}})
    api = doc_writer._doc_api_and_data(st)
    assert "不对外提供 HTTP 接口" in api  # python 路线无接口表
    dep = doc_writer._doc_deploy(st)
    assert "python app.py" in dep


def test_doc_writer_node_falls_back_without_llm(monkeypatch):
    """LLM 失败时 doc_writer 仍产出全部文档（含兜底的架构设计/用户手册），不阻塞。"""
    monkeypatch.setattr(doc_writer, "_llm_narrative", lambda state: doc_writer._fallback_narrative(state))
    out = doc_writer.doc_writer_node(_base_state(blueprint={"tech_stack": {"backend": "fastapi+sqlite"}}))
    docs = out["project_docs"]
    for name in ("docs/接口与数据.md", "docs/测试与质量.md", "docs/使用与部署.md",
                 "docs/架构设计.md", "docs/用户手册.md"):
        assert name in docs and docs[name].strip()


# ───────────── 评审跨轮记忆（last_quality_issues + {prev_issues}）─────────────

def test_prompt_has_prev_issues_placeholder():
    """评审 prompt 必须含 {prev_issues} 占位符，否则跨轮问题无法注入。"""
    text = quality_reviewer.PROMPT_PATH.read_text(encoding="utf-8")
    assert "{prev_issues}" in text


def test_node_records_full_issues_even_when_stopping(monkeypatch):
    """will_stop 清空 pending_issues（路由用），但 last_quality_issues 必须保留本轮全量 issues 供下一轮复审。"""
    issues = [{"target": "python", "severity": "high", "description": "X 坏了", "fix_instruction": "修 X"}]
    monkeypatch.setattr(quality_reviewer, "_try_review", lambda *a, **k: {"score": 50, "issues": issues})
    out = quality_reviewer.quality_reviewer_node(_base_state(quality_iteration=2, max_quality_iterations=3))
    assert out["pending_issues"] == []            # 到上限放行 → 路由清空
    assert out["last_quality_issues"] == issues    # 记忆保留全量


def test_prev_issues_injected_into_prompt_on_rework(monkeypatch):
    """复审轮（iter>0 且有 last_quality_issues）：上一轮问题描述应注入 user_prompt，供逐条复审。"""
    captured = {}

    def fake_try(model, system_prompt, user_prompt, node_name, target=90):
        captured["up"] = user_prompt
        return {"score": 70, "issues": [{"target": "python", "severity": "high",
                                         "description": "新问题Z", "fix_instruction": "f"}]}

    monkeypatch.setattr(quality_reviewer, "_try_review", fake_try)
    st = _base_state(quality_iteration=1,
                     last_quality_issues=[{"target": "python", "severity": "high", "description": "上轮问题ABC"}])
    quality_reviewer.quality_reviewer_node(st)
    assert "上轮问题ABC" in captured["up"]


def test_prev_issues_suppressed_on_first_round(monkeypatch):
    """首轮（iter=0）强制 prev_issues 为「无」，绝不把残留记忆注入 prompt。"""
    captured = {}

    def fake_try(model, system_prompt, user_prompt, node_name, target=90):
        captured["up"] = user_prompt
        return {"score": 50, "issues": [{"target": "python", "severity": "high",
                                         "description": "d", "fix_instruction": "f"}]}

    monkeypatch.setattr(quality_reviewer, "_try_review", fake_try)
    quality_reviewer.quality_reviewer_node(
        _base_state(quality_iteration=0, last_quality_issues=[{"target": "python", "description": "残留XYZ"}]))
    assert "残留XYZ" not in captured["up"]


# ───────────── 模型配置 ─────────────

def test_quality_models_resolvable():
    from utils.llm import _resolve_provider
    for key in ("quality_reviewer", "quality_reviewer_fallback", "doc_writer"):
        model = config.AGENT_MODELS[key]
        assert _resolve_provider(model)["name"]  # provider 可解析
