import os
import secrets
import threading
import time
from contextvars import ContextVar
from typing import Any

import requests
from dotenv import load_dotenv
from openai import OpenAI

from config import AGENT_MODEL_FALLBACKS, PROVIDERS

# 出站端点全集：`{provider}.{chat|msg|responses}` → 完整 URL（模块常量，全部来自 config.PROVIDERS）。
# requests 调用点一律经该常量表解析 URL——参数只决定选哪个端点，URL 值本身来自常量，
# 杜绝把任意 URL 传进请求函数（SSRF 防护，数据流上无 参数→sink 路径）。
_PROVIDER_ENDPOINTS: dict[str, str] = {
    f"{pname}.{pkey}": pval
    for pname, prov in PROVIDERS.items()
    for pkey, pval in prov.items()
    if pkey in ("chat_url", "msg_url", "responses_url") and isinstance(pval, str)
}


class _DeterministicError(RuntimeError):
    """我们自己识别出的「确定性失败」：重发同一请求结果不会变（如内容过滤、空内容截断）。
    在 _call_one_model 的重试循环里对它提前 break，不浪费 5s/10s 退避，尽快走 fallback 模型。"""

# ── metrics 按「运行」分桶 ──────────────────────────────────────
# 过去用单个全局 _metrics 列表 + app_server 的全局锁串行化整条流水线，导致：
# 用户在最后一个长节点（python_developer，单次阻塞调用可达 3 分钟）运行时刷新、再提交新任务，
# 新任务会卡在锁上整整几分钟「第一个角色都不启动」。
# 现改为：每次运行有独立 run_id（ContextVar），metrics 存到该 run 的桶里。
# LangGraph 的并行节点跑在子线程，但 ContextVar 会传播到子线程（已实测），故归属正确。
# 这样多个运行的 metrics 互不干扰，app_server 不再需要全局锁，新任务可立即并行启动。
_RUN_ID: ContextVar[str] = ContextVar("llm_run_id", default="default")
_metrics_by_run: dict[str, list[dict[str, Any]]] = {"default": []}
_metrics_lock = threading.Lock()

load_dotenv()


def set_run_id(run_id: str) -> None:
    """绑定当前上下文到一个运行（在跑流水线的线程里调用一次）。子线程会继承此值。"""
    _RUN_ID.set(run_id)
    with _metrics_lock:
        _metrics_by_run.setdefault(run_id, [])


def _get_env_api_key(env_name: str) -> str:
    api_key = os.getenv(env_name, "").strip()
    if not api_key:
        raise RuntimeError(f"缺少环境变量 {env_name}，请先在 .env 中配置。")
    return api_key


def _chat_base_url(chat_url: str) -> str:
    suffix = "/chat/completions"
    if chat_url.endswith(suffix):
        return chat_url[: -len(suffix)]
    return chat_url


def _resolve_provider(model: str) -> dict[str, Any]:
    for provider_name, provider in PROVIDERS.items():
        models = provider.get("models", set())
        if model not in models:
            continue
        resolved = dict(provider)
        resolved["name"] = provider_name
        resolved["api_key"] = _get_env_api_key(str(provider["api_key_env"]))
        # 模型别名 → 实际请求体里用的真名（多家中转同名模型时用别名消歧义）。
        resolved["wire_model"] = provider.get("model_remap", {}).get(model, model)
        if provider.get("wire_api") == "responses":
            resolved["protocol"] = "responses"
        else:
            message_models = set(provider.get("message_models", set()))
            chat_models = set(provider.get("chat_models", set()))
            if model in message_models:
                resolved["protocol"] = "messages"
            elif model in chat_models:
                resolved["protocol"] = "chat"
            elif provider.get("default_protocol"):
                resolved["protocol"] = provider["default_protocol"]
            elif provider.get("msg_url") and not provider.get("chat_url"):
                resolved["protocol"] = "messages"
            elif provider.get("chat_url"):
                resolved["protocol"] = "chat"
            else:
                raise RuntimeError(f"Provider {provider_name} 未配置可用协议。")
        return resolved
    raise RuntimeError(f"未在 PROVIDERS 中找到模型 {model} 的 provider 配置。")


