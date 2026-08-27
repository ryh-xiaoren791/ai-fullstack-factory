"""code_quality 修复器回归测试：锁定第九次会话的 datetime.utcnow() 修复行为。"""
import ast

from utils.code_quality import fix_python_source, fix_code_files, fix_requirements


def _compiles(src: str) -> bool:
    try:
        ast.parse(src)
        return True
    except SyntaxError:
        return False


def test_utcnow_call_replaced():
    src = "from datetime import datetime, timedelta\nx = datetime.utcnow() + timedelta(minutes=60)\n"
    out = fix_python_source(src)
    assert "utcnow" not in out
    assert "datetime.now(timezone.utc)" in out
    assert "timezone" in out
    assert _compiles(out)


def test_sqlalchemy_default_ref_wrapped_in_lambda():
    """default=datetime.utcnow（无括号）必须包成 lambda，否则语义变成建表时刻固定值。"""
    src = (
        "from datetime import datetime\n"
        "from sqlalchemy import Column, DateTime\n"
        "created = Column(DateTime, default=datetime.utcnow)\n"
        "updated = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)\n"
    )
    out = fix_python_source(src)
    assert "utcnow" not in out
    assert out.count("lambda: datetime.now(timezone.utc)") == 3
    assert _compiles(out)


def test_timezone_import_added_only_when_needed():
    # 不含 utcnow 的代码不应被改动
    clean = "from datetime import datetime\nx = datetime(2020, 1, 1)\n"
    assert fix_python_source(clean) == clean


def test_idempotent():
    src = "from datetime import datetime\na = datetime.utcnow()\nb = datetime.utcnow\n"
    once = fix_python_source(src)
    assert fix_python_source(once) == once


def test_fix_code_files_only_touches_py():
    files = {
        "backend/app/models.py": "from datetime import datetime\nx = datetime.utcnow()\n",
        "backend/requirements.txt": "fastapi\nuvicorn\n",
        "frontend/src/api.ts": "const t = 'datetime.utcnow()'\n",
    }
    out = fix_code_files(files)
    assert "utcnow" not in out["backend/app/models.py"]
    assert out["backend/requirements.txt"] == files["backend/requirements.txt"]
    # 非 .py 文件即使字符串里有 utcnow 也不动
    assert out["frontend/src/api.ts"] == files["frontend/src/api.ts"]


def test_bcrypt_pinned_when_passlib_present_and_bcrypt_missing():
    """有 passlib 但无 bcrypt 行 → 追加 bcrypt==4.0.1（否则装到 bcrypt 5.x，注册 500）。"""
    req = "fastapi==0.111.0\npasslib[bcrypt]==1.7.4\npython-jose[cryptography]==3.3.0\n"
    out = fix_requirements(req)
    assert "bcrypt==4.0.1" in out
    assert out.count("bcrypt==4.0.1") == 1


def test_bcrypt_unpinned_line_gets_pinned():
    """已有未锁版本的 bcrypt 行 → 就地改成 bcrypt==4.0.1。"""
    req = "passlib[bcrypt]==1.7.4\nbcrypt\n"
    out = fix_requirements(req)
    assert "bcrypt==4.0.1" in out
    assert "\nbcrypt\n" not in out


def test_bcrypt_already_pinned_untouched():
    req = "passlib[bcrypt]==1.7.4\nbcrypt==4.0.1\n"
    assert fix_requirements(req) == req


def test_requirements_without_passlib_untouched():
    """没有 passlib 的项目不该被塞 bcrypt。"""
    req = "fastapi==0.111.0\nuvicorn[standard]==0.29.0\n"
    assert fix_requirements(req) == req


def test_fix_requirements_idempotent():
    req = "passlib[bcrypt]==1.7.4\n"
    once = fix_requirements(req)
    assert fix_requirements(once) == once
    assert once.count("bcrypt==4.0.1") == 1


def test_fix_code_files_pins_bcrypt_in_requirements():
    files = {"backend/requirements.txt": "passlib[bcrypt]==1.7.4\n"}
    out = fix_code_files(files)
    assert "bcrypt==4.0.1" in out["backend/requirements.txt"]


# ───────────── A2 硬编码弱 JWT 密钥 ─────────────

def test_fix_jwt_secret_removes_weak_default():
    from utils.code_quality import fix_jwt_secret
    src = 'import os\nJWT_SECRET = os.getenv("JWT_SECRET", "dev-secret-change-me")\n'
    out = fix_jwt_secret(src)
    assert "dev-secret-change-me" not in out
    assert "secrets.token_urlsafe(32)" in out
    assert _compiles(out)


