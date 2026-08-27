"""运行期裁剪 prompt：只把与当前技术栈相关的小节交给 LLM，去掉用不到的分支规范。

动机：backend_developer.md 在「## 技术栈实现规范」下并列了 fastapi/express/django 多套
`### <stack>` 小节，但每次生成只用其中一套——把其余几十行无关规范也喂给 LLM 纯属浪费 token。
这里做的是「确定性、零歧义」的文本裁剪：保留命中当前 stack 的小节，删掉同级兄弟小节，
其余内容（职责、输出格式、通用要求等）一律原样保留。命中不了就整体保留（安全兜底）。
"""
import re

__all__ = ["trim_stack_sections"]


def _stack_match_terms(stack: str) -> list[str]:
    """生成用于匹配小节标题的候选词，按优先级：全名 > 框架名（首段）。

    只用「框架名」（fastapi/express/django/react/vue…）做兜底，**不用数据库后缀**
    （sqlite/postgresql）——否则 'fastapi+sqlite' 会因为共享 'sqlite' 误命中
    '### express+sqlite' / '### django+sqlite'，把本该删的小节也保留下来。
    """
    stack = (stack or "").strip().lower()
    terms: list[str] = []
    if stack:
        terms.append(stack)  # 全名优先，如 'fastapi+sqlite'
    framework = re.split(r"[+\s/]+", stack)[0] if stack else ""
    if framework and framework != stack:
        terms.append(framework)  # 框架名兜底，如 'fastapi'
    return terms


def trim_stack_sections(system_prompt: str, section_heading: str, stack: str) -> str:
    """在 `## <section_heading>` 区块内，只保留标题命中 stack 的 `### ` 小节。

    - section_heading：如「技术栈实现规范」。找不到该 `##` 区块则原样返回。
    - 命中规则：`### ` 标题（小写）包含 stack 全名，或包含其框架名（首段，如 fastapi）。
    - 若区块内没有任何 `### ` 小节、或没有命中任何小节：原样返回（不冒险删）。
    """
    terms = _stack_match_terms(stack)
    if not terms:
        return system_prompt

    # 定位 `## <heading>` 到下一个同级 `## ` 之间的区块
    sec_re = re.compile(rf"(^##\s+{re.escape(section_heading)}\s*$)", re.MULTILINE)
    m = sec_re.search(system_prompt)
    if not m:
        return system_prompt
    block_start = m.start()
    next_h2 = re.search(r"^##\s+(?!#)", system_prompt[m.end():], re.MULTILINE)
    block_end = m.end() + next_h2.start() if next_h2 else len(system_prompt)
    block = system_prompt[block_start:block_end]

    # 切出区块内每个 `### ` 小节
    parts = re.split(r"(^###\s+.*$)", block, flags=re.MULTILINE)
    if len(parts) < 3:  # 没有 ### 小节
        return system_prompt
    head = parts[0]  # ## 标题 + 小节前的引导文字
    subsections: list[tuple[str, str]] = []
    for i in range(1, len(parts), 2):
        subsections.append((parts[i], parts[i] + parts[i + 1] if i + 1 < len(parts) else parts[i]))

    kept = [full for title, full in subsections if any(t in title.lower() for t in terms)]
    if not kept:  # 没命中任何小节，安全兜底：不裁剪
        return system_prompt

    new_block = head + "".join(kept)
    return system_prompt[:block_start] + new_block + system_prompt[block_end:]