def _extract_text_from_response(payload: dict[str, Any]) -> str:
    def collect_text_parts(value: Any) -> str:
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, list):
            parts: list[str] = []
            for item in value:
                if isinstance(item, str) and item.strip():
                    parts.append(item)
                elif isinstance(item, dict):
                    text = item.get("text") or item.get("content")
                    if isinstance(text, str) and text.strip():
                        parts.append(text)
            if parts:
                return "".join(parts)
        return ""

    if not isinstance(payload, dict):
        raise RuntimeError("模型响应不是合法 JSON 对象。")

    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") or {}
        content = collect_text_parts(message.get("content"))
        if content:
            return content
        reasoning = collect_text_parts(message.get("reasoning_content"))
        if reasoning:
            return reasoning
        # 某些 provider 在 content filtering 时返回 None content，尝试 finish_reason
        finish_reason = choices[0].get("finish_reason", "")
        if finish_reason in ("length", "max_tokens"):
            raise _DeterministicError(f"模型输出被 max_tokens 截断（finish_reason={finish_reason}），content 为空。请提高 max_tokens。")
        if finish_reason == "content_filter":
            raise _DeterministicError("模型因内容过滤返回空响应，请检查 prompt 是否触发了安全策略。")
        choice_text = collect_text_parts(choices[0].get("text"))
        if choice_text:
            return choice_text

    content = collect_text_parts(payload.get("content"))
    if content:
        return content

    raise RuntimeError(f"无法从响应中提取文本内容，响应键：{list(payload.keys())}")


def _extract_usage_from_response(payload: Any) -> dict[str, int | None]:
    usage: Any = None
    if isinstance(payload, dict):
        usage = payload.get("usage")
    else:
        usage = getattr(payload, "usage", None)
        if usage is None and hasattr(payload, "model_dump"):
            dumped = payload.model_dump()
            if isinstance(dumped, dict):
                usage = dumped.get("usage")

    if usage is None:
        return {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}

    if not isinstance(usage, dict):
        usage = {
            "prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None),
            "total_tokens": getattr(usage, "total_tokens", None),
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
        }

    prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
    total_tokens = usage.get("total_tokens")
    if total_tokens is None and isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
        total_tokens = prompt_tokens + completion_tokens
    return {
        "prompt_tokens": prompt_tokens if isinstance(prompt_tokens, int) else None,
        "completion_tokens": completion_tokens if isinstance(completion_tokens, int) else None,
        "total_tokens": total_tokens if isinstance(total_tokens, int) else None,
    }


def _record_metric(role: str, model: str, via: str, elapsed: float, payload: Any) -> None:
    usage = _extract_usage_from_response(payload)
    entry = {
        "role": role,
        "model": model,
        "via": via,
        "elapsed_sec": round(elapsed, 2),
        **usage,
    }
    run_id = _RUN_ID.get()
    with _metrics_lock:
        _metrics_by_run.setdefault(run_id, []).append(entry)


def get_metrics(run_id: str | None = None) -> list[dict[str, Any]]:
    """取某次运行的 metrics（默认取当前上下文的 run_id）。"""
    rid = run_id if run_id is not None else _RUN_ID.get()
    with _metrics_lock:
        return [dict(item) for item in _metrics_by_run.get(rid, [])]


def reset_metrics(run_id: str | None = None) -> None:
    """清空某次运行的 metrics（默认当前上下文）。不影响其他并行运行的桶。"""
    rid = run_id if run_id is not None else _RUN_ID.get()
    with _metrics_lock:
        _metrics_by_run[rid] = []


def clear_run_metrics(run_id: str) -> None:
    """运行结束后丢弃该 run 的 metrics 桶，避免长期累积内存（default 桶保留）。"""
    if run_id == "default":
        return
    with _metrics_lock:
        _metrics_by_run.pop(run_id, None)


