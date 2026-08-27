import json
import hashlib
import re
from pathlib import Path
from typing import Any


def load_prompt_sections(prompt_path: Path) -> tuple[str, str]:
    content = prompt_path.read_text(encoding="utf-8")
    system_marker = "# SYSTEM_PROMPT"
    user_marker = "# USER_PROMPT"
    if system_marker not in content or user_marker not in content:
        raise RuntimeError(f"Prompt 模板缺少必要标记：{prompt_path}")
    system_part, user_part = content.split(user_marker, maxsplit=1)
    return system_part.replace(system_marker, "", 1).strip(), user_part.strip()


def extract_markdown_section(text: str, heading: str) -> str:
    start_match = re.search(rf"^{re.escape(heading)}\s*$", text, flags=re.MULTILINE)
    if not start_match:
        return ""
    start = start_match.start()
    next_match = re.search(r"^##\s+\d+\.\s+.+$", text[start_match.end() :], flags=re.MULTILINE)
    if not next_match:
        return text[start:]
    end = start_match.end() + next_match.start()
    return text[start:end]


def count_markdown_subheadings(text: str, prefix: str) -> int:
    return len(re.findall(rf"^###\s+{re.escape(prefix)}\d+", text, flags=re.MULTILINE))


def last_nonempty_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def extract_fenced_code_blocks(text: str, language: str | None = None) -> list[str]:
    pattern = r"```(?P<lang>[A-Za-z0-9_-]+)?\n(?P<body>[\s\S]*?)```"
    blocks: list[str] = []
    for match in re.finditer(pattern, text):
        lang = (match.group("lang") or "").strip().lower()
        if language and lang != language.lower():
            continue
        blocks.append(match.group("body").strip())
    return blocks


def parse_code_blocks(text: str) -> dict[str, str]:
    pattern = r"```(?P<lang>[A-Za-z0-9_-]+)?(?::(?P<path>[^\n]+))?\n(?P<body>[\s\S]*?)```"
    files: dict[str, str] = {}
    untitled_index = 1
    seen_untitled_hashes: set[str] = set()
    for match in re.finditer(pattern, text):
        language = (match.group("lang") or "txt").strip().lower() or "txt"
        file_path = (match.group("path") or "").strip()
        body = match.group("body").strip()
        if not file_path and body:
            first_line, _, remaining = body.partition("\n")
            if ":" in first_line:
                prefix, candidate_path = first_line.split(":", 1)
                if prefix.strip().lower() == language and candidate_path.strip():
                    file_path = candidate_path.strip().split(" ", 1)[0]
                    body = remaining.strip()
        if not file_path:
            # 内容完全相同的无名块（常见于 LLM 把同一片段重复围栏）才跳过，
            # 避免重复文件；内容不同的无名块都保留，且计数器对每个被保留的块递增，
            # 保证 untitled_N 命名稳定不错位。
            content_hash = hashlib.md5(body.encode("utf-8")).hexdigest()
            if content_hash in seen_untitled_hashes:
                continue
            seen_untitled_hashes.add(content_hash)
            file_path = f"untitled_{untitled_index}.{language}"
            untitled_index += 1
        else:
            file_path = file_path.split(" ", 1)[0]
        files[file_path] = body
    return files


def _balanced_json_candidates(text: str) -> list[str]:
    candidates: list[str] = []
    stack = 0
    start_index = -1
    for index, char in enumerate(text):
        if char == "{":
            if stack == 0:
                start_index = index
            stack += 1
        elif char == "}":
            if stack == 0:
                continue
            stack -= 1
            if stack == 0 and start_index != -1:
                candidates.append(text[start_index : index + 1])
                start_index = -1
    return candidates


def _try_repair_truncated_json(text: str) -> Any | None:
    """尝试修复被截断的 JSON：找到最后一个完整的顶层字段，补齐括号。"""
    start = text.find("{")
    if start == -1:
        return None
    fragment = text[start:]
    # 逐步从末尾截断，尝试补齐括号后解析
    for trim in range(len(fragment)):
        candidate = fragment[:len(fragment) - trim].rstrip().rstrip(",")
        # 统计未闭合的括号
        depth = 0
        in_string = False
        escape = False
        for ch in candidate:
            if escape:
                escape = False
                continue
            if ch == "\\" and in_string:
                escape = True
                continue
            if ch == '"' and not escape:
                in_string = not in_string
                continue
            if not in_string:
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
        if depth > 0:
            repaired = candidate + "}" * depth
            try:
                return json.loads(repaired)
            except json.JSONDecodeError:
                continue
        elif depth == 0:
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
    return None


def parse_json_safe(text: str) -> Any:
    json_blocks = extract_fenced_code_blocks(text, language="json")
    for block in json_blocks:
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            continue

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    for candidate in _balanced_json_candidates(text):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue

    # 最后尝试修复截断的 JSON
    repaired = _try_repair_truncated_json(text)
    if repaired is not None:
        return repaired

    raise ValueError("未找到可解析的 JSON 内容。")
