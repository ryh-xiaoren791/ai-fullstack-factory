"""Requirements Analyst：把用户需求转换成 SRS + architecture_brief。

architecture_brief 是 RA 为 SA 预处理的架构摘要，SA 直接用它设计 blueprint，
不再需要解析完整 SRS。
"""
from pathlib import Path
import re

from config import AGENT_MODELS
from state import PipelineState
from utils.llm import call_llm
from utils.parser import (
    count_markdown_subheadings,
    extract_markdown_section,
    last_nonempty_line,
    load_prompt_sections,
)

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "requirements_analyst.md"
ATTEMPT_DIR = Path(__file__).resolve().parent.parent / "logs" / "requirements_analyst"
LAST_ATTEMPT_PATH = ATTEMPT_DIR / "last_attempt.md"
LAST_BRIEF_PATH = ATTEMPT_DIR / "last_brief.txt"
ATTEMPT_FILE_TEMPLATE = "ra_attempt_{attempt}.md"
REQUIRED_HEADINGS = (
    "## 1. 项目概述",
    "## 2. 功能需求",
    "## 3. 非功能需求",
    "## 4. 用例描述",
)
USE_CASE_FIELDS = ("- 参与者：", "- 前置条件：", "- 主流程：", "- 异常流程：")
_BRIEF_REQUIRED = ("功能点：", "数据实体：", "架构约束：", "应用类型：")


def _split_srs_and_brief(raw: str) -> tuple[str, str]:
    """把 LLM 输出拆成 SRS 正文和 architecture_brief 两部分。

    brief 从"功能点："开始，到输出末尾。SRS 是 brief 之前的部分。
    """
    idx = raw.find("功能点：")
    if idx == -1:
        return raw.strip(), ""
    srs = raw[:idx].rstrip()
    brief = raw[idx:].strip()
    return srs, brief


def _validate_brief(brief: str) -> list[str]:
    issues = []
    for field in _BRIEF_REQUIRED:
        if field not in brief:
            issues.append(f"architecture_brief 缺少字段：{field}")
    app_type_match = _APP_TYPE_RE.search(brief)
    # 字段存在但值非法时报错；用容错正则匹配（全角/半角冒号、大小写）
    if "应用类型" in brief and not app_type_match:
        issues.append("应用类型字段存在但值非法（应为 web/python_gui/python_cli）")
    return issues


def _build_fallback_brief(user_input: str) -> str:
    return (
        f"功能点：核心功能\n"
        f"数据实体：\n- Item: name, created_at\n"
        f"架构约束：无\n"
        f"应用类型：web"
    )


def _score_srs(srs: str) -> tuple[int, int, int]:
    function_section = extract_markdown_section(srs, "## 2. 功能需求")
    use_case_section = extract_markdown_section(srs, "## 4. 用例描述")
    completed_headings = sum(1 for heading in REQUIRED_HEADINGS if heading in srs)
    return (
        completed_headings,
        count_markdown_subheadings(function_section, "2.") + count_markdown_subheadings(use_case_section, "4."),
        len(srs),
    )


def _validate_srs(srs: str) -> list[str]:
    issues: list[str] = []
    stripped = srs.lstrip()
    if not stripped.startswith("# 软件需求规格说明书"):
        issues.append("输出未直接以 SRS 标题开头。")
    if any(heading not in srs for heading in REQUIRED_HEADINGS):
        issues.append("缺少四个必需的二级标题之一。")

    function_section = extract_markdown_section(srs, "## 2. 功能需求")
    if count_markdown_subheadings(function_section, "2.") < 3:
        issues.append("功能需求不足 3 个。")

    use_case_section = extract_markdown_section(srs, "## 4. 用例描述")
    if count_markdown_subheadings(use_case_section, "4.") < 3:
        issues.append("用例描述不足 3 个。")
    for field in USE_CASE_FIELDS:
        if use_case_section.count(field) < 3:
            issues.append(f"用例描述缺少必要字段：{field}")

    if "- 性能：" not in srs or "- 安全性：" not in srs or "- 可用性：" not in srs or "- 兼容性：" not in srs:
        issues.append("非功能需求字段不完整。")

    tail = last_nonempty_line(srs)
    if tail and tail not in ("---", "---\n") and tail[-1] not in "。！？.!?）)】]":
        issues.append("输出结尾疑似被截断。")
    if len(srs.strip()) < 400:
        issues.append("SRS 过短，信息不足。")
    return issues


