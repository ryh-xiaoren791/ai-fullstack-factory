"""Doc Writer：管道末尾生成软件工程文档（两条路线共用）。

设计原则（审计 + 用户决策）：
- 能从 state(srs/blueprint/quality_report/build_report) 确定性组装的文档不走 LLM（省 token、稳定）：
  接口与数据 / 测试与质量 / 部署运维半部分。
- 只有叙述性、需要理解归纳的两篇走 LLM（doc_writer.md）：架构设计 / 用户手册。
- LLM 失败时这两篇用确定性兜底，绝不阻塞输出。
- 输出写进 state["project_docs"]: {文件名(docs/xxx.md) → markdown}。
- app_type 感知：python 路线无 endpoints/entities，接口文档退化为说明。
"""
import json
from pathlib import Path

from config import AGENT_MODELS
from contract import blueprint_to_text
from state import PipelineState
from utils.llm import call_llm
from utils.parser import load_prompt_sections, parse_code_blocks

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "doc_writer.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "doc_writer"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.md"


def _doc_api_and_data(state: PipelineState) -> str:
    """确定性组装「接口与数据」文档：来自 blueprint 的 entities/endpoints/ui_routes。"""
    blueprint = state.get("blueprint") or {}
    app_type = state.get("app_type", "")
    if app_type in ("python_gui", "python_cli"):
        return ("# 接口与数据\n\n本项目为本地"
                + ("桌面 GUI" if app_type == "python_gui" else "命令行")
                + "应用，不对外提供 HTTP 接口，数据保存在本地运行环境中。\n")

    lines = ["# 接口与数据\n"]
    entities = blueprint.get("entities") or []
    lines.append("## 一、数据模型\n")
    if entities:
        for ent in entities:
            lines.append(f"### {ent.get('name','')}（表 `{ent.get('table','')}`）")
            if ent.get("description"):
                lines.append(ent["description"])
            lines.append("\n| 字段 | 类型 | 约束 |")
            lines.append("| --- | --- | --- |")
            for f in ent.get("fields", []):
                cons = []
                if f.get("primary_key"):
                    cons.append("主键")
                if f.get("unique"):
                    cons.append("唯一")
                if f.get("foreign_key"):
                    cons.append(f"外键→{f['foreign_key']}")
                if f.get("nullable"):
                    cons.append("可空")
                lines.append(f"| {f.get('name','')} | {f.get('type','')} | {', '.join(cons) or '-'} |")
            lines.append("")
    else:
        lines.append("（本项目无持久化数据模型）\n")

    endpoints = blueprint.get("endpoints") or []
    lines.append("## 二、API 接口\n")
    if endpoints:
        lines.append("| 方法 | 路径 | 鉴权 | 说明 |")
        lines.append("| --- | --- | --- | --- |")
        for ep in endpoints:
            auth = "是" if ep.get("auth_required") else "否"
            lines.append(f"| {ep.get('method','')} | {ep.get('path','')} | {auth} | {ep.get('description','')} |")
        lines.append("")
    else:
        lines.append("（无接口定义）\n")

    ui_routes = blueprint.get("ui_routes") or []
    if ui_routes:
        lines.append("## 三、前端路由\n")
        lines.append("| 路径 | 页面 | 类型 | 绑定接口 |")
        lines.append("| --- | --- | --- | --- |")
        for r in ui_routes:
            bound = ", ".join(r.get("bound_endpoints", []) or [])
            lines.append(f"| {r.get('path','')} | {r.get('page','')} | {r.get('page_kind','')} | {bound} |")
        lines.append("")
    return "\n".join(lines)


def _doc_test_and_quality(state: PipelineState) -> str:
    """确定性组装「测试与质量」文档：来自 quality_report + review_report + build/errors。"""
    lines = ["# 测试与质量\n", "## 一、质量评分报告\n"]
    try:
        qr = json.loads(state.get("quality_report", "") or "{}")
    except (json.JSONDecodeError, ValueError):
        qr = {}
    score = qr.get("score", state.get("quality_score", 0))
    target = state.get("quality_target_score", 90)
    lines.append(f"- 综合评分：**{score} / 100**（达标线 {target}）")
    lines.append(f"- 评审轮数：{state.get('quality_iteration', 0)} / {state.get('max_quality_iterations', 3)}")
    if qr.get("summary"):
        lines.append(f"- 评审结论：{qr['summary']}")
    dims = qr.get("dimensions") or {}
    if dims:
        lines.append("\n| 维度 | 得分 | 说明 |")
        lines.append("| --- | --- | --- |")
        for name, d in dims.items():
            if isinstance(d, dict):
                lines.append(f"| {name} | {d.get('score','-')} | {d.get('comment','')} |")
        lines.append("")
    issues = qr.get("issues") or []
    if issues:
        lines.append("## 二、遗留改进建议\n")
        for i in issues:
            if isinstance(i, dict):
                lines.append(f"- [{i.get('severity','')}] {i.get('description','')} — {i.get('fix_instruction','')}")
        lines.append("")

    # web 路线：tech_lead 一致性评审 + 冒烟测试清单
    try:
        review = json.loads(state.get("review_report", "") or "{}")
    except (json.JSONDecodeError, ValueError):
        review = {}
    if review:
        lines.append("## 三、一致性评审（tech_lead）\n")
        lines.append(f"- 结论：{review.get('summary', '')}")
        lines.append(f"- 通过：{'是' if review.get('passed') else '否'}")
        lines.append("")

    errors = state.get("errors") or []
    lines.append("## 四、已知问题\n")
    lines.append("（无）" if not errors else "\n".join(f"- {e}" for e in errors))
    lines.append("")
    return "\n".join(lines)


