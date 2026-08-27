"""确定性代码质量修复：对生成的代码做机械化、可重现的修正。

只处理"纯机械替换、零歧义"的问题——这类问题用后处理比靠 prompt 概率约束可靠。
当前覆盖：
- Python 3.12 弃用的 datetime.utcnow()
- requirements.txt 里 passlib 缺 bcrypt 版本锁（passlib 1.7.4 驱动不了 bcrypt≥4.1）
"""
import re

__all__ = ["fix_python_source", "fix_code_files", "fix_requirements", "ensure_gui_requirements", "fix_url_html_entities"]

# 带括号的调用：datetime.utcnow() -> datetime.now(timezone.utc)
_UTCNOW_CALL = re.compile(r"\bdatetime\.utcnow\(\)")# 无括号的可调用引用（SQLAlchemy default=/onupdate=）：datetime.utcnow -> lambda: datetime.now(timezone.utc)
# 用负向先行断言排除已被上一步处理过的调用形态。
_UTCNOW_REF = re.compile(r"\bdatetime\.utcnow\b(?!\()")
_DATETIME_IMPORT = re.compile(r"^(from\s+datetime\s+import\s+)([^\n]+)$", re.MULTILINE)


def _ensure_timezone_import(content: str) -> str:
    """确保 `timezone` 已从 datetime 导入；仅在代码真的用到 timezone.utc 时才补。"""
    if "timezone.utc" not in content:
        return content
    if re.search(r"from\s+datetime\s+import\s+[^\n]*\btimezone\b", content):
        return content

    def _add(match: re.Match) -> str:
        names = [n.strip() for n in match.group(2).split(",") if n.strip()]
        if "timezone" not in names:
            names.append("timezone")
        return match.group(1) + ", ".join(names)

    new_content, count = _DATETIME_IMPORT.subn(_add, content, count=1)
    if count:
        return new_content
    # 没有现成的 from datetime import 行，补一行（放在文件首个 import 之前更安全：直接置顶）
    return "from datetime import timezone\n" + content


def fix_python_source(content: str) -> str:
    """把 Python 源码里弃用的 datetime.utcnow() 替换为时区感知写法，
    修正 ttkbootstrap 控件命名分歧，消除硬编码的弱 JWT 密钥，
    把 tkinter 的字符串 font 参数修成元组（多词字体名字符串会运行时崩溃），
    并还原 URL 里被误解码的 HTML 实体（如 &current→¤，会让 API 请求参数损坏）。"""
    fixed = content
    if "datetime.utcnow" in fixed:
        fixed = _UTCNOW_CALL.sub("datetime.now(timezone.utc)", fixed)
        fixed = _UTCNOW_REF.sub("lambda: datetime.now(timezone.utc)", fixed)
        fixed = _ensure_timezone_import(fixed)
    fixed = fix_ttkbootstrap_widgets(fixed)
    fixed = fix_jwt_secret(fixed)
    fixed = fix_tkinter_font(fixed)
    fixed = fix_tkinter_widget_options(fixed)
    fixed = fix_url_html_entities(fixed)
    return fixed


# ── tkinter font 字符串 → 元组 ───────────────────────────────
# LLM 常写 font="PingFang SC" 或 font="Microsoft YaHei UI 16"。Tcl 把多词字体名按空格
# 拆解（family + size + style），"PingFang SC" → family=PingFang, size=SC → TclError
# "expected integer but got SC"。py_compile 查不出（语法合法）。把这类字符串 font 值
# 机械化转成 Python 元组 font=("PingFang SC", 16)（幂等）。仅处理 tkinter 相关文件。
_TKINTER_IMPORT = re.compile(r"import\s+(?:tkinter|ttkbootstrap|customtkinter)")
# 捕获 font = "....." （含可选 f 前缀；元组形式 font=( 不会被匹配，因为下一字符不是引号）
_FONT_STR = re.compile(r"""font\s*=\s*f?(['"])(?P<val>[^'"]*)\1""")
# 末尾 style 关键字（tkinter 字体支持的修饰）
_FONT_STYLES = {"bold", "italic", "underline", "overstrike", "normal", "roman"}
# macOS 专有字体 → Windows 上存在的等价字体（含中文字形优先）。Windows 上不存在的
# 字体即便写成元组也会回退成丑默认字体，故顺手换成跨平台安全字体。键用小写匹配。
_MAC_FONT_REMAP = {
    "pingfang sc": "Microsoft YaHei UI",
    "pingfang": "Microsoft YaHei UI",
    "hiragino sans gb": "Microsoft YaHei UI",
    "stheiti": "Microsoft YaHei UI",
    "heiti sc": "Microsoft YaHei UI",
    "san francisco": "Segoe UI",
    "sf pro": "Segoe UI",
    "helvetica neue": "Segoe UI",
    "helvetica": "Segoe UI",
    "menlo": "Consolas",
    "monaco": "Consolas",
}


