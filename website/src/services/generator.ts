/**
 * 生成器服务层 —— 接真后端 SSE，带降级回退，支持刷新重连。
 *
 * 真实路径：POST /generate（带 app_type）拿 job_id → EventSource 订阅
 *   /generate/{id}/stream。后端在节点开始时推 status=running、完成时推 status=done，
 *   这里直接转发，不再自己合成两段。
 * 重连路径：刷新后用已存的 job_id 重新订阅同一条流，后端会回放全部历史事件，
 *   把进行中/已完成的进度完整补回。
 * 回退路径：后端不可用（未部署 / 网络失败）时，自动用真实案例数据（cases.json）回放，
 *   保证纯静态部署也能演示。
 */
import casesData from "../data/cases.json";
import type { CasesData, GeneratedCase } from "../data/types";

const data = casesData as CasesData;

/** 后端地址：开发期默认本地 8000；生产走同域（反代），可用 VITE_API_BASE 覆盖。 */
const API_BASE: string =
  (import.meta.env.VITE_API_BASE as string | undefined) ||
  (import.meta.env.DEV ? "http://localhost:8000" : "");

/** 生成模式：Web 应用 / Python 桌面程序，对应两个独立的生成页与各自的角色序列。 */
export type GenMode = "web" | "python";

/** 模式 → 后端 app_type。Python 页固定走桌面 GUI 路线（跳过 RA 的类型猜测）。 */
const MODE_TO_APP_TYPE: Record<GenMode, string> = {
  web: "web",
  python: "python_gui",
};

/** 各模式的流水线角色顺序（与后端 graph.py 路线 + app_server NODE_TO_ROLE 对齐）。 */
const WEB_PIPELINE_ROLES = [
  "requirements_analyst",
  "system_architect",
  "uiux_designer",
  "backend_developer",
  "frontend_developer",
  "design_enhance",
  "tech_lead",
  "quality_reviewer",
  "doc_writer",
] as const;

const PYTHON_PIPELINE_ROLES = [
  "requirements_analyst",
  "system_architect",
  "python_ui_designer",
  "python_developer",
  "quality_reviewer",
  "doc_writer",
] as const;

export function pipelineRoles(mode: GenMode): readonly string[] {
  return mode === "python" ? PYTHON_PIPELINE_ROLES : WEB_PIPELINE_ROLES;
}

export const ROLE_LABELS: Record<string, string> = {
  requirements_analyst: "需求分析",
  system_architect: "系统架构",
  uiux_designer: "UI 设计",
  backend_developer: "后端开发",
  frontend_developer: "前端开发",
  design_enhance: "设计增强",
  tech_lead: "质量审查",
  python_ui_designer: "Python UI 设计",
  python_developer: "Python 开发",
  quality_reviewer: "质量评审",
  doc_writer: "文档生成",
};

export interface ProgressEvent {
  role: string;
  label: string;
  status: "running" | "done";
  elapsed_sec: number;
  total_tokens: number;
}

/** 质量评审一轮的结果（每轮一条，不去重）。outcome 决定展示成「✗ 返工」还是「✓ 达标放行」。 */
export interface QualityEvent {
  iteration: number;
  score: number;
  target: number;
  outcome: "passed" | "max_reached" | "rework";
  /** outcome=rework 时本轮将返工的开发角色（用于展示「返工 后端开发」标签）。 */
  reworkRole: string;
  reworkLabel: string;
  elapsed_sec: number;
  total_tokens: number;
}

/** 一次质量返工开始（评审未达标后重跑某个开发角色）。 */
export interface ReworkEvent {
  role: string;
  label: string;
  round: number;
}

/** 质量轮次相关回调：评审完成（quality）/ 返工开始（rework）。可选，不传则忽略这两类事件。 */
export interface QualityCallbacks {
  onQuality?: (e: QualityEvent) => void;
  onRework?: (e: ReworkEvent) => void;
}

