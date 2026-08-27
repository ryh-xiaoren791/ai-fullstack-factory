"""A 档正确性修复的回归测试（第十四次会话）：

锁死几处"能骗过验证闸门 / 静默吐空产物"的修复，防止再次悄悄回退：
- A4 python_build_verification 路径 bug（正/反斜杠不一致 → 0 文件检查却 passed:true）
- A5 Python 路线返工环（build_issues 不再被丢弃）
- A6/A7 frontend/backend 首次 LLM 异常不再早返回吐空产物（continue 重试）
- A8 parser 不再静默丢弃内容不同的无名块、计数器不错位
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ───────────── A8 parser ─────────────

def test_parse_distinct_untitled_blocks_all_kept():
    """两个内容不同的无名块都要保留，untitled 序号连续不跳号。"""
    from utils.parser import parse_code_blocks
    text = "```python\nprint(1)\n```\n\n```python\nprint(2)\n```"
    files = parse_code_blocks(text)
    assert files == {"untitled_1.python": "print(1)", "untitled_2.python": "print(2)"}


def test_parse_identical_untitled_blocks_deduped():
    """内容完全相同的无名块才去重（避免重复文件）。"""
    from utils.parser import parse_code_blocks
    text = "```python\nprint(1)\n```\n\n```python\nprint(1)\n```"
    files = parse_code_blocks(text)
    assert files == {"untitled_1.python": "print(1)"}


# ───────────── A4 python_build_verification 路径 bug ─────────────

def _run_py_verify(python_code: str) -> dict:
    from nodes.python_build_verification import python_build_verification_node
    from state import create_initial_state
    state = create_initial_state("测试", max_iterations=2)
    state["python_code"] = python_code
    state["app_type"] = "python_gui"
    return python_build_verification_node(state)


def test_py_verify_checks_real_written_files():
    """合法 .py 必须真的被语法校验（旧 bug：反斜杠拼路径 → 0 文件检查）。"""
    code = "```python:app.py\nimport sys\n\nif __name__ == '__main__':\n    print('ok')\n```"
    result = _run_py_verify(code)
    report = json.loads(result["build_report"])
    assert report["passed"] is True
    assert report["reports"][0]["files_checked"] >= 1


def test_py_verify_catches_syntax_error():
    """有语法错误的 .py 必须 passed:false。"""
    code = "```python:app.py\ndef broken(:\n    pass\n```"
    result = _run_py_verify(code)
    report = json.loads(result["build_report"])
    assert report["passed"] is False
    assert any(i.get("target") == "python" for i in result["build_issues"])


def test_py_verify_increments_iteration():
    """验证节点须递增 iteration，供返工路由判上限。"""
    code = "```python:app.py\nif __name__ == '__main__':\n    pass\n```"
    result = _run_py_verify(code)
    assert result["iteration"] == 1


# ───────────── A5 Python 路线返工路由（第二十次会话后：终点改为 quality_reviewer）─────────────

def test_route_after_python_build_passes_to_quality():
    from graph import route_after_python_build
    state = {"build_report": json.dumps({"passed": True}), "iteration": 1,
             "max_iterations": 2, "build_issues": []}
    assert route_after_python_build(state) == "quality_reviewer"


def test_route_after_python_build_reworks_on_failure():
    from graph import route_after_python_build
    state = {"build_report": json.dumps({"passed": False}), "iteration": 1,
             "max_iterations": 2, "build_issues": [{"target": "python"}]}
    assert route_after_python_build(state) == "python_rework"


def test_route_after_python_build_stops_at_limit():
    """到返工上限即使没通过也要离开确定性返工（进质量评审），防死循环。"""
    from graph import route_after_python_build
    state = {"build_report": json.dumps({"passed": False}), "iteration": 2,
             "max_iterations": 2, "build_issues": [{"target": "python"}]}
    assert route_after_python_build(state) == "quality_reviewer"


def test_route_after_python_build_bad_json_to_quality():
    from graph import route_after_python_build
    assert route_after_python_build({"build_report": "not json"}) == "quality_reviewer"


# ───────────── A6/A7 首次 LLM 异常不吐空产物 ─────────────

def test_backend_exhausts_retries_on_llm_exception(monkeypatch):
    """call_llm 每次都抛异常时，backend 节点应跑满重试再带错误返回，而非首次就早返回。"""
    import nodes.backend_developer as bd
    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise RuntimeError("api down")

    monkeypatch.setattr(bd, "call_llm", boom)
    from config import NODE_ATTEMPT_LIMITS
    state = {
        "blueprint": {"tech_stack": {"backend": "fastapi+sqlite"}, "endpoints": [], "entities": []},
        "errors": [], "pending_issues": [],
    }
    result = bd.backend_developer_node(state)
    # 跑满了所有尝试（证明没在首次异常早返回）
    assert calls["n"] == NODE_ATTEMPT_LIMITS["backend_developer"]
    assert result.get("errors")


def test_frontend_exhausts_retries_on_llm_exception(monkeypatch):
    """scaffold 调用每次抛异常时，frontend 节点应跑满重试，不在首次异常吞掉后继续浪费 pages 调用。"""
    import nodes.frontend_developer as fd
    calls = {"scaffold": 0, "pages": 0}

    def scaffold_boom(*a, **k):
        calls["scaffold"] += 1
        raise RuntimeError("api down")

    def pages_spy(*a, **k):
        calls["pages"] += 1
        return ""

    monkeypatch.setattr(fd, "_generate_scaffold", scaffold_boom)
    monkeypatch.setattr(fd, "_generate_pages", pages_spy)
    from config import NODE_ATTEMPT_LIMITS
    state = {
        "blueprint": {"tech_stack": {"frontend": "react+vite+ts"}, "ui_routes": [], "endpoints": []},
        "errors": [], "pending_issues": [], "ui_spec": "",
    }
    result = fd.frontend_developer_node(state)
    # scaffold 跑满重试，pages 一次都不该被调用（异常后直接 continue，不浪费）
    assert calls["scaffold"] == NODE_ATTEMPT_LIMITS["frontend_developer"]
    assert calls["pages"] == 0
    assert result.get("errors")


# ───────────── 双 BrowserRouter 白屏（实跑发现：build 过但运行崩）─────────────

def test_dedupe_browser_router_strips_app_router():
    """main.tsx 已有 BrowserRouter 时，App.tsx 多余的那层必须被剥掉（否则 v6 运行时白屏）。"""
    from nodes.frontend_developer import _dedupe_browser_router
    main = "import { BrowserRouter } from 'react-router-dom'\nrender(<BrowserRouter><App/></BrowserRouter>)\n"
    app = (
        "import { useEffect } from 'react'\n"
        "import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'\n"
        "export default function App(){\n"
        "  return (<BrowserRouter><Routes><Route path='/' element={<X/>}/></Routes></BrowserRouter>)\n"
        "}\n"
    )
    out = _dedupe_browser_router({"frontend/src/main.tsx": main, "frontend/src/App.tsx": app})
    fixed = out["frontend/src/App.tsx"]
    assert "BrowserRouter" not in fixed              # import + JSX 都清掉
    assert "<>" in fixed and "</>" in fixed          # 外壳换成 Fragment
    assert "Routes" in fixed and "Navigate" in fixed and "useEffect" in fixed  # 其余保留
    assert out["frontend/src/main.tsx"] == main      # main.tsx 不动


def test_dedupe_browser_router_noop_when_main_has_none():
    """规范位置 main.tsx 没有 Router 时不擅自改 App（避免把唯一的 Router 也删了）。"""
    from nodes.frontend_developer import _dedupe_browser_router
    main = "render(<App/>)\n"
    app = "import { BrowserRouter, Routes } from 'react-router-dom'\nexport default function App(){return <BrowserRouter><Routes/></BrowserRouter>}\n"
    out = _dedupe_browser_router({"frontend/src/main.tsx": main, "frontend/src/App.tsx": app})
    assert out["frontend/src/App.tsx"] == app



