"""Verify Python output: syntax check each .py file via py_compile."""
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from state import PipelineState
from utils.file_writer import write_code_bundle
from utils.parser import parse_code_blocks, extract_fenced_code_blocks
import config
from utils.llm import call_llm

ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "python_build_verification"
LAST_REPORT_PATH = ATTEMPT_DIR / "last_report.json"


def _syntax_check(file_path: Path) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-m", "py_compile", str(file_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode == 0:
        return []
    output = (proc.stderr or proc.stdout).strip()
    line_match = re.search(r"line (\d+)", output)
    line_no = int(line_match.group(1)) if line_match else 1
    return [
        {
            "target": "python",
            "severity": "high",
            "file": str(file_path.name),
            "line": line_no,
            "description": f"Python 语法错误：{output[:300]}",
            "fix_instruction": "修复对应 Python 语法错误。",
            "source": "python_build_verification",
        }
    ]


# ── tkinter 常见运行时错误的静态检测 ──
# 这些 bug 通过 py_compile 不会报错（语法合法），但运行时必崩。

# 匹配 font="..." 形式（字符串而非元组）——多词字体名会被 Tcl 拆开解析导致 TclError。
# 正确写法是 font=("Family Name", size) 元组。
_BAD_FONT_RE = re.compile(
    r'''font\s*=\s*(?:f?["'][^"']*["'])''',
    re.MULTILINE,
)
# 排除：单词字体名如 font="Arial" 或纯数字 font="12" 不会崩（虽然不推荐也不拦）
_SAFE_FONT_RE = re.compile(r'^f?["\'][\w]+["\']$')

# ttk 输入类控件不支持 padding 构造参数，运行时抛 TclError(unknown option "-padding")。
# 这是高频崩溃；在无显示容器里冒烟运行会被跳过，所以这里做静态正则兜底（跨行匹配构造调用）。
# 注意：ttk.Frame / ttk.LabelFrame 是容器，支持 padding，不在拦截之列。
_TTK_PADDING_RE = re.compile(
    r'ttk\.(Entry|Combobox|Spinbox|Scale|Progressbar|Scrollbar)\s*\([^)]*\bpadding\s*=',
    re.DOTALL,
)

# ttk.LabelFrame / ttk.Frame 等不支持 bootstyle 参数，运行时抛 TclError(unknown option "-bootstyle")。
_BAD_BOOTSTYLE_RE = re.compile(
    r'(?:ttk\.(?:LabelFrame|Frame|Panedwindow|Notebook|Separator|Sizegrip|Treeview|Scrollbar)|'
    r'\b(?:LabelFrame|Frame|PanedWindow|Notebook|Separator|Sizegrip|Treeview|Scrollbar))'
    r'\s*\([^)]*\bbootstyle\s*=',
    re.DOTALL | re.IGNORECASE,
)

# ttkbootstrap.Toplevel 首个位置参数是 title 而非 parent；写成 Toplevel(self,title=) 会冲突。
_TOPLEVEL_BAD_SELF_RE = re.compile(
    r'(?:ttk\.)?Toplevel\s*\(\s*self\s*,\s*title\s*=',
    re.DOTALL,
)

# tkinter 符号未 import 却直接使用（如用了 StringVar 但没 import tkinter）
# 检查常用符号是否在 import 语句中被引入
_TKINTER_NEEDED_SYMBOLS = [
    ('tkinter.StringVar', r'\bStringVar\b', 'StringVar'),
    ('tkinter.IntVar', r'\bIntVar\b', 'IntVar'),
    ('tkinter.DoubleVar', r'\bDoubleVar\b', 'DoubleVar'),
    ('tkinter.BooleanVar', r'\bBooleanVar\b', 'BooleanVar'),
    ('tkinter.messagebox', r'\bmessagebox\.', 'messagebox'),
    ('tkinter.filedialog', r'\bfiledialog\.', 'filedialog'),
    ('tkinter.simpledialog', r'\bsimpledialog\.', 'simpledialog'),
]