def _safe_font_family(family: str) -> str:
    """把 macOS 专有字体族名换成 Windows 安全等价物；其余原样返回。"""
    return _MAC_FONT_REMAP.get(family.strip().lower(), family)


def fix_tkinter_font(content: str) -> str:
    """把 tkinter 代码里字符串形式的 font 参数改成元组，并把 mac 专有字体换成 Windows 安全字体（幂等）。"""
    if not _TKINTER_IMPORT.search(content):
        return content

    def _repl(m: re.Match) -> str:
        val = m.group("val").strip()
        if not val:
            return m.group(0)
        tokens = val.split()
        # 单 token 且非纯数字（如 "Arial"）：合法字体名，仅做 mac→win 字体名归一
        if len(tokens) == 1 and not tokens[0].isdigit():
            safe = _safe_font_family(tokens[0])
            return m.group(0) if safe == tokens[0] else f'font="{safe}"'
        # 从尾部剥离 size（整数）与 style 关键字，剩下的拼回字体族名
        size = None
        styles: list[str] = []
        while tokens:
            tail = tokens[-1]
            if tail.isdigit() and size is None:
                size = int(tail); tokens.pop()
            elif tail.lower() in _FONT_STYLES:
                styles.insert(0, tail.lower()); tokens.pop()
            else:
                break
        family = _safe_font_family(" ".join(tokens).strip())
        if not family:
            return m.group(0)  # 解析不出族名，不强改
        parts = [f'"{family}"']
        parts.append(str(size if size is not None else 12))  # 缺字号给默认 12
        parts.extend(f'"{s}"' for s in styles)
        return f'font=({", ".join(parts)})'

    fixed = _FONT_STR.sub(_repl, content)
    # 元组形式里的 mac 字体也要换：font=("PingFang SC", 16) → font=("Microsoft YaHei UI", 16)
    fixed = _fix_tuple_font_family(fixed)
    return fixed


# 元组首元素是字符串字体族：font=("PingFang SC", 16) / ("Menlo", 11, "bold")
_FONT_TUPLE = re.compile(r"""font\s*=\s*\(\s*(['"])(?P<family>[^'"]+)\1""")


def _fix_tuple_font_family(content: str) -> str:
    def _repl(m: re.Match) -> str:
        safe = _safe_font_family(m.group("family"))
        if safe == m.group("family"):
            return m.group(0)
        q = m.group(1)
        return f"font=({q}{safe}{q}"
    return _FONT_TUPLE.sub(_repl, content)


# ── ttk 控件不支持的选项 → 删掉，避免运行时 TclError ──────────────
# ttk.Entry/Combobox/Spinbox/Scale/Progressbar/Scrollbar/Separator/Sizegrip/Panedwindow
# 不接受 `padding` 选项，给了会运行时崩 `unknown option "-padding"`（py_compile 查不出）。
# padding 是控件几何属性，本应放到 .pack()/.grid()（用 padx/pady）或写进 Style。
# 这里机械化删掉这些控件构造里的 padding 关键字（幂等、保守：只删已知会崩的组合）。
_PADDING_REJECTING_WIDGETS = (
    "Entry", "Combobox", "Spinbox", "Scale", "Progressbar",
    "Scrollbar", "Separator", "Sizegrip", "Panedwindow", "PanedWindow",
)
# 匹配 <任意前缀>.<Widget>(  ，捕获到左括号，后面用括号配平扫描参数区
_WIDGET_CALL = re.compile(
    r"\b(?:\w+\.)?(?P<w>" + "|".join(_PADDING_REJECTING_WIDGETS) + r")\s*\("
)
# 在一段参数文本里匹配 padding=<值> （值可为数字/字符串/元组/变量），含其后逗号
_PADDING_KW = re.compile(
    r""",?\s*padding\s*=\s*(?:\([^()]*\)|\[[^\]]*\]|["'][^"']*["']|[\w.]+)""")


