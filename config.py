import os

PROVIDERS = {
    "opencodego": {
        "chat_url": "https://opencode.ai/zen/go/v1/chat/completions",
        "msg_url": "https://opencode.ai/zen/go/v1/messages",
        "api_key_env": "OPENCODEGO_API_KEY",
        "default_protocol": "chat",
        "models": {"glm-5.1", "kimi-k2.6"},
        # 鉴权头名称：请求时由 utils/llm 注入环境变量里的真实 key（见 _call_messages_with_requests_payload）
        "api_key_header": "x-api-key",
        "message_headers": {
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
    },
    "packyapi": {
        "chat_url": "https://www.packyapi.com/v1/chat/completions",
        "responses_url": "https://www.packyapi.com/v1/responses",
        "api_key_env": "PACKYAPI_API_KEY",
        # 模型别名带 provider 前缀，消除「多家中转都提供 opus/sonnet」的解析歧义。
        # 实际请求体里用 model_remap 后的真名。
        "models": {"packy/claude-opus-4-8", "packy/claude-sonnet-4-6"},
        "model_remap": {
            "packy/claude-opus-4-8": "claude-opus-4-8",
            "packy/claude-sonnet-4-6": "claude-sonnet-4-6",
        },
        # packyapi 的 /v1/responses 端点对 claude 模型是坏的（报 "messages are required"，
        # 与标准 Responses 协议不符），但 /v1/chat/completions + messages 正常。故走 chat。
        "default_protocol": "chat",
    },
    "xplus": {
        "chat_url": "https://api.xpluse.plus/v1/chat/completions",
        "responses_url": "https://api.xpluse.plus/v1/responses",
        "api_key_env": "XPLUS_API_KEY",
        # xplus 的 responses 端点对 opus 报 "not implemented"，chat 端点正常且比 packyapi 快。
        "models": {"xplus/claude-opus-4-8", "xplus/claude-sonnet-4-6"},
        "model_remap": {
            "xplus/claude-opus-4-8": "claude-opus-4-8",
            "xplus/claude-sonnet-4-6": "claude-sonnet-4-6",
        },
        "default_protocol": "chat",
    },
    "huanapi": {
        "msg_url": "https://www.huanapi.com/v1/messages",
        "api_key_env": "CLAUDE_API_KEY",
        "models": {"huan/claude-sonnet-4-6"},
        "model_remap": {"huan/claude-sonnet-4-6": "claude-sonnet-4-6"},
        "api_key_header": "x-api-key",
        "message_headers": {
            "Content-Type": "application/json",
        },
    },
    "ddshub": {
        "chat_url": "https://www.ddshub.cc/v1/chat/completions",
        "responses_url": "https://www.ddshub.cc/v1/responses",
        "api_key_env": "DDSHUB_API_KEY",
        "models": {"gpt-5.5", "dds/claude-opus-4-8", "dds/claude-sonnet-4-6"},
        "model_remap": {"dds/claude-opus-4-8": "claude-opus-4-8", "dds/claude-sonnet-4-6": "claude-sonnet-4-6"},
        "default_protocol": "chat",
        "extra_body": {"reasoning_effort": "medium"},
    },
    "mimo": {
        "chat_url": "https://api.xiaomimimo.com/v1/chat/completions",
        "api_key_env": "MIMO_API_KEY",
        "models": {"mimo-v2.5-pro"},
        "extra_body": {"thinking": {"type": "disabled"}},
    },
    "deepseek": {
        "chat_url": "https://api.deepseek.com/chat/completions",
        "api_key_env": "DEEPSEEK_API_KEY",
        "models": {"deepseek-v4-pro","deepseek-v4-flash"},
        "extra_body": {
            "reasoning_effort": "high",
        },
    },
}

AGENT_MODELS = {
    # Claude Sonnet 角色走 huanapi，Opus 角色走 ddshub
    "requirements_analyst": "huan/claude-sonnet-4-6",
    "backend_developer": "huan/claude-sonnet-4-6",
    "doc_writer": "huan/claude-sonnet-4-6",
    "functional_prober": "huan/claude-sonnet-4-6",
    "uiux_designer": "huan/claude-sonnet-4-6",
    "python_ui_designer": "huan/claude-sonnet-4-6",
    "frontend_developer": "huan/claude-sonnet-4-6",
    "design_enhance": "huan/claude-sonnet-4-6",
    # SA + 质量评审走 xpluse Opus（api.xpluse.plus，chat 端点）
    "system_architect": "xplus/claude-opus-4-8",
    "system_architect_fallback": "gpt-5.5",
    "python_developer": "deepseek-v4-pro",
    "quality_reviewer": "xplus/claude-opus-4-8",
    "quality_reviewer_fallback": "deepseek-v4-pro",
    "tech_lead": "deterministic",
}

# Sonnet 走 huanapi 主力，Opus 走 xpluse 主力。huan/xpluse 互兜。
AGENT_MODEL_FALLBACKS = {
    "huan/claude-sonnet-4-6": "dds/claude-sonnet-4-6",
    "xplus/claude-opus-4-8": "dds/claude-opus-4-8",
}

NODE_ATTEMPT_LIMITS = {
    "requirements_analyst": 2,
    "system_architect": 2,
    "backend_developer": 2,
    "frontend_developer": 3,
}

# 1 次初审 + 最多 1 轮返工
MAX_PIPELINE_REVIEW_CYCLES = 2

# 质量评审回路：管道末尾迭代到达标分数线才输出，硬上限防死循环（历史踩过返工死循环）。
# 上限 5：配合 keep-best（quality_reviewer 保留历史最高分那版并在收尾回灌），多给几轮冲 90 分
# 是纯增益——震荡也不会交付比峰值更差的产物。仍可用环境变量 MAX_QUALITY_ITERATIONS 覆盖。
MAX_QUALITY_ITERATIONS = int(os.getenv("MAX_QUALITY_ITERATIONS", "5"))
QUALITY_TARGET_SCORE = int(os.getenv("QUALITY_TARGET_SCORE", "85"))


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型环境变量，支持 1/0、true/false、yes/no、on/off（大小写不敏感）。"""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# 设计增强开关：开启则在首次构建通过后运行 design_enhance 节点提升视觉独特性
# （该节点约占总耗时 30%）。可用环境变量 ENABLE_DESIGN_ENHANCE 覆盖。
ENABLE_DESIGN_ENHANCE = _env_bool("ENABLE_DESIGN_ENHANCE", True)

# 功能冒烟探针开关：开启则对「会调外部 API / 网络」的 Python 程序，在语法/构造冒烟都通过后，
# 由 LLM 写一个探针脚本用真实输入实际运行核心逻辑（中文应用用中文输入），让真实响应当裁判，
# 抓「编译过但功能跑不通」的 bug。只有探针明确报 FUNC_FAIL 才返工；探针自身坏/网络不通/LLM 失败
# 一律跳过不拦（防偽阳性返工死循环——本项目历史最大坑）。可用环境变量 ENABLE_FUNCTIONAL_GATE 覆盖。
ENABLE_FUNCTIONAL_GATE = _env_bool("ENABLE_FUNCTIONAL_GATE", True)

# GUI 回调冒烟开关：开启则在无头构造冒烟通过后，真正逐个触发按钮/菜单的 command 回调，
# 抓「构造没事、一点就崩」的回调 bug（如 ttkbootstrap Toplevel(self, title=) 首参错位）。
# 防偽阳性：只把抛在 GUI 库内部的崩溃（TclError / 栈底落在 tkinter|ttkbootstrap|customtkinter）判为问题，
# 产物自身的业务/输入异常（ValueError/KeyError/网络）一律忽略；卡死走 timeout 跳过，绝不误拦。
# 可用环境变量 ENABLE_GUI_CALLBACK_SMOKE 覆盖。
ENABLE_GUI_CALLBACK_SMOKE = _env_bool("ENABLE_GUI_CALLBACK_SMOKE", True)
