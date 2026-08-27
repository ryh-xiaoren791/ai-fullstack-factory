"""GUI 回调冒烟回归测试（本会话新增）。

守护：构造冒烟通过后，逐个触发按钮/菜单 command 回调，抓「构造没事、一点就崩」的结构性 bug
（如 ttkbootstrap Toplevel(self, title=) 的参数绑定 TypeError），且不误伤业务/输入态异常
（ValueError/KeyError 等），不误拦健康产物。
"""
import pytest

import config
from nodes import python_build_verification as pbv


def _has_tk():
    try:
        import tkinter
        r = tkinter.Tk()
        r.destroy()
        return True
    except Exception:
        return False


# ── 确定性：harness 内容 + 开关 + 返回映射（不依赖 tk，CI 必跑）──

def test_harness_contains_callback_smoke_blocks():
    h = pbv._GUI_SMOKE_HARNESS
    assert "_CALLBACKS" in h and "GUI_CALLBACK:" in h          # 捕获 + 上报
    assert "messagebox" in h and "askstring" in h              # 防阻塞对话框 patch
    assert "got multiple values" in h                          # 参数绑定型 TypeError 判定


def test_callback_smoke_toggle_default_on():
    assert getattr(config, "ENABLE_GUI_CALLBACK_SMOKE", None) is True


def test_gui_smoke_maps_callback_crash_to_high_issue(tmp_path, monkeypatch):
    """子进程 rc=7 + GUI_CALLBACK stderr → 一条 high 的 python issue。"""
    f = tmp_path / "app.py"
    f.write_text("import tkinter\n", encoding="utf-8")

    class _Proc:
        returncode = 7
        stdout = ""
        stderr = "GUI_CALLBACK:TypeError:Dlg.__init__() got multiple values for argument 'title'"

    monkeypatch.setattr(pbv.subprocess, "run", lambda *a, **k: _Proc())
    issues, ran = pbv._gui_smoke_run(f)
    assert ran is True
    assert len(issues) == 1
    assert issues[0]["severity"] == "high" and issues[0]["target"] == "python"
    assert "回调" in issues[0]["description"]


def test_gui_smoke_cb_flag_follows_toggle(tmp_path, monkeypatch):
    """tk 程序：开关开 → argv 末尾 'cb'；开关关 → 'nocb'（只构造不触发回调）。"""
    f = tmp_path / "app.py"
    f.write_text("import tkinter\n", encoding="utf-8")
    captured = {}

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def _fake_run(cmd, *a, **k):
        captured["cmd"] = list(cmd)
        return _Proc()

    monkeypatch.setattr(pbv.subprocess, "run", _fake_run)
    monkeypatch.setattr(config, "ENABLE_GUI_CALLBACK_SMOKE", True)
    pbv._gui_smoke_run(f)
    assert captured["cmd"][-1] == "cb"
    monkeypatch.setattr(config, "ENABLE_GUI_CALLBACK_SMOKE", False)
    pbv._gui_smoke_run(f)
    assert captured["cmd"][-1] == "nocb"


# ── 真跑（需 tkinter + 显示，CI 无则 skip）──

@pytest.mark.skipif(not _has_tk(), reason="no tkinter/display")
def test_callback_smoke_catches_real_toplevel_bug(tmp_path):
    app = tmp_path / "app.py"
    app.write_text(
        "import tkinter as tk\n"
        "class Dlg(tk.Toplevel):\n"
        "    def __init__(self, title=None, **kw):\n"
        "        super().__init__(**kw); self.title(title or '')\n"
        "class App(tk.Tk):\n"
        "    def __init__(self):\n"
        "        super().__init__(); tk.Button(self, text='s', command=self.open).pack()\n"
        "    def open(self):\n"
        "        Dlg(self, title='s')\n"
        "if __name__ == '__main__':\n    App().mainloop()\n",
        encoding="utf-8",
    )
    issues, ran = pbv._gui_smoke_run(app)
    assert ran is True
    assert issues and issues[0]["severity"] == "high"
    assert "got multiple values" in issues[0]["description"]


@pytest.mark.skipif(not _has_tk(), reason="no tkinter/display")
def test_callback_smoke_ignores_business_error(tmp_path):
    """回调里的业务/输入态异常（int('') → ValueError）不应被判为结构性崩溃。"""
    app = tmp_path / "app.py"
    app.write_text(
        "import tkinter as tk\n"
        "class App(tk.Tk):\n"
        "    def __init__(self):\n"
        "        super().__init__(); tk.Button(self, text='c', command=self.c).pack()\n"
        "    def c(self):\n"
        "        return int('')\n"
        "if __name__ == '__main__':\n    App().mainloop()\n",
        encoding="utf-8",
    )
    issues, ran = pbv._gui_smoke_run(app)
    assert ran is True and issues == []