def test_fix_jwt_secret_adds_secrets_import():
    from utils.code_quality import fix_jwt_secret
    src = 'JWT_SECRET = os.getenv("SECRET_KEY", "x")\n'
    out = fix_jwt_secret(src)
    assert "import secrets" in out
    assert "import os" in out


def test_fix_jwt_secret_idempotent():
    from utils.code_quality import fix_jwt_secret
    src = 'import os\nimport secrets\nJWT_SECRET = os.getenv("JWT_SECRET", "weak")\n'
    once = fix_jwt_secret(src)
    assert fix_jwt_secret(once) == once


def test_fix_jwt_secret_no_false_positive_on_env_only():
    """只读 env、没有硬编码默认值时不动。"""
    from utils.code_quality import fix_jwt_secret
    src = 'import os\nx = os.getenv("JWT_SECRET")\n'
    assert fix_jwt_secret(src) == src


def test_fix_python_source_applies_jwt_fix():
    """走主入口 fix_python_source 时也修弱密钥（确保挂在管道出口生效）。"""
    src = 'import os\nKEY = os.getenv("JWT_SECRET", "dev-secret-change-me")\n'
    out = fix_python_source(src)
    assert "dev-secret-change-me" not in out
    assert _compiles(out)


# ── tkinter font 修复（用户实测：font="PingFang SC" → TclError）──

_TK = "import tkinter as tk\n"


def test_tkinter_string_font_becomes_tuple():
    """多词字体字符串会触发运行时 TclError，必须改成元组。"""
    out = fix_python_source(_TK + 'l = tk.Label(root, font="PingFang SC")\n')
    assert 'font="PingFang SC"' not in out
    assert "font=(" in out
    assert _compiles(out)


def test_tkinter_font_with_size_and_style():
    out = fix_python_source(_TK + 'tk.Label(f, font="Segoe UI 11 bold")\n')
    assert 'font=("Segoe UI", 11, "bold")' in out


def test_tkinter_mac_font_remapped_in_tuple():
    """元组里的 mac 专有字体也换成 Windows 安全字体。"""
    out = fix_python_source(_TK + 'tk.Label(f, font=("PingFang SC", 16))\n')
    assert "PingFang SC" not in out
    assert "Microsoft YaHei UI" in out


def test_tkinter_safe_font_untouched():
    """合法单词字体 / 已是安全元组：不改。"""
    assert fix_python_source(_TK + 'tk.Label(f, font="Arial")\n').count('font="Arial"') == 1
    src = _TK + 'tk.Label(f, font=("Segoe UI", 11))\n'
    assert fix_python_source(src) == src


def test_tkinter_font_fix_idempotent():
    src = _TK + 'tk.Label(f, font="PingFang SC 16 bold")\n'
    once = fix_python_source(src)
    assert fix_python_source(once) == once


def test_font_fix_skips_non_tkinter_files():
    """非 tkinter 文件里的 font= 字符串不动（避免误伤）。"""
    src = 'cfg = dict(font="PingFang SC")\n'
    assert fix_python_source(src) == src


# ── ttk 控件不支持的 padding 选项（用户实测：ttk.Entry(padding=) → TclError）──

_TKK = "import tkinter as tk\nfrom tkinter import ttk\n"


def test_entry_padding_removed():
    out = fix_python_source(_TKK + 'e = ttk.Entry(root, padding=8)\n')
    assert "padding" not in out
    assert "ttk.Entry(root)" in out
    assert _compiles(out)


def test_entry_padding_removed_keeps_other_kwargs():
    out = fix_python_source(_TKK + 'e = ttk.Entry(root, padding=8, width=20)\n')
    assert "padding" not in out
    assert "width=20" in out
    assert _compiles(out)


def test_combobox_padding_removed():
    out = fix_python_source(_TKK + 'c = ttk.Combobox(f, values=opts, padding=(4, 2))\n')
    assert "padding" not in out
    assert "values=opts" in out
    assert _compiles(out)


def test_frame_padding_kept():
    """Frame 支持 padding，不能误删。"""
    src = _TKK + 'fr = ttk.Frame(root, padding=10)\n'
    out = fix_python_source(src)
    assert "padding=10" in out


def test_widget_padding_fix_idempotent():
    src = _TKK + 'e = ttk.Entry(root, padding=8, width=20)\n'
    once = fix_python_source(src)
    assert fix_python_source(once) == once