def _post_json(endpoint: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    if endpoint not in _PROVIDER_ENDPOINTS:
        raise RuntimeError(f"拒绝请求未配置的端点: {endpoint}")
    url = _PROVIDER_ENDPOINTS[endpoint]
    response = requests.post(url, headers=headers, json=payload, timeout=timeout)
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        body_preview = response.text[:500]
        raise RuntimeError(f"HTTP {response.status_code} 请求失败：{body_preview}") from exc
    # 检测是否是 SSE 流式响应
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type or response.text.strip().startswith("data:"):
        return _parse_sse_to_dict(response.text)
    return response.json()


def _parse_sse_to_dict(sse_text: str) -> dict[str, Any]:
    """把 SSE 流式响应拼接成标准 chat completions JSON 格式。"""
    content_parts: list[str] = []
    usage: dict[str, Any] = {}
    model = ""
    finish_reason = ""
    for line in sse_text.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = __import__("json").loads(data)
        except Exception:
            continue
        if not model and chunk.get("model"):
            model = chunk["model"]
        if chunk.get("usage"):
            usage = chunk["usage"]
        for choice in chunk.get("choices", []):
            delta = choice.get("delta") or {}
            text = delta.get("content") or choice.get("text") or ""
            if text:
                content_parts.append(text)
            # 捕获真实的 finish_reason（流式时只有末尾 chunk 带非空值）——
            # 之前硬编码 "stop" 会让 length 截断被静默吞掉，下游拿到半截代码当成功品。
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
    return {
        "choices": [{"message": {"content": "".join(content_parts), "role": "assistant"}, "finish_reason": finish_reason or "stop"}],
        "model": model,
        "usage": usage,
    }


def _call_responses_api(
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    api_key: str,
    endpoint: str,
    extra_body: dict[str, Any] | None = None,
    timeout: int = 300,
) -> dict[str, Any]:
    """调用 OpenAI Responses API（/v1/responses）。"""
    payload: dict[str, Any] = {
        "model": model,
        "instructions": system_prompt,
        "input": user_prompt,
        "temperature": temperature,
        "max_output_tokens": max_tokens,
    }
    # reasoning effort 从 extra_body 里提取
    if extra_body and extra_body.get("reasoning_effort"):
        payload["reasoning"] = {"effort": extra_body["reasoning_effort"]}
    if endpoint not in _PROVIDER_ENDPOINTS:
        raise RuntimeError(f"拒绝请求未配置的端点: {endpoint}")
    url = _PROVIDER_ENDPOINTS[endpoint]
    response = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:500]}") from exc
    data = response.json()
    # 提取文本
    text = ""
    for item in data.get("output", []):
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    text += part.get("text", "")
    if not text:
        raise RuntimeError(f"Responses API 返回空内容，响应：{str(data)[:300]}")
    # 统一成 chat completions 格式供后续处理
    usage = data.get("usage", {})
    # Responses API 用 status/incomplete_details 表达截断；映射成 chat 的 finish_reason
    # （之前硬编码 "stop" 会让 max_output_tokens 截断被静默吞掉）。
    finish_reason = "stop"
    if data.get("status") == "incomplete":
        reason = (data.get("incomplete_details") or {}).get("reason", "")
        finish_reason = "length" if reason in ("max_output_tokens", "max_tokens") else (reason or "incomplete")
    return {
        "choices": [{"message": {"content": text, "role": "assistant"}, "finish_reason": finish_reason}],
        "model": data.get("model", model),
        "usage": {
            "prompt_tokens": usage.get("input_tokens"),
            "completion_tokens": usage.get("output_tokens"),
            "total_tokens": usage.get("total_tokens"),
        },
    }



def _call_chat_with_openai_payload(
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    api_key: str,
    base_url: str,
    extra_body: dict[str, Any] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    # max_retries=0：重试与退避统一由 _call_one_model 这一层掌控，SDK 只做单次纯请求。
    # 否则 SDK 默认 max_retries=2 会和外层手写重试循环叠加，故障端点要拖很久才切 fallback。
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=float(timeout), max_retries=0)
    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if extra_body:
        payload["extra_body"] = extra_body
    response = client.chat.completions.create(
        model=model,
        temperature=payload["temperature"],
        max_tokens=payload["max_tokens"],
        messages=payload["messages"],
        extra_body=payload.get("extra_body"),
    )
    return response.model_dump()