def _doc_deploy(state: PipelineState) -> str:
    """确定性组装「使用与部署」文档的部署半部分：来自 tech_stack + 启动脚本约定。"""
    blueprint = state.get("blueprint") or {}
    tech = blueprint.get("tech_stack") or {}
    app_type = state.get("app_type", "")
    lines = ["# 使用与部署\n", "## 一、技术栈\n"]
    if app_type == "web":
        lines.append(f"- 后端：{tech.get('backend', 'fastapi+sqlite')}")
        lines.append(f"- 前端：{tech.get('frontend', 'react+vite+ts')}")
    else:
        lines.append(f"- 运行框架：{tech.get('framework', state.get('app_framework',''))}")
    if tech.get("runtime_notes"):
        lines.append(f"- 运行说明：{tech['runtime_notes']}")
    lines.append("\n## 二、安装与启动\n")
    if app_type == "web":
        lines.append("一键启动：Windows 双击 `start.bat`，Linux/macOS 执行 `bash start.sh`。\n")
        lines.append("启动后：后端 http://127.0.0.1:8000 （Swagger UI: /docs），前端 http://127.0.0.1:5173")
    else:
        lines.append("```\npip install -r requirements.txt\npython app.py\n```")
        lines.append("\n或：Windows 双击 `start.bat`，Linux/macOS 执行 `bash start.sh`。")
    lines.append("")
    return "\n".join(lines)


def _doc_operations(state: PipelineState) -> str:
    """确定性组装「运维手册」：部署、监控、故障排查、扩容指引。
    来自 tech_stack + app_type + endpoints + quality_report，纯 state 组装零 token。"""
    blueprint = state.get("blueprint") or {}
    tech = blueprint.get("tech_stack") or {}
    app_type = state.get("app_type", "")
    is_web = app_type == "web"
    lines = ["# 运维手册\n"]

    lines.append("## 一、部署\n")
    if is_web:
        lines.append(f"- 后端：{tech.get('backend', 'fastapi+sqlite')}，默认监听 `127.0.0.1:8000`。")
        lines.append(f"- 前端：{tech.get('frontend', 'react+vite+ts')}，开发态 `5173`，生产构建 `npm run build` 产出静态资源由任意静态服务器/反向代理托管。")
        lines.append("- 生产建议：后端用 `uvicorn app:app --host 0.0.0.0 --port 8000` 或置于进程管理器(systemd/supervisor)下；前端静态产物经 nginx 托管并反代 `/api` 到后端。")
        lines.append("- 数据：SQLite 数据库文件随后端运行目录生成，迁移即拷贝该文件；高并发场景建议替换为独立数据库服务。")
    else:
        lines.append(f"- 运行框架：{tech.get('framework', state.get('app_framework', ''))}，本地"
                     + ("桌面 GUI" if app_type == "python_gui" else "命令行") + "应用，随机器分发，无服务端部署。")
        lines.append("- 依赖：`pip install -r requirements.txt`，建议使用虚拟环境(venv)隔离。")
        lines.append("- 分发：可用 PyInstaller 打包为单文件可执行程序免去目标机装 Python。")

    lines.append("\n## 二、监控与日志\n")
    if is_web:
        lines.append("- 健康检查：访问后端 `/docs`(Swagger) 或根路由确认服务存活；可加 `/health` 探针供编排平台轮询。")
        lines.append("- 日志：uvicorn 默认输出访问日志到 stdout，生产环境重定向到文件或日志收集器(如 journald/ELK)。")
        lines.append("- 关键指标：请求延迟、4xx/5xx 比例、数据库文件大小。")
    else:
        lines.append("- 桌面/CLI 程序的异常应捕获并写入本地日志文件，便于用户回传排查。")
        lines.append("- 关键观测点：启动是否成功、关键操作是否抛未捕获异常。")

    lines.append("\n## 三、故障排查\n")
    lines.append("| 现象 | 可能原因 | 处理 |")
    lines.append("| --- | --- | --- |")
    if is_web:
        lines.append("| 前端请求报 CORS 错误 | 后端未放行前端来源 | 检查后端 CORS 中间件 `allow_origins` |")
        lines.append("| 接口 404/字段对不上 | 前后端契约不一致 | 比对 blueprint endpoints 与实际实现 |")
        lines.append("| 启动即崩 | 端口被占用/依赖缺失 | 换端口、`pip install -r requirements.txt` |")
        lines.append("| 登录态失效 | token 未携带/过期 | 检查前端请求头 Authorization 与后端鉴权 |")
    else:
        lines.append("| 启动报 ModuleNotFound | 依赖未装全 | `pip install -r requirements.txt` |")
        lines.append("| 界面不显示/无窗口 | 无图形环境或库未装 | 在带显示的环境运行，确认 GUI 库已安装 |")
        lines.append("| 操作后崩溃 | 边界输入未处理 | 查看日志定位异常栈，补充输入校验 |")
    lines.append("")

    lines.append("## 四、扩容与演进\n")
    if is_web:
        lines.append("- 水平扩展：后端无状态化后可多实例 + 负载均衡；SQLite 换 PostgreSQL/MySQL 以支持并发写。")
        lines.append("- 缓存：高频读接口可加 Redis 缓存层。")
        lines.append("- 演进：新增实体/接口先更新 blueprint，再据此扩展后端路由与前端页面，保持契约一致。")
    else:
        lines.append("- 功能演进：在现有业务逻辑模块内扩展，保持 GUI 层与逻辑层分离便于维护。")
        lines.append("- 数据增长：本地数据量大时考虑引入 SQLite 持久化替代内存/纯文件存储。")
    lines.append("")
    return "\n".join(lines)