def _build_generic_fallback_srs(user_input: str) -> str:
    return f"""# 软件需求规格说明书

## 1. 项目概述
本项目基于用户需求"{user_input.strip()}"构建最小可用版本，提供其中明确指出的核心能力。假设：先实现单用户/单实例场景，不考虑高并发与分布式部署。

## 2. 功能需求
### 2.1 核心功能 A
- 描述：实现需求中提到的第一项主要能力，按用户输入的字面含义提供最直接的实现。
- 验收标准：1. 用户可发起该能力对应的主要操作。2. 系统对非法输入给出明确提示。
- 优先级：P0

### 2.2 核心功能 B
- 描述：实现需求中提到的第二项主要能力，与功能 A 相互独立。
- 验收标准：1. 操作完成后系统给出明确反馈。2. 异常情况下系统不崩溃。
- 优先级：P0

### 2.3 辅助功能
- 描述：围绕主要能力提供必要的查看、列表或状态展示，构成最小闭环。
- 验收标准：1. 列表与详情数据保持一致。2. 数据加载失败时给出错误提示。
- 优先级：P1

## 3. 非功能需求
- 性能：核心页面加载时间不超过 2 秒，主要接口响应时间不超过 500 毫秒。
- 安全性：用户输入须经服务端校验，敏感数据采用安全方式存储。
- 可用性：核心操作应在 3 步内完成，关键反馈不超过 2 秒。
- 兼容性：Web 端支持 Chrome、Firefox、Edge 主流桌面版本；桌面应用支持 Windows 10 及以上。

## 4. 用例描述
### 4.1 用例：核心功能 A
- 参与者：用户
- 前置条件：用户已进入相关页面
- 主流程：1. 用户发起操作；2. 系统校验参数；3. 系统返回成功结果。
- 异常流程：1. 参数不合法时提示错误；2. 服务异常时提示稍后重试。

### 4.2 用例：核心功能 B
- 参与者：用户
- 前置条件：用户已完成必要的前置准备
- 主流程：1. 用户提交数据；2. 系统持久化结果；3. 系统在列表或详情中可见。
- 异常流程：1. 数据缺失时阻断提交；2. 持久化失败时回滚并提示。

### 4.3 用例：辅助查看
- 参与者：用户
- 前置条件：系统已有可查看的数据
- 主流程：1. 用户进入列表页面；2. 系统拉取数据；3. 用户查看详情。
- 异常流程：1. 数据为空时显示空状态；2. 网络异常时显示错误。
"""


# 容忍全角/半角冒号 + 任意空白 + 大小写（LLM 高频偏差："应用类型: Web"）
_APP_TYPE_RE = re.compile(r"应用类型[：:]\s*(web|python_gui|python_cli)", re.IGNORECASE)


def _extract_app_type(brief: str) -> str:
    m = _APP_TYPE_RE.search(brief)
    if m:
        return m.group(1).lower().strip()
    # 提取失败不再静默默认 web——打印 WARNING 让问题可见，再用 web 兜底保证不崩
    print("[requirements_analyst] WARNING: app_type 提取失败，检查 RA 输出的『应用类型：』格式，暂兜底为 web")
    return "web"


def _force_gui(app_type: str) -> str:
    """强制所有 Python 程序带图形界面：python_cli 一律归一成 python_gui，绝不生成纯命令行产物。
    兼容旧模型偶尔仍吐 python_cli，或上游 forced_app_type 误传 python_cli 的情况。"""
    return "python_gui" if app_type == "python_cli" else app_type


def requirements_analyst_node(state: PipelineState) -> dict:
    node_name = "requirements_analyst"
    print(f"[{node_name}] 开始...")
    ATTEMPT_DIR.mkdir(parents=True, exist_ok=True)
    system_prompt, user_template = load_prompt_sections(PROMPT_PATH)
    last_srs = ""
    last_brief = ""
    last_issues: list[str] = []
    call_errors: list[str] = []

    for attempt in range(2):
        user_prompt = user_template.replace("{user_input}", state["user_input"])
        if last_issues:
            issue_text = "\n".join(f"- {issue}" for issue in last_issues)
            user_prompt += (
                "\n\n上一次输出未通过校验，请从头重写。当前问题：\n"
                f"{issue_text}"
            )
        try:
            raw = call_llm(
                AGENT_MODELS["requirements_analyst"],
                system_prompt,
                user_prompt,
                max_retries=0,
                temperature=0.1,
                max_tokens=8192,
                role=node_name,
                timeout=120,
            )
        except Exception as exc:  # noqa: BLE001
            call_errors.append(f"第 {attempt + 1} 次调用失败：{exc}")
            continue

        srs, brief = _split_srs_and_brief(raw)

        if _score_srs(srs) >= _score_srs(last_srs):
            last_srs = srs
            last_brief = brief
            LAST_ATTEMPT_PATH.write_text(raw, encoding="utf-8")
            if brief:
                LAST_BRIEF_PATH.write_text(brief, encoding="utf-8")

        attempt_path = ATTEMPT_DIR / ATTEMPT_FILE_TEMPLATE.format(attempt=attempt + 1)
        attempt_path.write_text(raw, encoding="utf-8")

        srs_issues = _validate_srs(srs)
        brief_issues = _validate_brief(brief) if brief else ["architecture_brief 未生成"]
        last_issues = srs_issues + brief_issues

        if not last_issues:
            app_type = _force_gui(state.get("forced_app_type") or _extract_app_type(brief))
            print(f"[{node_name}] 完成")
            return {"srs": srs, "architecture_brief": brief, "app_type": app_type}

    # 兜底：SRS 用通用模板，brief 用最小兜底
    fallback_srs = _build_generic_fallback_srs(state["user_input"])
    fallback_brief = last_brief if last_brief and not _validate_brief(last_brief) else _build_fallback_brief(state["user_input"])

    LAST_ATTEMPT_PATH.write_text(fallback_srs + "\n\n" + fallback_brief, encoding="utf-8")
    LAST_BRIEF_PATH.write_text(fallback_brief, encoding="utf-8")

    errors = list(state["errors"])
    if last_issues:
        errors.append("requirements_analyst 输出未通过完整性校验。")
        errors.extend(last_issues)
    errors.extend(call_errors)
    print(f"[{node_name}] 完成（带错误）")
    app_type = _force_gui(state.get("forced_app_type") or _extract_app_type(fallback_brief))
    return {"srs": fallback_srs, "architecture_brief": fallback_brief, "app_type": app_type, "errors": errors}
