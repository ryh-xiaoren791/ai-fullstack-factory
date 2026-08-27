"""file_writer 回归测试：锁定「产物文件必须建成真实嵌套目录树」的行为。

历史 bug（第十一次会话定位）：file_writer 曾把路径里的 "/" 换成 "\\"，本意是 Windows 路径，
但后端在 Linux Docker 容器里运行时 "\\" 是合法文件名字符——结果 backend/app/main.py 被压成
一个名为 "backend\\app\\main.py" 的平铺文件，产物根本没有 backend/ 目录，start.bat 的
`pushd backend` 失败、后端起不来，前端注册报 fetch failed。此测试确保不再回退。
"""
from utils.file_writer import write_code_bundle


_BUNDLE = """```python:backend/app/main.py
print("main")
```
```python:backend/app/routes/auth.py
print("auth")
```
```typescript:frontend/src/services/api.ts
export const x = 1
```
"""


def test_files_written_as_nested_tree(tmp_path):
    written = write_code_bundle(_BUNDLE, tmp_path)
    # 关键断言：真实嵌套路径存在，且是文件
    assert (tmp_path / "backend" / "app" / "main.py").is_file()
    assert (tmp_path / "backend" / "app" / "routes" / "auth.py").is_file()
    assert (tmp_path / "frontend" / "src" / "services" / "api.ts").is_file()
    # 目录必须真的是目录（不是被平铺成文件名的一部分）
    assert (tmp_path / "backend").is_dir()
    assert (tmp_path / "frontend" / "src").is_dir()
    assert len(written) == 3


def test_no_backslash_in_any_filename(tmp_path):
    """产物目录里任何文件名都不得包含反斜杠（平铺 bug 的特征）。"""
    write_code_bundle(_BUNDLE, tmp_path)
    for p in tmp_path.rglob("*"):
        assert "\\" not in p.name, f"文件名含反斜杠（平铺 bug 复发）：{p.name}"


def test_backslash_paths_normalized(tmp_path):
    """即使 LLM 吐出反斜杠分隔符，也要归一化成正确的嵌套目录。"""
    bundle = "```python:backend\\app\\database.py\nprint('db')\n```\n"
    write_code_bundle(bundle, tmp_path)
    assert (tmp_path / "backend" / "app" / "database.py").is_file()