def _fallback_narrative(state: PipelineState) -> dict[str, str]:
    """LLM 失败时，架构设计/用户手册的确定性兜底（基于 srs/blueprint，不阻塞输出）。"""
    blueprint = state.get("blueprint") or {}
    summary = blueprint.get("summary", "") if isinstance(blueprint, dict) else ""
    srs = (state.get("srs", "") or "")[:1500]
    arch = (f"# 架构设计\n\n## 需求概述\n{summary or state.get('user_input','')}\n\n"
            f"## 需求规格摘要\n{srs}\n\n"
            f"## 应用类型\n{state.get('app_type','')}\n")
    manual = (f"# 用户手册\n\n## 软件简介\n{summary or state.get('user_input','')}\n\n"
              f"## 启动方式\n参见《使用与部署》文档的安装与启动一节。\n")
    return {"docs/架构设计.md": arch, "docs/用户手册.md": manual}


def _llm_narrative(state: PipelineState) -> dict[str, str]:
    """调 doc_writer LLM 生成架构设计 + 用户手册两篇；失败则确定性兜底。"""
    blueprint = state.get("blueprint") or {}
    tech = blueprint.get("tech_stack") or {}
    try:
        qr = json.loads(state.get("quality_report", "") or "{}")
        quality_summary = qr.get("summary", "")
    except (json.JSONDecodeError, ValueError):
        quality_summary = ""
    try:
        system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    except Exception:  # noqa: BLE001  模板缺失/损坏 → 用确定性兜底叙述，不崩溃
        return _fallback_narrative(state)
    user_prompt = (
        user_template
        .replace("{app_type}", state.get("app_type", "") or "web")
        .replace("{user_input}", state.get("user_input", ""))
        .replace("{srs}", (state.get("srs", "") or "")[:2500])
        .replace("{blueprint_json}", blueprint_to_text(blueprint))
        .replace("{tech_stack}", json.dumps(tech, ensure_ascii=False))
        .replace("{quality_summary}", quality_summary)
    )
    try:
        raw = call_llm(
            AGENT_MODELS["doc_writer"], system_prompt, user_prompt,
            role="doc_writer", max_retries=1, temperature=0.3, max_tokens=4096,
        )
    except Exception:  # noqa: BLE001
        return _fallback_narrative(state)
    LAST_ATTEMPT_PATH.write_text(raw, encoding="utf-8")
    files = parse_code_blocks(raw)
    out: dict[str, str] = {}
    for name in ("docs/架构设计.md", "docs/用户手册.md"):
        if name in files and files[name].strip():
            out[name] = files[name]
    # LLM 没产出两篇就用兜底补齐缺的
    fb = _fallback_narrative(state)
    for name, content in fb.items():
        out.setdefault(name, content)
    return out


def doc_writer_node(state: PipelineState) -> dict:
    node_name = "doc_writer"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)

    docs: dict[str, str] = {}
    # 确定性组装（零 token）
    docs["docs/接口与数据.md"] = _doc_api_and_data(state)
    docs["docs/测试与质量.md"] = _doc_test_and_quality(state)
    docs["docs/使用与部署.md"] = _doc_deploy(state)
    docs["docs/运维手册.md"] = _doc_operations(state)
    # LLM 叙述（带兜底）
    docs.update(_llm_narrative(state))

    print(f"[{node_name}] 完成（{len(docs)} 篇文档）")
    return {"project_docs": docs}
