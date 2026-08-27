import re


FILE_BLOCK_PATTERN = re.compile(
    r"```(?P<lang>[A-Za-z0-9_-]+)(?::(?P<path>[^\n]+))?\n(?P<body>[\s\S]*?)```",
    flags=re.MULTILINE,
)
CODE_LINE_PATTERN = re.compile(
    r"^(from\s+\S+\s+import\s+.+|import\s+\S+|export\s+.+|const\s+\w+\s*=|function\s+\w+|class\s+\w+|def\s+\w+\()",
    flags=re.MULTILINE,
)
TRAILING_MARKER_PATTERN = re.compile(r"\n(?:以上|说明|备注|总结|这样即可|如需进一步).*$", flags=re.DOTALL)


def extract_named_code_blocks(text: str) -> list[tuple[str, str, str]]:
    blocks: list[tuple[str, str, str]] = []
    for match in FILE_BLOCK_PATTERN.finditer(text):
        language = (match.group("lang") or "txt").strip()
        file_path = (match.group("path") or "").strip()
        body = match.group("body").strip()
        if not file_path and body:
            first_line, _, remaining = body.partition("\n")
            if ":" in first_line:
                prefix, candidate_path = first_line.split(":", 1)
                if prefix.strip().lower() == language.lower() and candidate_path.strip():
                    file_path = candidate_path.strip().split(" ", 1)[0]
                    body = remaining.strip()
        if file_path:
            blocks.append((language, file_path, body))
    return blocks


def normalize_code_output(text: str) -> str:
    normalized = text.strip()
    named_blocks = extract_named_code_blocks(normalized)
    if named_blocks:
        parts: list[str] = []
        for language, file_path, body in named_blocks:
            parts.extend([f"```{language}:{file_path}", body, "```", ""])
        return "\n".join(parts).strip()

    first_code_line = CODE_LINE_PATTERN.search(normalized)
    if first_code_line:
        normalized = normalized[first_code_line.start() :]
    normalized = TRAILING_MARKER_PATTERN.sub("", normalized)
    return normalized.strip()