def fix_tkinter_widget_options(content: str) -> str:
    """删掉 ttk 输入类控件构造里不被支持的 padding 选项（防 unknown option TclError）。"""
    if not _TKINTER_IMPORT.search(content):
        return content

    out: list[str] = []
    pos = 0
    for m in _WIDGET_CALL.finditer(content):
        # 定位本次调用参数区的配平右括号
        start = m.end()  # 紧跟左括号之后
        depth = 1
        i = start
        while i < len(content) and depth > 0:
            c = content[i]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            i += 1
        if depth != 0:
            continue  # 括号不配平（截断等），跳过不动
        args = content[start:i - 1]
        if "padding" not in args:
            continue
        new_args = _PADDING_KW.sub("", args)
        # 清理可能残留的「(,」或「, )」边角
        new_args = re.sub(r"\(\s*,", "(", "(" + new_args + ")")[1:-1]
        new_args = new_args.strip().lstrip(",").strip()
        out.append(content[pos:start])
        out.append(new_args)
        out.append(")")
        pos = i
    out.append(content[pos:])
    return "".join(out)


# ── 硬编码弱 JWT 密钥防线 ─────────────────────────────────────
# LLM 常写 `os.getenv("JWT_SECRET", "dev-secret-change-me")` —— 固定回退密钥可被任何人
# 用来伪造合法 token。py_compile 查不出（语法合法）。把回退值换成进程级随机密钥：
# 读不到 env 就现场 token_urlsafe(32)（开发可用、重启即变、绝不可预测）。机械化、幂等。
_JWT_FALLBACK = re.compile(
    r"""os\.getenv\(\s*(['"])(JWT_SECRET|SECRET_KEY|JWT_SECRET_KEY)\1\s*,\s*(['"])(?P<default>[^'"]*)\3\s*\)"""
)
_RANDOM_FALLBACK = "secrets.token_urlsafe(32)"


def fix_jwt_secret(content: str) -> str:
    """把 os.getenv('JWT_SECRET', '<硬编码默认>') 的固定默认值换成进程级随机密钥（幂等）。"""
    if not _JWT_FALLBACK.search(content):
        return content

    def _repl(m: re.Match) -> str:
        return f'os.getenv({m.group(1)}{m.group(2)}{m.group(1)}) or {_RANDOM_FALLBACK}'

    fixed = _JWT_FALLBACK.sub(_repl, content)
    if _RANDOM_FALLBACK in fixed:
        fixed = _ensure_import(fixed, "secrets")
        fixed = _ensure_import(fixed, "os")
    return fixed


def _ensure_import(content: str, module: str) -> str:
    """确保顶部有 `import <module>`（已存在任意形式的导入则不动）。"""
    if re.search(rf"^\s*import\s+{re.escape(module)}\b", content, re.MULTILINE):
        return content
    return f"import {module}\n" + content


# ttkbootstrap 只暴露 tkinter.ttk 控件的「规范名」，不带 CamelCase 别名。
# 标准库 tkinter.ttk 里 PanedWindow 是 Panedwindow 的别名（两者都能用），但
# ttkbootstrap 只有 Panedwindow → 写 ttk.PanedWindow 会运行时 AttributeError，
# py_compile 查不出（语法合法）。仅在文件确实 import 了 ttkbootstrap 时才改，
# 否则会误伤标准库 tkinter 代码（那里 PanedWindow 合法）。
_TTKBOOTSTRAP_IMPORT = re.compile(
    r"^\s*(?:import\s+ttkbootstrap(?:\s+as\s+(?P<alias>\w+))?|from\s+ttkbootstrap\s+import)",
    re.MULTILINE,
)
# tkinter.ttk CamelCase 别名 → ttkbootstrap 规范名（仅 PanedWindow 分歧，其余控件名一致）
_TTKBOOTSTRAP_WIDGET_RENAMES = {"PanedWindow": "Panedwindow"}