export interface GenerateResult {
  matchedCase: GeneratedCase;
  totalElapsed: number;
  totalTokens: number;
  fileCount: number;
  /** 真实后端运行时的产物下载 id；回退演示模式下为空。 */
  jobId?: string;
}

/** 后端创建 job 后立即回传，供上层持久化以便刷新重连。 */
export interface JobHandle {
  jobId: string;
  jobToken: string;
}

/** 被新任务取代（后端取消）时抛出，区别于真正的失败：上层应静默清理，不弹错误条。 */
export class CancelledError extends Error {
  constructor(message = "已被新的生成任务取代。") {
    super(message);
    this.name = "CancelledError";
  }
}

/** 按需求文本挑选最贴近的真实案例（关键词重合度），用于回退演示与结果兜底。 */
function pickCase(input: string): GeneratedCase {
  const text = input.trim();
  if (!text) return data.cases[0];
  let best = data.cases[0];
  let bestScore = -1;
  for (const c of data.cases) {
    let score = 0;
    for (const ch of new Set(text)) {
      if (ch.trim() && c.user_input.includes(ch)) score += 1;
    }
    if (score > bestScore) {
      bestScore = score;
      best = c;
    }
  }
  return best;
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** SSE 断线后允许浏览器自动重连的最长宽限期（毫秒）。超时仍未恢复才判定连接失败。 */
const RECONNECT_GRACE_MS = 90_000;

/** 拼接 SSE 订阅地址（鉴权开启时带 job_token）。 */
function streamUrl(jobId: string, jobToken?: string): string {
  const base = `${API_BASE}/generate/${jobId}/stream`;
  return jobToken ? `${base}?token=${encodeURIComponent(jobToken)}` : base;
}

/**
 * 运行一次生成。优先调真后端 SSE，失败时自动回退到案例回放。
 * @param input 用户需求文本
 * @param mode  生成模式（web / python），决定后端 app_type 与角色序列
 * @param onProgress 每个角色 running / done 时回调
 * @param signal 可选的中断信号
 * @param onJobCreated 后端创建 job 后立即回调（供持久化重连用）
 */
export async function generateProject(
  input: string,
  mode: GenMode,
  onProgress: (e: ProgressEvent) => void,
  signal?: AbortSignal,
  onJobCreated?: (h: JobHandle) => void,
  quality?: QualityCallbacks
): Promise<GenerateResult> {
  try {
    return await runViaBackend(input, mode, onProgress, signal, onJobCreated, quality);
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    // 后端不可用：回退到演示回放，保证页面始终能用
    console.warn("[generator] 后端不可用，回退到演示模式：", err);
    return await runViaReplay(input, mode, onProgress, signal, quality);
  }
}

/** 真实路径：POST /generate 创建 job → 订阅其 SSE 流。 */
async function runViaBackend(
  input: string,
  mode: GenMode,
  onProgress: (e: ProgressEvent) => void,
  signal?: AbortSignal,
  onJobCreated?: (h: JobHandle) => void,
  quality?: QualityCallbacks
): Promise<GenerateResult> {
  const resp = await fetch(`${API_BASE}/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_input: input, app_type: MODE_TO_APP_TYPE[mode] }),
    signal,
  });
  if (!resp.ok) throw new Error(`POST /generate 失败：${resp.status}`);
  const { job_id: jobId, job_token: jobToken } = (await resp.json()) as {
    job_id: string;
    job_token: string;
  };
  onJobCreated?.({ jobId, jobToken: jobToken || "" });
  return await subscribeToJob(jobId, input, onProgress, signal, jobToken || undefined, quality);
}

/**
 * 重连已有 job：刷新后用存下的 job_id 重新订阅，后端回放全部历史事件。
 * 与首次运行不同，重连失败不回退到演示数据，而是直接抛错让上层清理状态。
 */
export async function reconnectProject(
  jobId: string,
  input: string,
  onProgress: (e: ProgressEvent) => void,
  signal?: AbortSignal,
  jobToken?: string,
  quality?: QualityCallbacks
): Promise<GenerateResult> {
  return await subscribeToJob(jobId, input, onProgress, signal, jobToken, quality);
}

/** 订阅一条 job 的 SSE 流，把 running/done 事件转发给 onProgress，done 时 resolve。
 *
 * 韧性：EventSource 在网络抖动（如 WiFi 短暂掉线）时会触发 onerror，但浏览器原生会
 * 自动重连。后端用 events_log + 游标，重连后会从头回放全部历史，进度不会丢。因此这里
 * **不再一遇 onerror 就判失败**——而是给一段宽限期让连接自愈；只有持续断开超过
 * RECONNECT_GRACE_MS 仍未恢复，才真正判定失败。这样卡在长节点（python_developer 可达
 * 数分钟）时一次网络抖动不会把跑了很久的生成清空。
 */
function subscribeToJob(
  jobId: string,
  input: string,
  onProgress: (e: ProgressEvent) => void,
  signal?: AbortSignal,
  jobToken?: string,
  quality?: QualityCallbacks
): Promise<GenerateResult> {
  return new Promise<GenerateResult>((resolve, reject) => {
    const es = new EventSource(streamUrl(jobId, jobToken));
    let settled = false;
    let graceTimer: ReturnType<typeof setTimeout> | null = null;

    const clearGrace = () => {
      if (graceTimer !== null) {
        clearTimeout(graceTimer);
        graceTimer = null;
      }
    };
    const cleanup = () => {
      clearGrace();
      es.close();
      signal?.removeEventListener("abort", onAbort);
    };
    const onAbort = () => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(new DOMException("aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });

    // 连接（或重连）成功打开：取消正在倒计时的失败判定。
    es.onopen = () => {
      clearGrace();
    };

    es.onmessage = (msg) => {
      // 收到任何数据都说明连接是活的，取消失败倒计时
      clearGrace();
      const ev = JSON.parse(msg.data) as Record<string, unknown>;
      const type = ev.type as string;

      if (type === "node") {
        const role = ev.role as string;
        onProgress({
          role,
          label: (ev.label as string) ?? ROLE_LABELS[role] ?? role,
          status: (ev.status as "running" | "done") ?? "done",
          elapsed_sec: (ev.elapsed_sec as number) ?? 0,
          total_tokens: (ev.total_tokens as number) ?? 0,
        });
      } else if (type === "quality") {
        quality?.onQuality?.({
          iteration: (ev.iteration as number) ?? 1,
          score: (ev.score as number) ?? 0,
          target: (ev.target as number) ?? 90,
          outcome: (ev.outcome as QualityEvent["outcome"]) ?? "passed",
          reworkRole: (ev.rework_role as string) ?? "",
          reworkLabel: ROLE_LABELS[(ev.rework_role as string) ?? ""] ?? "",
          elapsed_sec: (ev.elapsed_sec as number) ?? 0,
          total_tokens: (ev.total_tokens as number) ?? 0,
        });
      } else if (type === "rework") {
        const role = ev.role as string;
        quality?.onRework?.({
          role,
          label: (ev.label as string) ?? ROLE_LABELS[role] ?? role,
          round: (ev.round as number) ?? 1,
        });
      } else if (type === "done") {
        settled = true;
        cleanup();
        const fallback = pickCase(input);
        resolve({
          matchedCase: {
            ...fallback,
            user_input: input,
            app_type: (ev.app_type as string) || fallback.app_type,
            app_framework: (ev.app_framework as string) || fallback.app_framework,
          },
          totalElapsed: (ev.total_elapsed_sec as number) ?? 0,
          totalTokens: (ev.total_tokens as number) ?? 0,
          fileCount: (ev.file_count as number) ?? 0,
          jobId,
        });
      } else if (type === "error") {
        settled = true;
        cleanup();
        reject(new Error((ev.message as string) || "后端生成失败"));
      } else if (type === "cancelled") {
        // 被新任务取代：不是错误，用专门的标记让上层静默处理（不弹错误条）
        settled = true;
        cleanup();
        reject(new CancelledError((ev.message as string) || "已被新的生成任务取代。"));
      }
    };

    // onerror：可能是临时抖动（浏览器会自动重连），也可能是永久断开。
    // 不立即判失败——启动一个宽限计时器，期间若 onopen/onmessage 到达会取消它（说明已自愈）；
    // 只有超过宽限期仍未恢复才真正 reject。EventSource.CLOSED 表示浏览器已放弃重连，立即判失败。
    es.onerror = () => {
      if (settled) return;
      if (es.readyState === EventSource.CLOSED) {
        // 浏览器不会再自动重连了（如服务端彻底不可达）：立即判失败
        settled = true;
        cleanup();
        reject(new Error("SSE 连接中断"));
        return;
      }
      // CONNECTING：浏览器正在自动重连。给一段宽限期等它恢复。
      if (graceTimer === null) {
        graceTimer = setTimeout(() => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(new Error("SSE 连接中断（重连超时）"));
        }, RECONNECT_GRACE_MS);
      }
    };
  });
}

/** 回退路径：用真实案例数据回放进度（后端不可用时）。
 * 演示回放不包含质量评审循环，故 quality 回调在此忽略（仅为与 generateProject 签名对齐）。 */
async function runViaReplay(
  input: string,
  mode: GenMode,
  onProgress: (e: ProgressEvent) => void,
  signal?: AbortSignal,
  _quality?: QualityCallbacks
): Promise<GenerateResult> {
  const matched = pickCase(input);
  const roleMap = new Map(matched.roles.map((r) => [r.role, r]));

  for (const role of pipelineRoles(mode)) {
    if (signal?.aborted) throw new DOMException("aborted", "AbortError");
    // 后端把 frontend 合并成 frontend_developer，案例数据里可能是 scaffold/pages，取其一即可
    const metric =
      roleMap.get(role) ??
      roleMap.get("frontend_developer_scaffold") ??
      roleMap.get("frontend_developer_pages");
    onProgress({ role, label: ROLE_LABELS[role] ?? role, status: "running", elapsed_sec: 0, total_tokens: 0 });
    await sleep(role === "design_enhance" ? 600 : 900);
    if (signal?.aborted) throw new DOMException("aborted", "AbortError");
    onProgress({
      role,
      label: ROLE_LABELS[role] ?? role,
      status: "done",
      elapsed_sec: metric?.elapsed_sec ?? 0,
      total_tokens: metric?.total_tokens ?? 0,
    });
  }

  return {
    matchedCase: matched,
    totalElapsed: matched.elapsed_sec,
    totalTokens: matched.total_tokens,
    fileCount: matched.file_count,
  };
}

/** 产物下载地址（仅真实后端运行后可用）。 */
export function downloadUrl(jobId: string, jobToken?: string): string {
  const base = `${API_BASE}/download/${jobId}`;
  return jobToken ? `${base}?token=${encodeURIComponent(jobToken)}` : base;
}

/** 各模式预置的需求示例，供用户一键填充。 */
export const SAMPLE_PROMPTS: Record<GenMode, string[]> = {
  web: [
    "做一个博客系统，支持注册登录和文章发布",
    "做一个个人记账本，支持收入支出记录、分类管理、月度统计",
    "做一个待办事项应用，支持优先级和完成状态",
    "做一个在线投票系统，支持创建投票和实时结果展示",
  ],
  python: [
    "做一个番茄钟计时器，支持工作/休息切换和计时提醒",
    "做一个五子棋游戏，支持人机对战和悔棋",
    "做一个图片批量重命名工具，支持按规则重命名",
    "做一个简易记事本，支持新建、编辑、保存文本文件",
  ],
};
