"""冒烟测试：所有模块可导入 + config 关键符号齐全 + pipeline 可编译。

这是最重要的一道防线——第九次会话就栽在 config.py 回退丢了 ENABLE_DESIGN_ENHANCE，
导致 graph.py 导入即崩。这组测试不调任何 API，能在 CI 秒级跑完，挡住这类回退。
"""
import importlib

import pytest

ALL_MODULES = [
    "config", "contract", "state",
    "utils.llm", "utils.parser", "utils.file_writer",
    "utils.code_output", "utils.code_quality",
    "nodes.requirements_analyst", "nodes.system_architect", "nodes.uiux_designer",
    "nodes.backend_developer", "nodes.frontend_developer", "nodes.python_developer",
    "nodes.build_verification", "nodes.python_build_verification",
    "nodes.design_enhance", "nodes.tech_lead",
    "graph", "main",
]


@pytest.mark.parametrize("module_name", ALL_MODULES)
def test_module_imports(module_name):
    assert importlib.import_module(module_name) is not None


def test_config_required_symbols():
    import config
    # graph.py / 各节点强依赖的符号，缺一即整条 pipeline 崩
    assert isinstance(config.PROVIDERS, dict) and config.PROVIDERS
    assert isinstance(config.AGENT_MODELS, dict) and config.AGENT_MODELS
    assert hasattr(config, "ENABLE_DESIGN_ENHANCE")
    assert isinstance(config.ENABLE_DESIGN_ENHANCE, bool)
    assert isinstance(config.MAX_PIPELINE_REVIEW_CYCLES, int)


def test_every_agent_model_has_provider():
    """AGENT_MODELS 里每个具体模型都必须能在 PROVIDERS 中找到归属。"""
    import config
    known = set()
    for prov in config.PROVIDERS.values():
        known |= set(prov.get("models", set()))
    for role, model in config.AGENT_MODELS.items():
        if model == "deterministic":
            continue
        assert model in known, f"{role} 用的模型 {model} 不在任何 provider 中"
    # fallback 目标也必须可解析，否则抖动时 fallback 形同虚设
    for primary, fb in config.AGENT_MODEL_FALLBACKS.items():
        assert fb in known, f"fallback 模型 {fb}（{primary} 的备用）不在任何 provider 中"


def test_model_remap_targets_consistent():
    """带 model_remap 的 provider：每个带前缀的模型别名都要配 remap，且 remap 键必须真实存在。

    别名（含 "/" 的 provider 前缀形式）需要在请求时映射回真名，故必须配 remap；
    纯真名（如 gpt-5.5）直接透传，无需（也不应）出现在 remap 里。
    """
    import config
    for name, prov in config.PROVIDERS.items():
        remap = prov.get("model_remap")
        if not remap:
            continue
        models = set(prov.get("models", set()))
        aliased = {m for m in models if "/" in m}
        missing = aliased - set(remap.keys())
        assert not missing, f"provider {name} 的模型别名未配 remap: {sorted(missing)}"
        extra = set(remap.keys()) - models
        assert not extra, f"provider {name} 的 remap 指向不存在的模型: {sorted(extra)}"


def test_pipeline_compiles():
    import graph
    assert graph.build_pipeline() is not None