def fix_ttkbootstrap_widgets(content: str) -> str:
    """文件导入 ttkbootstrap 时，把 <alias>.PanedWindow 改成 <alias>.Panedwindow（幂等）。"""
    m = _TTKBOOTSTRAP_IMPORT.search(content)
    if not m:
        return content
    alias = m.group("alias") or "ttkbootstrap"
    fixed = content
    for wrong, right in _TTKBOOTSTRAP_WIDGET_RENAMES.items():
        fixed = re.sub(rf"\b{re.escape(alias)}\.{wrong}\b", f"{alias}.{right}", fixed)
    return fix_ttkbootstrap_toplevel(fixed, alias)


# ── ttkbootstrap Toplevel/Window 第一个位置参数是 title，不是 parent ──────────
# tkinter 里 Toplevel(parent) 合法，但 ttkbootstrap.Toplevel.__init__(self, title=..., **kw)
# 第一个位置参数是 title。写 `ttk.Toplevel(self, title="设置")` → self 落到 title 形参，又有
# title= 关键字 → 运行时 TypeError: got multiple values for argument 'title'。py_compile 查不出。
# 修法：仅当显式带了 title= 关键字时，删掉那个多余的位置 parent 实参（如 self/root/master/self.root）。
# 保守：只动 <alias>.Toplevel( / <alias>.Window( 且首参是常见 parent 名、紧跟 title= 的情况，幂等。
_TTKB_TOPLEVEL_PARENT = re.compile(
    r"\b(Toplevel|Window)\(\s*(?:self|root|master|parent|self\.root|self\.master)\s*,"
    r"(?=\s*title\s*=)"
)


def fix_ttkbootstrap_toplevel(content: str, alias: str) -> str:
    """删掉 ttkbootstrap Toplevel/Window 构造里多余的位置 parent 实参（与 title= 关键字冲突）。幂等。"""
    return re.sub(
        rf"\b{re.escape(alias)}\.(Toplevel|Window)\(\s*"
        r"(?:self|root|master|parent|self\.root|self\.master)\s*,(?=\s*title\s*=)",
        rf"{alias}.\1(",
        content,
    )


# ── URL 里被误解码的 HTML 实体还原 ────────────────────────────
# 现象：LLM（尤以 glm 系）把 URL 里的 `&current_weather` 当成 HTML 实体写，吐出 `¤t_weather`
# （`&curren` 是少数无需分号即被解码的遗留实体 → ¤ U+00A4）。py_compile 查不出（字符串合法），
# 但运行时请求参数名损坏 → API 返回缺字段 → KeyError 被宽 except 误报成"网络错误"，功能全废。
# html.entities 里这类「无分号、解码成单个非 ASCII 字符」的实体共 90+ 个（×=&times、®=&reg、
# ¢=&cent、§=&sect、¶=&para、©=&copy…），都可能吃掉 URL 参数名首字母。
# 反查表：解码字符 → 原始 `&name`（还原后即恢复 `&name+剩余字母`，与原文一致）。
import html.entities as _he  # noqa: E402

_ENTITY_RESTORE = {
    v: "&" + k
    for k, v in _he.html5.items()
    if not k.endswith(";") and len(v) == 1 and ord(v) > 127 and k.isalpha()
}
# 锚定 URL：scheme://… 直到空白/引号/反引号/闭合括号。URL 按 RFC 是 ASCII，
# 内部出现上述符号几乎必为损坏，故仅在 URL 片段内还原，绝不误伤源码里合法的 °/©/×/µ。
_URL_SPAN = re.compile(r"""[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s'"`)\]]+""")
_BAD_CHARS = "".join(re.escape(c) for c in _ENTITY_RESTORE)
_BAD_IN_URL = re.compile(f"[{_BAD_CHARS}]") if _BAD_CHARS else None


def fix_url_html_entities(content: str) -> str:
    """还原 URL 字符串里被误解码的 HTML 实体（如 ¤t_weather→&current_weather）。幂等、URL 限定。"""
    if _BAD_IN_URL is None or not _URL_SPAN.search(content):
        return content

    def _restore_span(m: re.Match) -> str:
        return _BAD_IN_URL.sub(lambda c: _ENTITY_RESTORE[c.group(0)], m.group(0))

    return _URL_SPAN.sub(_restore_span, content)