def _lint_tkinter_issues(file_path: Path) -> list[dict[str, Any]]:
    """检测 tkinter 代码中常见的运行时崩溃模式（语法合法但运行必崩）。"""
    try:
        source = file_path.read_text(encoding="utf-8")
    except Exception:
        return []

    # 不含 tkinter/ttk/customtkinter 的文件跳过
    if not re.search(r"import\s+(?:tkinter|ttkbootstrap|customtkinter)", source):
        return []

    issues: list[dict[str, Any]] = []

    # ── padding 静态检测（不依赖运行时冒烟，容器环境也能拦）──
    for m in _TTK_PADDING_RE.finditer(source):
        widget = m.group(1)
        line_no = source[: m.start()].count("\n") + 1
        issues.append({
            "target": "python",
            "severity": "high",
            "file": str(file_path.name),
            "line": line_no,
            "description": (
                f"ttk.{widget} 不支持 padding 构造参数，运行时会抛 "
                f"TclError(unknown option \"-padding\")。"
            ),
            "fix_instruction": (
                f"去掉 ttk.{widget}(...) 里的 padding= 参数；留白改用布局参数 "
                ".pack(padx=, pady=) / .grid(padx=, pady=)，或把 padding 放到支持它的 "
                "ttk.Frame/ttk.LabelFrame 容器上。"
            ),
            "source": "python_build_verification",
        })

    # ── bootstyle 误用检测 ──
    for m in _BAD_BOOTSTYLE_RE.finditer(source):
        widget = m.group(1)
        line_no = source[: m.start()].count("\n") + 1
        issues.append({
            "target": "python",
            "severity": "high",
            "file": str(file_path.name),
            "line": line_no,
            "description": (
                f"{widget} 不支持 bootstyle 参数，运行时会抛 "
                f"TclError(unknown option \"-bootstyle\")。"
            ),
            "fix_instruction": (
                f"{widget} 不支持 bootstyle。LabelFrame/Frame 的配色由主题自动应用，"
                "不需要手动指定；或改用支持 bootstyle 的 Button/Entry/Combobox 等控件。"
            ),
            "source": "python_build_verification",
        })

    # ── Toplevel(self, title=...) 冲突检测 ──
    for m in _TOPLEVEL_BAD_SELF_RE.finditer(source):
        line_no = source[: m.start()].count("\n") + 1
        issues.append({
            "target": "python",
            "severity": "high",
            "file": str(file_path.name),
            "line": line_no,
            "description": (
                "ttkbootstrap.Toplevel 首个位置参数是 title 而非 parent，"
                "写成 Toplevel(self, title=...) 会导致 TypeError: multiple values。"
            ),
            "fix_instruction": (
                "改为 ttk.Toplevel(title=\"...\")（不加 self），"
                "或使用 master=self 关键字：ttk.Toplevel(master=self, title=\"...\")。"
            ),
            "source": "python_build_verification",
        })

    # ── 未 import 就使用 tkinter 符号检测 ──
    for module_name, usage_re, symbol_name in _TKINTER_NEEDED_SYMBOLS:
        if re.search(usage_re, source) and not re.search(re.escape(module_name), source):
            # 检查是否有 import tkinter 或 from tkinter import ...
            has_tk_import = bool(re.search(r'(?:import\s+tkinter|from\s+tkinter\s+import)', source))
            if module_name.startswith('tkinter.') and not has_tk_import:
                issues.append({
                    "target": "python",
                    "severity": "high",
                    "file": str(file_path.name),
                    "line": 1,
                    "description": (
                        f"代码中使用了 {symbol_name}，但没有 import tkinter。"
                        f"运行时会抛 NameError。"
                    ),
                    "fix_instruction": f"在文件顶部添加 import tkinter 或 from tkinter import {symbol_name}。",
                    "source": "python_build_verification",
                })
                break  # 只报一次

    for i, line in enumerate(source.splitlines(), 1):
        for m in _BAD_FONT_RE.finditer(line):
            font_val = m.group(0).split("=", 1)[1].strip()
            if _SAFE_FONT_RE.match(font_val):
                continue
            # 含空格的字符串 font 值 → 运行时 TclError
            if " " in font_val:
                issues.append({
                    "target": "python",
                    "severity": "high",
                    "file": str(file_path.name),
                    "line": i,
                    "description": (
                        f"font 参数使用了字符串形式 {font_val}，多词字体名会导致 tkinter "
                        "TclError（Tcl 把空格后的词当 size 解析）。"
                    ),
                    "fix_instruction": (
                        "把 font 改成 Python 元组形式，如 font=(\"Microsoft YaHei UI\", 16) "
                        "或 font=(\"PingFang SC\", 12, \"bold\")。绝不能用字符串。"
                    ),
                    "source": "python_build_verification",
                })
    return issues


