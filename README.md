# AI 全栈工厂（AI Full-Stack Factory）

**输入一句需求，自动产出可运行的全栈应用** —— 一个由多个 AI 代理（各扮演软件开发角色）协作的自动化全栈开发流水线。无需人工干预，从自然语言需求到完整项目代码、文档、构建验证全自动完成。

## 核心特性

- **多角色 AI 协作**：需求分析 → 系统架构 → UI/UX 设计 → 前后端开发 → 构建验证 → 质量审查 → 文档生成，全部由 LLM 代理按 LangGraph 状态图编排执行
- **结构化契约通信**：所有角色通过单一 JSON 蓝图（`contract.py: ProjectBlueprint`）交互，角色间不做 markdown 反解析
- **双路线生成**：Web 应用（FastAPI + SQLite + React/Vite/TS）与 Python 应用（tkinter / pygame / CLI）两条生成路线
- **确定性质量闭环**：技术评审（规则化）+ LLM 质量评审（打分返工，keep-best 保留历史最优版）双回路，有硬上限防死循环
- **多重验证防坏产物**：构建安装验证、无头 GUI 构造冒烟、GUI 回调冒烟、功能探针实跑——把"编译过但跑不通"的 bug 挡在交付前
- **多服务商容错**：同一模型分配多家 API 中转，主模型失败自动切换 fallback，内置指数退避重试
- **实时进度官网**：FastAPI + SSE 流式推送每个角色的运行状态，支持断线重连补进度，生成完成可下载产物 zip
- **Docker 一键部署**：backend（Python + Node 双运行时）+ frontend（nginx 托管 + API 反代），密钥经 `.env` 注入不进镜像

## 架构

```
requirements_analyst → system_architect → [web | python] 分支

Web 分支：
  system_architect(blueprint JSON) → [uiux_designer ∥ backend_developer]
    → frontend_developer → build_verification → (design_enhance, 可选)
    → tech_lead → 质量评审 → 文档生成 → END

Python 分支：
  python_ui_designer → python_developer → python_build_verification → 质量评审 → END
```

- 编排框架：**LangGraph StateGraph**
- 角色间唯一通信介质：**ProjectBlueprint JSON**（`contract.py` 定义 schema 与校验）
- 质量评审回路：迭代打分至达标线（默认 85），硬上限 5 轮，keep-best 回灌防震荡

## 角色分工

| 角色 | 职责 | 主模型 |
|------|------|--------|
| requirements_analyst | 需求分析，产出 SRS 与架构摘要 | claude-sonnet-4-6 |
| system_architect | 架构设计，产出 Blueprint JSON | claude-opus-4-8 |
| uiux_designer | 前端视觉设计规范 | claude-sonnet-4-6 |
| backend_developer | 后端代码生成 | claude-sonnet-4-6 |
| frontend_developer | 前端两阶段生成（骨架 + 页面） | claude-sonnet-4-6 |
| design_enhance | 设计增强（可选节点） | claude-sonnet-4-6 |
| python_ui_designer / python_developer | Python 应用 UI 设计与开发 | claude-sonnet-4-6 / deepseek-v4-pro |
| tech_lead | 技术评审（确定性规则） | 无 LLM |
| quality_reviewer | LLM 质量评审打分 | claude-opus-4-8 |
| doc_writer | 技术文档生成 | claude-sonnet-4-6 |

模型分配与多服务商 fallback 配置见 `config.py`（`AGENT_MODELS` / `AGENT_MODEL_FALLBACKS`）。

## 快速开始

### 运行流水线（CLI）

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 配置密钥：复制 .env.example 为 .env 并填入各服务商 API key
cp .env.example .env

# 3. 跑一条需求
python main.py --user-input "做一个简单的博客系统，支持注册登录和文章发布"

# 从 txt 文件读取需求、自定义输出目录
python main.py --input-file req.txt --output-root my_output
```

产物输出到 `output/<项目名>/ai_fullstack/`，含完整前后端代码、启动脚本、文档与运行报告。

### 官网（生成器 Web UI）

```bash
# 后端（SSE 进度流）
python -m uvicorn app_server:app --port 8000

# 前端（另开终端）
cd website && npm install && npm run dev   # http://localhost:5174
```

### 测试（无 API 调用，CI 安全）

```bash
python -m pytest
```

### Docker 部署

```bash
docker compose up --build -d    # 打开 http://localhost:8080
```

详见 `DEPLOY.md`。

## 安全说明

- **API 密钥不硬编码、不进镜像**：全部经 `.env` 注入（`utils/llm.py` 从环境变量读取），`.env` 已被 `.gitignore` 排除
- 官网后端默认不鉴权（本机/局域网演示）；公网上线请在 `.env` 设置 `API_AUTH_KEY` 开启 `X-API-Key` 鉴权 + 一次性 `job_token` 防护
- 生成器对 `user_input` 做长度/大小限制，防止超大 payload 与无限循环

## 技术栈

Python 3.12 · LangGraph · FastAPI · SQLAlchemy · React 18 · Vite · TypeScript · Docker Compose

## License

[MIT](LICENSE) © 2026 xiaoren

## 目录结构

| 路径 | 说明 |
|------|------|
| `main.py` | CLI 入口 |
| `graph.py` | LangGraph 状态图编排与路由 |
| `state.py` / `contract.py` | 流水线状态 / 结构化蓝图契约 |
| `config.py` | 服务商配置、模型分配、开关 |
| `nodes/` | 每个 AI 角色一个节点文件 |
| `prompts/` | 各角色提示词模板（`# SYSTEM_PROMPT` / `# USER_PROMPT`） |
| `utils/` | LLM 调用封装、解析、文件写入、代码质量修复 |
| `app_server.py` | 官网后端（FastAPI + SSE） |
| `website/` | 官网前端（React + Vite） |
| `tests/` | 确定性回归测试（不调 API） |