def fix_code_files(files: dict[str, str]) -> dict[str, str]:
    """对文件字典应用确定性质量修复，返回新字典。"""
    out: dict[str, str] = {}
    for path, body in files.items():
        if path.endswith(".py"):
            out[path] = fix_python_source(body)
        elif path.endswith("requirements.txt"):
            out[path] = fix_requirements(body)
        else:
            out[path] = body
    return out


# passlib[bcrypt]==1.7.4 无法驱动 bcrypt≥4.1（后端探测喂超 72 字节口令，新版 bcrypt 抛 ValueError）。
# 只要 requirements 里出现 passlib，就确保有一行把 bcrypt 钉到兼容版本，否则注册接口 500。
_PASSLIB_LINE = re.compile(r"^\s*passlib\b", re.MULTILINE | re.IGNORECASE)
_BCRYPT_PINNED = re.compile(r"^\s*bcrypt\s*==", re.MULTILINE | re.IGNORECASE)
_BCRYPT_ANY = re.compile(r"^\s*bcrypt\b[^\n]*$", re.MULTILINE | re.IGNORECASE)
_BCRYPT_PIN = "bcrypt==4.0.1"


def fix_requirements(content: str) -> str:
    """若依赖里有 passlib 但 bcrypt 未锁版本，补/改成兼容的 bcrypt==4.0.1（幂等）。"""
    if not _PASSLIB_LINE.search(content):
        return content
    if _BCRYPT_PINNED.search(content):
        return content
    # 有未钉版本的 bcrypt 行 → 就地改成钉死版本
    if _BCRYPT_ANY.search(content):
        return _BCRYPT_ANY.sub(_BCRYPT_PIN, content, count=1)
    # 完全没有 bcrypt 行 → 追加一行
    sep = "" if content.endswith("\n") or not content else "\n"
    return content + sep + _BCRYPT_PIN + "\n"


# ── Python GUI 第三方库依赖防线 ──────────────────────────────
# python_ui_designer 可能选用 ttkbootstrap / customtkinter，但 LLM 不一定把依赖写进
# requirements.txt（py_compile 也查不出 import 缺失 → 用户装不上库、双击 start.bat 跑不起来）。
# 从实际 import 探测，缺则补 pin 版本（幂等）。标准库 tkinter/ttk 不需要任何依赖。
_GUI_IMPORT_TO_PIN = {
    "ttkbootstrap": "ttkbootstrap>=1.10.1",
    "customtkinter": "customtkinter>=5.2.0",
    "PyQt5": "PyQt5>=5.15",
    "PySide6": "PySide6>=6.5",
    "flet": "flet>=0.21",
    "dearpygui": "dearpygui>=1.11",
    "pygame": "pygame>=2.5.0",
}


def _imports_module(py_source: str, module: str) -> bool:
    """探测源码是否真的 import 了某模块（import X / from X import ...，允许行首缩进）。"""
    pattern = re.compile(rf"^\s*(?:import\s+{re.escape(module)}\b|from\s+{re.escape(module)}\b)", re.MULTILINE)
    return bool(pattern.search(py_source))


def ensure_gui_requirements(files: dict[str, str]) -> dict[str, str]:
    """根据 .py 文件的实际 import，确保 GUI 第三方库被写进 requirements.txt（幂等）。

    入参/返回都是 {相对路径: 内容} 字典。只增不删：已 pin 的库不动，缺的才补。
    """
    py_sources = [body for path, body in files.items() if path.endswith(".py")]
    if not py_sources:
        return files
    all_py = "\n".join(py_sources)

    needed: list[str] = []
    for module, pin in _GUI_IMPORT_TO_PIN.items():
        if _imports_module(all_py, module):
            needed.append((module, pin))
    if not needed:
        return files

    out = dict(files)
    req_path = next((p for p in out if p.endswith("requirements.txt")), "requirements.txt")
    req_body = out.get(req_path, "")
    for module, pin in needed:
        # 已经有该库的任意一行（含或不含版本）就跳过，避免重复
        if re.search(rf"^\s*{re.escape(module)}\b", req_body, re.MULTILINE):
            continue
        sep = "" if not req_body or req_body.endswith("\n") else "\n"
        req_body = req_body + sep + pin + "\n"
    out[req_path] = req_body
    return out