# ── GUI 无头冒烟运行：真正构造一次界面，通用地抓「语法合法但运行崩」的控件错误 ──
# 比逐个正则检测可靠：任何 widget 构造期的 TclError（unknown option、bad value 等）都能抓到。
# 做法：子进程里 import 主模块前，把 mainloop/各事件循环 monkeypatch 成「构造完即退出」，
# 这样会执行到 if __name__=="__main__" 里建所有控件，但不真正阻塞显示。
# 只在 tkinter 可用且有显示时跑（本机 Windows 有；Linux 容器无 tk 库/无显示 → 静默跳过，
# 退回到语法 + 静态 lint 这两层，不误伤）。
_GUI_SMOKE_HARNESS = textwrap.dedent('''
    import runpy, sys
    # 支持 tkinter 系 + Qt 系（PyQt5/PySide6）。其它（flet/dearpygui/pygame）不在此冒烟。
    _kind = sys.argv[2] if len(sys.argv) > 2 else "tk"
    # argv[3]=="cb" → 构造冒烟通过后，再逐个触发按钮/菜单 command 回调，抓「一点就崩」的回调 bug。
    _cb_enabled = (len(sys.argv) > 3 and sys.argv[3] == "cb")
    _CALLBACKS = []

    if _kind == "qt":
        # Qt：用 offscreen 平台插件，无显示也能构造控件；patch exec 让事件循环立即返回
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            try:
                from PyQt5.QtWidgets import QApplication
            except Exception:
                from PySide6.QtWidgets import QApplication
        except Exception:
            sys.exit(77)  # 无 Qt 库 → 跳过
        try:
            _app = QApplication.instance() or QApplication([])
        except Exception:
            sys.exit(77)  # 连 offscreen 都起不来 → 跳过
        # exec/exec_ patch 成立即返回，让 show() 后不阻塞
        def _stop(*a, **k):
            try: _app.processEvents()
            except Exception: pass
            return 0
        QApplication.exec = _stop
        QApplication.exec_ = _stop
        try:
            import PyQt5.QtWidgets as _w
            _w.QApplication.exec = _stop; _w.QApplication.exec_ = _stop
        except Exception: pass
        try:
            import PySide6.QtWidgets as _w2
            _w2.QApplication.exec = _stop; _w2.QApplication.exec_ = _stop
        except Exception: pass
        _ERR_TYPES = (Exception,)
    else:
        try:
            import tkinter
            from tkinter import TclError
        except Exception:
            sys.exit(77)  # 无 tk → 跳过（视为不可判定，不算失败）
        try:
            _r = tkinter.Tk(); _r.withdraw()
        except Exception:
            sys.exit(77)
        def _noop(*a, **k):
            try:
                _r.update_idletasks()
            except Exception:
                pass
            return None
        tkinter.Misc.mainloop = _noop
        tkinter.Tk.mainloop = _noop
        try:
            import ttkbootstrap
            ttkbootstrap.Window.mainloop = _noop
        except Exception:
            pass
        try:
            import customtkinter
            customtkinter.CTk.mainloop = _noop
        except Exception:
            pass

        # ── 回调捕获：patch 按钮类 __init__ + Misc.configure/config + Menu.add_command，
        #    凡带 command=callable 就收进 _CALLBACKS。按类 patch → 跨多个 Tk 解释器都生效。
        if _cb_enabled:
            def _cap(_cmd):
                if callable(_cmd):
                    _CALLBACKS.append(_cmd)
            def _wrap_init(_orig):
                def __init__(self, *a, **k):
                    _cap(k.get("command"))
                    return _orig(self, *a, **k)
                return __init__
            _btn_classes = []
            try:
                import tkinter.ttk as _ttk
            except Exception:
                _ttk = None
            for _mod, _names in ((tkinter, ("Button","Checkbutton","Radiobutton","Menubutton")),
                                 (_ttk, ("Button","Checkbutton","Radiobutton","Menubutton"))):
                if _mod is None:
                    continue
                for _n in _names:
                    _c = getattr(_mod, _n, None)
                    if isinstance(_c, type):
                        _btn_classes.append(_c)
            try:
                import ttkbootstrap as _tb
                for _n in ("Button","Checkbutton","Radiobutton","Menubutton"):
                    _c = getattr(_tb, _n, None)
                    if isinstance(_c, type):
                        _btn_classes.append(_c)
            except Exception:
                pass
            try:
                import customtkinter as _ctk
                for _n in ("CTkButton","CTkCheckBox","CTkRadioButton","CTkSwitch","CTkSegmentedButton"):
                    _c = getattr(_ctk, _n, None)
                    if isinstance(_c, type):
                        _btn_classes.append(_c)
            except Exception:
                pass
            _seen_cls = set()
            for _c in _btn_classes:
                if id(_c) in _seen_cls:
                    continue
                _seen_cls.add(id(_c))
                try:
                    _c.__init__ = _wrap_init(_c.__init__)
                except Exception:
                    pass
            # configure/config 也可能后设 command；保留查询语义（cnf 为 str 时原样透传）。
            def _wrap_cfg(_orig):
                def configure(self, cnf=None, **k):
                    _cap(k.get("command"))
                    if isinstance(cnf, dict):
                        _cap(cnf.get("command"))
                    return _orig(self, cnf, **k)
                return configure
            try:
                tkinter.Misc.configure = _wrap_cfg(tkinter.Misc.configure)
                tkinter.Misc.config = tkinter.Misc.configure
            except Exception:
                pass
            def _wrap_addcmd(_orig):
                def add_command(self, cnf={}, **k):
                    _cap(k.get("command"))
                    if isinstance(cnf, dict):
                        _cap(cnf.get("command"))
                    return _orig(self, cnf, **k)
                return add_command
            try:
                tkinter.Menu.add_command = _wrap_addcmd(tkinter.Menu.add_command)
            except Exception:
                pass
            # 防阻塞：回调里弹模态对话框会卡死无头进程 → patch 成立即返回固定值。
            try:
                import tkinter.messagebox as _mb
                for _n in ("showinfo","showwarning","showerror"):
                    setattr(_mb, _n, lambda *a, **k: "ok")
                for _n in ("askyesno","askokcancel","askretrycancel"):
                    setattr(_mb, _n, lambda *a, **k: True)
                _mb.askquestion = lambda *a, **k: "yes"
            except Exception:
                pass
            try:
                import tkinter.simpledialog as _sd
                _sd.askstring = lambda *a, **k: None
                _sd.askinteger = lambda *a, **k: None
                _sd.askfloat = lambda *a, **k: None
            except Exception:
                pass
            try:
                import tkinter.filedialog as _fd
                for _n in ("askopenfilename","asksaveasfilename","askdirectory"):
                    setattr(_fd, _n, lambda *a, **k: "")
                _fd.askopenfilenames = lambda *a, **k: ()
            except Exception:
                pass

    try:
        runpy.run_path(sys.argv[1], run_name="__main__")
    except SystemExit:
        pass
    except Exception as e:
        _name = type(e).__name__
        if _name == "TclError":
            sys.stderr.write("GUI_TCLERROR:" + str(e))
            sys.exit(3)
        sys.stderr.write("GUI_RUNTIME:" + _name + ":" + str(e))
        sys.exit(4)

    # ── 回调触发：构造成功后，逐个调用捕获到的 command 回调，抓「构造没事、一点就崩」。
    #    防偽阳性铁律：只把「结构性崩溃」判为问题——TclError（控件选项错）、NameError（未定义名，
    #    100% 必崩）、以及参数绑定型 TypeError（如 Toplevel(self,title=) 的 multiple values /
    #    unexpected keyword / positional argument，调用签名写错）。业务/输入态异常（ValueError、
    #    KeyError、IndexError、NoneType 运算之类，取决于运行时数据）一律忽略，交给功能探针/用户。
    if _kind != "qt" and _cb_enabled and _CALLBACKS:
        import re as _re, traceback as _tbm
        _ARGBIND = _re.compile(
            "got multiple values|unexpected keyword argument|positional argument"
            "|missing [0-9]+ required|takes no arguments|takes [0-9]+ positional"
        )
        def _is_struct(_e):
            _n = type(_e).__name__
            if _n in ("TclError", "NameError"):
                return True
            if _n == "TypeError":
                return bool(_ARGBIND.search(str(_e)))
            return False
        _seen_cb = set()
        for _cb in list(_CALLBACKS):
            if id(_cb) in _seen_cb:
                continue
            _seen_cb.add(id(_cb))
            try:
                _cb()
            except SystemExit:
                pass
            except BaseException as _e:
                if _is_struct(_e):
                    sys.stderr.write("GUI_CALLBACK:" + type(_e).__name__ + ":" + str(_e)[:200])
                    sys.exit(7)
    sys.exit(0)
''')