def _call_chat_with_requests_payload(
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    api_key: str,
    endpoint: str,
    extra_body: dict[str, Any] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if extra_body:
        payload.update(extra_body)
    return _post_json(
        endpoint,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        payload=payload,
        timeout=timeout,
    )


def _call_messages_with_requests_payload(
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    api_key: str,
    endpoint: str,
    headers_template: dict[str, str] | None = None,
    api_key_header: str = "x-api-key",
    extra_body: dict[str, Any] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """调用 Anthropic Messages 协议端点。

    headers_template 只放非鉴权头；鉴权头由 api_key_header 指定名称、
    在请求时用环境变量里的真实 key 组装（config 里不出现任何密钥字面量）。
    """
    resolved_headers = dict(headers_template or {"Content-Type": "application/json"})
    resolved_headers[api_key_header] = api_key
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "stream": False,
        "system": system_prompt,
        "messages": [
            {
                "role": "user",
                "content": [{"type": "text", "text": user_prompt}],
            }
        ],
        "temperature": temperature,
    }
    if extra_body:
        payload.update(extra_body)
    return _post_json(endpoint, headers=resolved_headers, payload=payload, timeout=timeout)


def call_llm(
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_retries: int = 2,
    temperature: float = 0.3,
    max_tokens: int = 2048,
    role: str = "",
    timeout: int = 120,
) -> str:
    """统一 LLM 调用封装。主 model 用尽重试仍失败时，若 AGENT_MODEL_FALLBACKS 里为它
    配了备用 model，自动用备用再试一轮（避免某家中转抖动时整个角色掉到最小兜底 stub）。"""
    try:
        return _call_one_model(model, system_prompt, user_prompt, max_retries,
                               temperature, max_tokens, role, timeout)
    except Exception as primary_err:  # noqa: BLE001
        fallback = AGENT_MODEL_FALLBACKS.get(model)
        if not fallback or fallback == model:
            raise
        print(f"[call_llm] role={role or '-'} 主模型 {model} 失败，切换 fallback: {fallback}")
        try:
            return _call_one_model(fallback, system_prompt, user_prompt, max_retries,
                                   temperature, max_tokens, role, timeout)
        except Exception:  # noqa: BLE001
            # 备用也失败：抛主模型的错（更能反映首要问题）
            raise primary_err


def _call_one_model(
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_retries: int = 2,
    temperature: float = 0.3,
    max_tokens: int = 2048,
    role: str = "",
    timeout: int = 120,
) -> str:
    """对单个 model 解析 provider/协议并调用（含本 provider 内的重试与 SDK 兜底）。"""
    provider = _resolve_provider(model)
    wire_model = provider.get("wire_model", model)  # 请求体里用的真名（别名 → 真名）

    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        start = time.perf_counter()
        try:
            if provider["protocol"] == "responses":
                payload = _call_responses_api(
                    model=wire_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    api_key=provider["api_key"],
                    endpoint=f"{provider['name']}.responses_url",
                    extra_body=provider.get("extra_body"),
                    timeout=timeout,
                )
                content = _extract_text_from_response(payload)
                elapsed = time.perf_counter() - start
                via = "requests-responses"
                _record_metric(role, model, via, elapsed, payload)
                print(f"[call_llm] role={role or '-'} model={model} via={via} elapsed={elapsed:.2f}s")
                return content
            elif provider["protocol"] == "messages":
                payload = _call_messages_with_requests_payload(
                    model=wire_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    api_key=provider["api_key"],
                    endpoint=f"{provider['name']}.msg_url",
                    headers_template=provider.get("message_headers"),
                    api_key_header=str(provider.get("api_key_header", "x-api-key")),
                    extra_body=provider.get("extra_body"),
                    timeout=timeout,
                )
                content = _extract_text_from_response(payload)
                elapsed = time.perf_counter() - start
                via = f"requests-{provider['protocol']}"
                _record_metric(role, model, via, elapsed, payload)
                print(f"[call_llm] role={role or '-'} model={model} via={via} elapsed={elapsed:.2f}s")
                return content

            payload = _call_chat_with_requests_payload(
                model=wire_model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                api_key=provider["api_key"],
                endpoint=f"{provider['name']}.chat_url",
                extra_body=provider.get("extra_body"),
                timeout=timeout,
            )
            content = _extract_text_from_response(payload)
            elapsed = time.perf_counter() - start
            via = f"requests-{provider['protocol']}"
            _record_metric(role, model, via, elapsed, payload)
            print(f"[call_llm] role={role or '-'} model={model} via={via} elapsed={elapsed:.2f}s")
            return content
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            # 确定性失败（内容过滤/空内容截断）：重发结果不会变，不在本 provider 内重试，
            # 直接抛出让 call_llm 尽快切 fallback 模型，省掉无谓的 5s/10s 退避。
            if isinstance(exc, _DeterministicError):
                raise
            if provider["protocol"] == "chat":
                # chat 协议：requests 失败后用 openai SDK 重试
                try:
                    response = _call_chat_with_openai_payload(
                        model=wire_model,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        api_key=provider["api_key"],
                        base_url=_chat_base_url(str(provider["chat_url"])),
                        extra_body=provider.get("extra_body"),
                        timeout=timeout,
                    )
                    content = _extract_text_from_response(response)
                    if not content:
                        raise RuntimeError("openai SDK 返回空内容。")
                    elapsed = time.perf_counter() - start
                    _record_metric(role, model, "openai", elapsed, response)
                    print(f"[call_llm] role={role or '-'} model={model} via=openai elapsed={elapsed:.2f}s")
                    return content
                except _DeterministicError:
                    raise  # SDK 路径同样：确定性失败不退避重试，直接切 fallback
                except Exception as sdk_exc:  # noqa: BLE001
                    last_error = sdk_exc
            if attempt < max_retries:
                # 指数退避 + jitter（×0.5~1.5）：避免多个并发 run 同时撞同一中转抖动时同步重试（thundering herd）。
                base = min(5 * (2 ** attempt), 30)
                time.sleep(base * (0.5 + secrets.SystemRandom().random()))

    raise RuntimeError(f"LLM 调用失败（已重试 {max_retries} 次）: {last_error}")
