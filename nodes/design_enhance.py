"""Design Enhance: 在首次 build 通过后，使用 frontend-design 理念润色前端视觉设计。

触发条件：
- iteration == 0（首次通过）
- build_verification 通过
- app_type == "web"

设计原则（摘自 frontend-design SKILL.md）：
- 为每个项目选择独特的设计方向（博客≠电商≠管理后台）
- 只修改 CSS 变量、字体、配色、间距、动效
- 不改文件结构、不改 API 调用、不改组件名
- 避免通用 AI 美学（Inter 字体、紫色渐变、千篇一律的布局）
"""
from pathlib import Path

from config import AGENT_MODELS
from state import PipelineState
from utils.llm import call_llm
from utils.parser import parse_code_blocks

# frontend-design SKILL.md 核心设计哲学（中文摘要）
DESIGN_PHILOSOPHY = """
你是资深前端设计师，专注于为每个项目创造独特的视觉风格。

## 核心原则
1. **独特性**：每个项目都有自己的设计语言，博客≠电商≠管理后台
2. **大胆选择**：极简主义和极繁主义都可以，关键是有明确的美学方向
3. **避免 AI 通病**：不用 Inter/Roboto/Arial，不用紫色渐变，不用千篇一律的布局

## 设计重点
- **字体**：选择有特色的字体组合（如 Playfair Display + Source Sans Pro）
- **配色**：大胆的主色调 + 锐利的强调色，避免平淡均匀分布
- **动效**：关键时刻的精心编排（页面加载动画、悬停状态）
- **空间**：意外的布局、不对称、重叠、对角线流动、大量留白或控制密度
- **背景**：渐变网格、噪点纹理、几何图案、分层透明度、戏剧性阴影

## 实现约束
- **只修改 CSS**：变量、字体、配色、间距、动效、背景
- **不改结构**：不改文件名、组件名、className、API 调用
- **保持功能**：所有交互和数据流保持不变
"""


def _extract_project_context(state: PipelineState) -> str:
    """从 state 提取项目上下文，用于设计决策。"""
    blueprint = state.get("blueprint") or {}
    summary = blueprint.get("summary", "")
    tech_stack = blueprint.get("tech_stack") or {}
    app_type = tech_stack.get("app_type", "web")

    # 从 summary 推断项目类型和风格倾向
    context_lines = [
        f"项目类型：{app_type}",
        f"项目描述：{summary}",
    ]

    # 根据关键词推断设计方向
    summary_lower = summary.lower()
    if any(kw in summary_lower for kw in ["博客", "文章", "内容", "blog", "article"]):
        context_lines.append("设计方向建议：清爽、专业、适合长文阅读，强调排版和留白")
    elif any(kw in summary_lower for kw in ["电商", "商品", "购物", "shop", "product"]):
        context_lines.append("设计方向建议：活力、吸引眼球、强调商品展示，使用大胆配色")
    elif any(kw in summary_lower for kw in ["管理", "后台", "admin", "dashboard"]):
        context_lines.append("设计方向建议：专业、高效、信息密度高，使用深色主题或商务配色")
    elif any(kw in summary_lower for kw in ["社区", "论坛", "社交", "community", "forum"]):
        context_lines.append("设计方向建议：友好、温暖、鼓励互动，使用柔和配色和圆角")
    elif any(kw in summary_lower for kw in ["工具", "应用", "tool", "app"]):
        context_lines.append("设计方向建议：简洁、功能优先、减少干扰，使用极简风格")
    else:
        context_lines.append("设计方向建议：根据项目特点自由发挥，创造独特风格")

    return "\n".join(context_lines)


def _collect_frontend_code(state: PipelineState) -> str:
    """收集当前前端代码，用于设计增强。"""
    frontend_code = state.get("frontend_code", "")
    if not frontend_code:
        return ""

    # 解析代码块
    files = parse_code_blocks(frontend_code)

    # 只收集前端文件
    frontend_files = {
        path: content
        for path, content in files.items()
        if path.startswith("frontend/")
    }

    # 格式化为代码块
    code_blocks = []
    for path, content in sorted(frontend_files.items()):
        code_blocks.append(f"```typescript:{path}\n{content}\n```")

    return "\n\n".join(code_blocks)


def design_enhance_node(state: PipelineState) -> dict:
    """设计增强节点：在首次 build 通过后润色前端视觉设计。"""
    node_name = "design_enhance"

    # 只在首次通过时触发
    iteration = state.get("iteration", 0)
    if iteration != 0:
        print(f"[{node_name}] 跳过（iteration={iteration}，只在首次通过时触发）")
        return {}

    # 只处理 web 应用
    app_type = state.get("app_type", "")
    if app_type != "web":
        print(f"[{node_name}] 跳过（app_type={app_type}，只处理 web 应用）")
        return {}

    # 检查是否有前端代码
    frontend_code = state.get("frontend_code", "")
    if not frontend_code:
        print(f"[{node_name}] 跳过（无前端代码）")
        return {}

    print(f"[{node_name}] 开始...")

    # 提取项目上下文
    project_context = _extract_project_context(state)

    # 收集当前前端代码
    current_code = _collect_frontend_code(state)

    # 构建 prompt
    system_prompt = DESIGN_PHILOSOPHY

    user_prompt = f"""请润色以下前端代码的视觉设计。

{project_context}

## 当前代码
{current_code}

## 要求
1. 只修改 CSS 相关内容：
   - index.css 中的 CSS 变量（颜色、字体、间距、阴影、圆角等）
   - 可以添加新的 CSS 类和动画
   - 可以调整现有样式的细节

2. 不要修改：
   - 文件名和文件结构
   - 组件名和 className
   - TypeScript 类型定义
   - API 调用和数据流
   - 组件的 props 和事件处理

3. 输出格式（严格遵守）：
   - 必须使用代码块格式：```css:frontend/src/index.css
   - 只输出修改过的文件（通常只有 index.css）
   - 不要写解释文字，直接从第一个代码块开始

示例输出：
```css:frontend/src/index.css
:root {{
  --color-primary: #your-color;
  ...
}}
...
```

请开始设计增强。
"""

    try:
        enhanced_code = call_llm(
            model=AGENT_MODELS["design_enhance"],
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            role=node_name,
            max_retries=2,
            temperature=0.7,  # 提高创造性
            max_tokens=8000,
            timeout=180,
        )

        # 调试：保存原始输出
        debug_dir = Path(__file__).resolve().parent.parent / "logs" / node_name
        debug_dir.mkdir(parents=True, exist_ok=True)
        (debug_dir / "last_output.txt").write_text(enhanced_code, encoding="utf-8")

        # 解析增强后的代码
        enhanced_files = parse_code_blocks(enhanced_code)

        if not enhanced_files:
            print(f"[{node_name}] 未产出任何文件，保持原样")
            return {}

        # 合并到原有代码中（只替换修改过的文件）
        original_files = parse_code_blocks(frontend_code)
        for path, content in enhanced_files.items():
            if path in original_files:
                original_files[path] = content

        # 重新格式化为代码块文本
        enhanced_frontend_code = "\n\n".join(
            f"```typescript:{path}\n{content}\n```"
            for path, content in sorted(original_files.items())
        )

        print(f"[{node_name}] 完成，增强了 {len(enhanced_files)} 个文件")

        return {
            "frontend_code": enhanced_frontend_code,
            "design_enhanced": True,
        }

    except Exception as exc:
        print(f"[{node_name}] 失败：{exc}，保持原样")
        return {}