def _gui_smoke_run(main_file: Path) -> tuple[list[dict[str, Any]], bool]:
    """无头跑一次 GUI 主文件，抓控件构造期的运行时崩溃。
    返回 (issues, ran)：ran=True 表示真的执行了构造；ran=False 表示环境不支持被跳过
    （容器内无 _tkinter/无显示就属此类），调用方据此据实记 skipped 而非谎报 'ran'。"""
    try:
        source = main_file.read_text(encoding="utf-8")
    except Exception:
        return ([], False)
    is_tk = bool(re.search(r"import\s+(?:tkinter|ttkbootstrap|customtkinter)", source))
    is_qt = bool(re.search(r"(?:from|import)\s+(?:PyQt5|PySide6)", source))
    # tkinter 系和 Qt 系都能无头冒烟；pygame/flet/dearpygui 会开真实窗口/无同构停法，跳过
    if "import pygame" in source or not (is_tk or is_qt):
        return ([], False)
    kind = "qt" if is_qt and not is_tk else "tk"

    # tk 系才跑回调冒烟（Qt 信号机制不同，本轮不覆盖）；开关关闭则只做构造冒烟。
    cb_flag = "cb" if (kind == "tk" and getattr(config, "ENABLE_GUI_CALLBACK_SMOKE", True)) else "nocb"
    harness = main_file.parent / "_gui_smoke_harness.py"
    try:
        harness.write_text(_GUI_SMOKE_HARNESS, encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1", QT_QPA_PLATFORM="offscreen")
        proc = subprocess.run(
            [sys.executable, str(harness), str(main_file), kind, cb_flag],
            capture_output=True, text=True, timeout=30, check=False,
            cwd=str(main_file.parent), env=env,
        )
    except subprocess.TimeoutExpired:
        return ([], False)  # 卡住（可能进了真实循环）→ 不下结论，避免误判
    except Exception:
        return ([], False)
    finally:
        harness.unlink(missing_ok=True)

    if proc.returncode == 0:
        return ([], True)   # 真的构造成功
    if proc.returncode == 77:
        return ([], False)  # 环境不支持（无 _tkinter/无显示）→ 跳过，不算已验证
    err = (proc.stderr or "").strip()
    if "GUI_TCLERROR:" in err:
        detail = err.split("GUI_TCLERROR:", 1)[1].strip()[:200]
        return ([{
            "target": "python",
            "severity": "high",
            "file": str(main_file.name),
            "line": 1,
            "description": f"GUI 构造时 tkinter 报错：{detail}",
            "fix_instruction": (
                "该控件不支持这个选项。常见：ttk.Entry/Combobox/Spinbox 不支持 padding；"
                "检查报错里的 option 名，去掉或改用控件支持的选项（间距用 .pack/.grid 的 padx/pady）。"
            ),
            "source": "python_build_verification",
        }], True)
    if "GUI_RUNTIME:" in err:
        detail = err.split("GUI_RUNTIME:", 1)[1].strip()[:200]
        return ([{
            "target": "python",
            "severity": "high",
            "file": str(main_file.name),
            "line": 1,
            "description": f"GUI 启动时运行异常：{detail}",
            "fix_instruction": (
                "修复界面初始化时抛出的异常。常见原因：import 路径错误"
                "（QTextEdit/QPushButton 等控件在 PySide6.QtWidgets 而非 QtGui、"
                "QFont/QColor 在 QtGui 而非 QtWidgets）；"
                "方法签名不匹配（如 ttkbootstrap.Toplevel 首个参数是 title 而非 parent）；"
                "传入参数类型错误。按异常信息中的具体报错修正。"
            ),
            "source": "python_build_verification",
        }], True)
    if "GUI_CALLBACK:" in err:
        detail = err.split("GUI_CALLBACK:", 1)[1].strip()[:200]
        return ([{
            "target": "python",
            "severity": "high",
            "file": str(main_file.name),
            "line": 1,
            "description": f"点击按钮/菜单触发回调时崩溃（构造没问题，一点就崩）：{detail}",
            "fix_instruction": (
                "某个 command 回调里的控件构造/调用签名写错了。最常见：ttkbootstrap 的 "
                "Toplevel/Window 首个位置参数是 title 而非 parent，写成 ttk.Toplevel(self, title=...) "
                "会报 multiple values for argument 'title'——应改为 ttk.Toplevel(master=self, title=...) "
                "或 ttk.Toplevel(title=...)。也可能是回调里调用了不存在的方法/未定义名或给函数传了错误参数。"
                "按报错类型与信息定位到对应回调修正。"
            ),
            "source": "python_build_verification",
        }], True)
    return ([], True)


# ── CLI / plain 应用的运行期冒烟 ──
# CLI 应用没有 GUI，旧实现只做 py_compile（仅编译不执行），import 期崩溃/缺依赖一律漏过 →
# 整类 app_type 零运行时验证就交付。这里用 runpy 以「非 __main__」名字载入入口文件：
# 会执行模块级代码（import、顶层定义、argparse 解析器构造若在模块级），但不进入
# `if __name__=='__main__':` 主体，从而避免 input()/主循环阻塞，同时抓到：
# ImportError(缺/错依赖)、模块级 NameError/AttributeError、顶层语法外的运行期错误。
_CLI_SMOKE_HARNESS = textwrap.dedent('''
    import runpy, sys
    try:
        runpy.run_path(sys.argv[1], run_name="__smoke_import__")
    except SystemExit:
        pass  # 模块级调用了 sys.exit / argparse --help 之类，视为正常
    except ModuleNotFoundError as e:
        sys.stderr.write("CLI_IMPORT:" + str(e)); sys.exit(5)
    except ImportError as e:
        sys.stderr.write("CLI_IMPORT:" + str(e)); sys.exit(5)
    except Exception as e:
        sys.stderr.write("CLI_RUNTIME:" + type(e).__name__ + ":" + str(e)); sys.exit(6)
    sys.exit(0)
''')


def _cli_smoke_run(main_file: Path) -> list[dict[str, Any]]:
    """import-only 跑一次 CLI 入口，抓 import 期 / 模块级运行崩溃。不进入主逻辑，安全不阻塞。"""
    harness = main_file.parent / "_cli_smoke_harness.py"
    try:
        harness.write_text(_CLI_SMOKE_HARNESS, encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1")
        proc = subprocess.run(
            [sys.executable, str(harness), str(main_file)],
            capture_output=True, text=True, timeout=20, check=False,
            cwd=str(main_file.parent), env=env,
        )
    except subprocess.TimeoutExpired:
        return []  # 模块级有阻塞调用 → 不下结论，避免误判
    except Exception:
        return []
    finally:
        harness.unlink(missing_ok=True)

    err = (proc.stderr or "").strip()
    if "CLI_IMPORT:" in err:
        detail = err.split("CLI_IMPORT:", 1)[1].strip()[:200]
        return [{
            "target": "python", "severity": "high",
            "file": str(main_file.name), "line": 1,
            "description": f"CLI 程序导入失败，无法启动：{detail}",
            "fix_instruction": (
                "缺少依赖或导入名写错。把用到的第三方包补进 requirements.txt（用正确的 PyPI 包名），"
                "或修正 import 语句。确保 `python app.py` 不会一启动就 ImportError。"
            ),
            "source": "python_build_verification",
        }]
    if "CLI_RUNTIME:" in err:
        detail = err.split("CLI_RUNTIME:", 1)[1].strip()[:200]
        return [{
            "target": "python", "severity": "medium",
            "file": str(main_file.name), "line": 1,
            "description": f"CLI 程序模块级代码运行异常：{detail}",
            "fix_instruction": "修复模块顶层（import 后、main 之前）会抛出的异常，确保程序能正常加载。",
            "source": "python_build_verification",
        }]
    return []


# ── 功能冒烟探针：让会调外部 API 的程序用真实输入实跑一次核心逻辑 ──
# py_compile/构造冒烟只证明「编译过、界面能构造」，证明不了「功能跑得通」。对会调网络/API 的程序，
# 由确定性脚手架负责 mock GUI + 载入产物模块 + 解析结果（这些 LLM 容易写错，如 spec=None、
# except 引用未 import 的 requests），LLM 只写 probe(mod) 函数体——决定调哪个核心函数、用什么真实输入、
# 怎么判定成功。让真实 API 响应当裁判。只有探针明确 FUNC_FAIL 才返工；其余一律跳过
# （保守，防偽阳性返工死循环——本项目历史最大坑）。
_NETWORK_HINT = re.compile(
    r"\b(?:import\s+requests|from\s+requests|import\s+urllib|from\s+urllib"
    r"|import\s+httpx|import\s+http\.client|import\s+socket|import\s+aiohttp)\b"
)

_PROBER_SYSTEM = textwrap.dedent('''\
    你是 Python 测试工程师。给你一个会调外部 API/网络的程序源码和需求。
    脚手架已替你把产物模块 import 好并作为参数 `mod` 传入（GUI 库已被 mock，无需你处理）。
    你**只需写一个函数体** `def probe(mod):`，用真实输入实际运行它的核心业务逻辑（不是 GUI），判定功能是否真跑得通：
    - 从 mod 取核心函数/类（真正发请求拿数据那个，如 mod.WeatherAPI、mod.fetch_xxx），用**应用目标用户最自然的真实输入**调用——
      中文应用必须用中文输入（城市名「北京」「上海」等），不要只用英文。
    - **绝不 mock 网络**：发真实请求，让真实响应当裁判（环境能联网）。
    - 成功拿到有意义真实数据 → `return ("OK", "")`；拿不到数据/返回错误/空结果（功能不通）→ `return ("FAIL", "简短中文原因")`；
      因缺依赖/网络问题无法判断 → `return ("SKIP", "原因")`。
    - 函数内部自己 try/except；需要的标准库（如 requests）在函数体内 import。
    硬性要求：只输出一个 ```python 代码块，里面**只有** `def probe(mod):` 这一个函数定义，不要任何模块级代码、不要 import 产物、不要建窗口、不要解释。''')


def _build_prober_user(requirement: str, code: str) -> str:
    return f"需求：\n{requirement}\n\n程序源码（多文件已用 ```python:path 标注）：\n{code}"


# 确定性脚手架：注入假 GUI 模块 → 从路径载入产物模块 → 调 LLM 写的 probe(mod) → 按返回值打印 FUNC_*。
# {PROBE_BODY} 处插入 LLM 的 def probe(mod)，{MAIN_FILE} 处插入产物入口路径（repr）。
_PROBE_SCAFFOLD = textwrap.dedent('''\
    import sys, types, importlib.util
    for _name in ("tkinter","tkinter.ttk","tkinter.font","tkinter.messagebox","tkinter.simpledialog",
                  "ttkbootstrap","ttkbootstrap.constants","customtkinter",
                  "PyQt5","PyQt5.QtWidgets","PyQt5.QtCore","PyQt5.QtGui","PySide6","PySide6.QtWidgets"):
        if _name not in sys.modules:
            _m = types.ModuleType(_name)
            class _Any:
                def __init__(self,*a,**k): pass
                def __getattr__(self,n): return _Any()
                def __call__(self,*a,**k): return _Any()
            def _mg(n, _A=_Any):
                if n[:2] == "__" and n[-2:] == "__":
                    raise AttributeError(n)  # dunder（如 __all__/__path__）必须抛，否则 import * 会 for-in 一个类
                return _A
            _m.__getattr__ = _mg
            sys.modules[_name] = _m
    def _load():
        spec = importlib.util.spec_from_file_location("_genapp_probe", {MAIN_FILE})
        if spec is None or spec.loader is None:
            print("FUNC_SKIP:无法定位产物模块"); sys.exit(0)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    {PROBE_BODY}

    if __name__ == "__main__":
        try:
            _mod = _load()
        except Exception as _e:
            print("FUNC_SKIP:载入产物失败 " + type(_e).__name__ + ": " + str(_e)[:120]); sys.exit(0)
        try:
            _r = probe(_mod)
            _status, _reason = (_r if isinstance(_r,(tuple,list)) and len(_r)==2 else ("SKIP","probe 返回值非法"))
            print("FUNC_" + str(_status) + (":" + str(_reason) if _reason else ""))
        except Exception as _e:
            print("FUNC_SKIP:probe 执行异常 " + type(_e).__name__ + ": " + str(_e)[:120])
''')


# __PROBE_RUNNER__
def _functional_probe(main_file: Path, requirement: str, code: str) -> tuple[list[dict[str, Any]], str]:
    """对会调外部 API 的程序，LLM 写探针用真实输入实跑核心逻辑。
    返回 (issues, outcome)。保守原则：只有探针明确 FUNC_FAIL 才返工；其余一律 skipped，绝不拦。"""
    if not getattr(config, "ENABLE_FUNCTIONAL_GATE", True):
        return ([], "disabled")
    if not _NETWORK_HINT.search(code):
        return ([], "skipped")  # 不调网络的程序：构造冒烟已足够，不跑功能探针
    # 1) LLM 生成探针脚本（任何失败 → 跳过，不拦）
    try:
        raw = call_llm(
            config.AGENT_MODELS.get("functional_prober", "huan/claude-sonnet-4-6"),
            _PROBER_SYSTEM,
            _build_prober_user(requirement, code),
            role="functional_prober",
            max_retries=1, temperature=0.1, max_tokens=2048, timeout=120,
        )
    except Exception:
        return ([], "skipped")
    blocks = extract_fenced_code_blocks(raw, language="python") or extract_fenced_code_blocks(raw)
    if not blocks:
        return ([], "skipped")
    # LLM 只写 def probe(mod) 函数体；脚手架负责 mock GUI + 载入模块 + 解析。挑含 def probe 的块。
    probe_body = next((b for b in blocks if re.search(r"def\s+probe\s*\(", b)), blocks[0])
    if "def probe" not in probe_body:
        return ([], "skipped")  # LLM 没按约定写 probe(mod) → 保守跳过
    script = (_PROBE_SCAFFOLD
              .replace("{MAIN_FILE}", repr(str(main_file)))
              .replace("{PROBE_BODY}", probe_body.strip()))
    return _run_probe_script(main_file, script)


def _run_probe_script(main_file: Path, probe_src: str) -> tuple[list[dict[str, Any]], str]:
    """运行探针脚本，解析 FUNC_OK/FUNC_FAIL/FUNC_SKIP。只有 FUNC_FAIL 才产出返工 issue。"""
    probe = main_file.parent / "_functional_probe.py"
    try:
        probe.write_text(probe_src, encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            [sys.executable, str(probe)],
            capture_output=True, text=True, timeout=45, check=False,
            cwd=str(main_file.parent), env=env,
        )
    except subprocess.TimeoutExpired:
        return ([], "skipped")  # 卡住（可能真发了慢请求）→ 不下结论
    except Exception:
        return ([], "skipped")
    finally:
        probe.unlink(missing_ok=True)

    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if "FUNC_FAIL:" in out:
        reason = out.split("FUNC_FAIL:", 1)[1].splitlines()[0].strip()[:200]
        return ([{
            "target": "python", "severity": "high",
            "file": str(main_file.name), "line": 1,
            "description": f"功能冒烟失败：用真实输入实跑核心逻辑没拿到数据——{reason}",
            "fix_instruction": (
                "核心功能实际运行不通（不是编译/界面问题）。常见：调外部 API 的请求参数不完整"
                "（如 geocoding 缺 language=zh 导致中文城市名查无结果）、响应字段名/层级取错、单位换算漏掉。"
                "按报错原因修到「用应用目标语言的真实输入也能拿到数据」。"
            ),
            "source": "python_build_verification",
        }], "failed")
    if "FUNC_OK" in out:
        return ([], "ran")
    return ([], "skipped")  # FUNC_SKIP / 无输出 / 探针自身问题 → 保守跳过，绝不拦


def _pick_entry_file(temp_root: Path) -> Path | None:
    """选运行入口：优先 app.py / main.py / run.py，其次含 `if __name__ == '__main__'` 的文件，
    最后退回字母序首个。避免旧实现 sorted()[0] 把 config.py 之类的辅助模块当入口跑。"""
    py_files = sorted(temp_root.rglob("*.py"))
    if not py_files:
        return None
    by_name = {p.name: p for p in py_files}
    for preferred in ("app.py", "main.py", "run.py", "__main__.py"):
        if preferred in by_name:
            return by_name[preferred]
    for p in py_files:
        try:
            if re.search(r"if\s+__name__\s*==\s*['\"]__main__['\"]", p.read_text(encoding="utf-8")):
                return p
        except Exception:
            continue
    return py_files[0]


def python_build_verification_node(state: PipelineState) -> dict:
    node_name = "python_build_verification"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    python_code = state.get("python_code", "")
    build_issues: list[dict[str, Any]] = []

    if not python_code.strip():
        build_issues.append({
            "target": "python",
            "severity": "high",
            "file": "app.py",
            "line": 1,
            "description": "未生成任何 Python 代码。",
            "fix_instruction": "python_developer 节点未产生有效输出。",
        })
        report = json.dumps(
            {"passed": False, "issues_count": 1, "reports": []},
            ensure_ascii=False, indent=2,
        )
        LAST_REPORT_PATH.write_text(report, encoding="utf-8")
        print(f"[{node_name}] 完成")
        merged = list(state.get("pending_issues", [])) + build_issues
        return {
            "build_report": report,
            "build_issues": build_issues,
            "pending_issues": merged,
            "iteration": state.get("iteration", 0) + 1,
        }

    files = parse_code_blocks(python_code)
    py_files = [p for p in files if p.endswith(".py")]

    checked = 0
    with tempfile.TemporaryDirectory(prefix="pipeline_py_verify_") as temp_dir:
        temp_root = Path(temp_dir)
        write_code_bundle(python_code, temp_root)

        # write_code_bundle 会把路径分隔符归一成正斜杠后交给 pathlib 落盘，
        # 所以这里不能再用反斜杠去拼路径找文件（旧实现在两平台都会 miss，
        # 导致语法检查被静默跳过、最终 passed:true 但 0 文件被检查）。
        # 改为遍历磁盘上真实写出的 .py 文件，确保检查到的就是即将交付的内容。
        for candidate in sorted(temp_root.rglob("*.py")):
            checked += 1
            build_issues.extend(_syntax_check(candidate))
            # 语法合法但运行时会崩的模式（如 tkinter font 字符串）也要拦
            build_issues.extend(_lint_tkinter_issues(candidate))

        # 冒烟运行入口文件：GUI 走无头构造冒烟，CLI/plain 走 import-only 冒烟。
        # 仅在语法/静态检查都没报问题时跑，避免对已知坏代码重复折腾。
        smoke_outcome = "skipped"
        func_outcome = "skipped"
        if not build_issues:
            main_file = _pick_entry_file(temp_root)
            if main_file and main_file.exists():
                src = ""
                try:
                    src = main_file.read_text(encoding="utf-8")
                except Exception:
                    src = ""
                is_gui = bool(re.search(
                    r"import\s+(?:tkinter|ttkbootstrap|customtkinter)|(?:from|import)\s+(?:PyQt5|PySide6)",
                    src,
                ))
                if is_gui:
                    smoke_issues, gui_ran = _gui_smoke_run(main_file)
                    build_issues.extend(smoke_issues)
                    if smoke_issues:
                        smoke_outcome = "failed"
                    elif gui_ran:
                        smoke_outcome = "ran"
                    else:
                        # 容器内无 _tkinter/无显示 → 构造冒烟被跳过，据实记录，不谎报 ran
                        smoke_outcome = "skipped"
                else:
                    # CLI / plain（也兜底 pygame/flet/dearpygui：至少验证 import 能过）
                    smoke_issues = _cli_smoke_run(main_file)
                    build_issues.extend(smoke_issues)
                    smoke_outcome = "failed" if smoke_issues else "ran"

                # 功能冒烟探针：构造/import 冒烟都通过后，对会调外部 API 的程序用真实输入实跑核心
                # 逻辑（让真实响应当裁判）。只有探针明确 FUNC_FAIL 才追加 high issue 触发返工。
                func_outcome = "skipped"
                if not build_issues:
                    func_issues, func_outcome = _functional_probe(
                        main_file, state.get("user_input", ""), python_code,
                    )
                    build_issues.extend(func_issues)

    # 解析出了 .py 声明却一个都没真正写到盘上（路径异常/解析错位），
    # 视为验证未通过而非默默放行，避免坏产物伪装成合格品。
    if py_files and checked == 0:
        build_issues.append({
            "target": "python",
            "severity": "high",
            "file": "app.py",
            "line": 1,
            "description": f"解析到 {len(py_files)} 个 .py 声明，但没有任何文件被实际写出并语法校验。",
            "fix_instruction": "检查 python_developer 输出的代码块路径是否合法、是否真的包含 Python 文件。",
            "source": "python_build_verification",
        })

    passed = not build_issues
    report = json.dumps(
        {
            "passed": passed,
            "issues_count": len(build_issues),
            "smoke": smoke_outcome,
            "functional": func_outcome,
            "reports": [{"target": "python", "files_checked": checked}],
        },
        ensure_ascii=False,
        indent=2,
    )
    LAST_REPORT_PATH.write_text(report, encoding="utf-8")
    merged = list(state.get("pending_issues", [])) + build_issues
    print(f"[{node_name}] 完成")
    return {
        "build_report": report,
        "build_issues": build_issues,
        "pending_issues": merged,
        "iteration": state.get("iteration", 0) + 1,
    }
