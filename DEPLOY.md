# 部署说明（Docker Compose）

本机 / 局域网演示部署：前后端分离，nginx 反代 API，同域无跨域。

## 架构

```
浏览器 ──→ frontend 容器 (nginx :8080)
              ├─ /              静态官网 (React 构建产物，SPA 回退)
              └─ /generate /download /health
                      │ 反代 (proxy_buffering off，SSE 友好)
                      ▼
            backend 容器 (uvicorn :8000)
              └─ app_server.py → graph 流水线 (Python + Node)
                      └─ output_server/  ← 挂载到宿主，产物持久化
```

- **backend**：`Dockerfile.backend`。Python 3.12 + Node 20（`build_verification` 节点会跑
  `npm install` / `tsc` / `node --check` 验证生成的前端，故镜像必须带 Node）。
- **frontend**：`website/Dockerfile`。多阶段：node 构建静态文件 → nginx 托管 + 反代。
- API keys 通过 `.env`（`env_file`）注入 backend，不烤进镜像。

## 启动

前提：Docker Desktop 已启动；项目根有 `.env`（含 5 个 API key，见 `.env.example`）。

```bash
docker compose up --build -d      # 构建并后台启动
# 打开 http://localhost:8080
docker compose logs -f backend    # 看流水线日志
docker compose down               # 停止
```

首次构建较慢（装 Python 依赖 + npm ci）。之后访问 http://localhost:8080 ：
- 首页 / 案例页：静态内容，秒开
- 生成器页：输入需求 → 真实跑流水线 → SSE 实时进度 → 完成后可下载产物 zip

## 改公网上线（以后）

- `docker-compose.yml` 的 frontend `ports` 改成 `80:80`（或加 443 + 证书）
- nginx.conf 的 `server_name _` 换成真实域名
- backend 的 CORS（`app_server.py` 当前 `allow_origins=["*"]`）按需收紧
- 产物卷 `output_server` 建议定期清理或加 job 过期策略

## 本地非容器运行（开发）

```bash
# 后端
python -m uvicorn app_server:app --port 8000
# 前端（另开终端）
cd website && npm run dev      # http://localhost:5174，dev 模式自动连 localhost:8000
```
