import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  generateProject,
  reconnectProject,
  pipelineRoles,
  ROLE_LABELS,
  CancelledError,
  type GenMode,
  type GenerateResult,
  type ProgressEvent,
  type QualityEvent,
  type ReworkEvent,
} from "../services/generator";

export type RoleState = "idle" | "running" | "done";

export interface RoleRow {
  role: string;
  label: string;
  state: RoleState;
  elapsed_sec: number;
  total_tokens: number;
}

/** 质量评审一轮 / 一次返工的可见记录（按发生顺序累积，驱动「质量评审」面板）。 */
export interface QualityRow {
  kind: "review" | "rework";
  /** 评审轮次（review）或返工序号（rework）。 */
  round: number;
  label: string;          // 角色标签：评审为「质量评审」，返工为开发角色名
  score?: number;         // review 专有
  target?: number;        // review 专有
  outcome?: QualityEvent["outcome"];  // review 专有
  reworkLabel?: string;   // review 且 outcome=rework 时，下一步返工的角色名
}

const MODES: GenMode[] = ["web", "python"];

/** 重连失败后的自动重试次数与间隔：覆盖较长时间的网络中断（如 WiFi 掉线重连）。 */
const RECONNECT_MAX_RETRIES = 5;
const RECONNECT_RETRY_DELAY_MS = 4000;

function initialRows(mode: GenMode): RoleRow[] {
  return pipelineRoles(mode).map((role) => ({
    role,
    label: ROLE_LABELS[role] ?? role,
    state: "idle" as RoleState,
    elapsed_sec: 0,
    total_tokens: 0,
  }));
}

/** 单条模式的可见状态。 */
interface ModeData {
  input: string;
  rows: RoleRow[];
  running: boolean;
  result: GenerateResult | null;
  error: string | null;
  qualityRounds: QualityRow[];
}

function emptyMode(mode: GenMode): ModeData {
  return { input: "", rows: initialRows(mode), running: false, result: null, error: null, qualityRounds: [] };
}

/** 暴露给单个生成页的接口（已绑定到具体 mode）。 */
export interface GenerationSlice {
  mode: GenMode;
  input: string;
  setInput: (v: string) => void;
  rows: RoleRow[];
  running: boolean;
  result: GenerateResult | null;
  error: string | null;
  qualityRounds: QualityRow[];
  run: (input: string) => void;
  reset: () => void;
  canReset: boolean;
}

const GenerationContext = createContext<Record<GenMode, GenerationSlice> | null>(null);

/** sessionStorage key：存进行中/已完成 job 的句柄，刷新后据此重连或恢复结果（问题3）。 */
const STORAGE_KEY = (mode: GenMode) => `gen_job_${mode}`;

interface StoredJob {
  jobId: string;
  jobToken: string;
  input: string;
}

function loadStoredJob(mode: GenMode): StoredJob | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY(mode));
    return raw ? (JSON.parse(raw) as StoredJob) : null;
  } catch {
    return null;
  }
}

function saveStoredJob(mode: GenMode, job: StoredJob | null) {
  try {
    if (job) sessionStorage.setItem(STORAGE_KEY(mode), JSON.stringify(job));
    else sessionStorage.removeItem(STORAGE_KEY(mode));
  } catch {
    /* 隐私模式等场景 sessionStorage 不可用时忽略，仅退化为不持久 */
  }
}

/**
 * 全局生成状态：Web 与 Python 两条互相独立的生成流，各自的输入/进度/结果都存在这里，
 * 与具体页面的挂载/卸载解耦（切到案例页再切回来不会中断）。
 * 进行中/已完成的 job 句柄存 sessionStorage，刷新后自动重连后端回放进度或恢复结果。
 */
export function GenerationProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState<Record<GenMode, ModeData>>(() => ({
    web: emptyMode("web"),
    python: emptyMode("python"),
  }));
  // 每条模式各一个 AbortController（中断各自的 SSE 订阅）
  const abortRefs = useRef<Record<GenMode, AbortController | null>>({ web: null, python: null });

  const patchMode = useCallback((mode: GenMode, patch: Partial<ModeData>) => {
    setData((prev) => ({ ...prev, [mode]: { ...prev[mode], ...patch } }));
  }, []);

  const applyProgress = useCallback((mode: GenMode, e: ProgressEvent) => {
    setData((prev) => ({
      ...prev,
      [mode]: {
        ...prev[mode],
        rows: prev[mode].rows.map((r) =>
          r.role === e.role
            ? { ...r, state: e.status, elapsed_sec: e.elapsed_sec, total_tokens: e.total_tokens }
            : r
        ),
      },
    }));
  }, []);

  // 质量评审一轮完成：按 iteration 去重 upsert（重连回放历史时同一轮只留一条）。
  const applyQuality = useCallback((mode: GenMode, e: QualityEvent) => {
    setData((prev) => {
      const rounds = prev[mode].qualityRounds;
      const row: QualityRow = {
        kind: "review",
        round: e.iteration,
        label: ROLE_LABELS["quality_reviewer"] ?? "质量评审",
        score: e.score,
        target: e.target,
        outcome: e.outcome,
        reworkLabel: e.outcome === "rework" ? e.reworkLabel : "",
      };
      const idx = rounds.findIndex((r) => r.kind === "review" && r.round === e.iteration);
      const next = idx >= 0 ? rounds.map((r, i) => (i === idx ? row : r)) : [...rounds, row];
      return { ...prev, [mode]: { ...prev[mode], qualityRounds: next } };
    });
  }, []);

  // 一次返工开始：按 (kind, round) 去重 upsert。
  const applyRework = useCallback((mode: GenMode, e: ReworkEvent) => {
    setData((prev) => {
      const rounds = prev[mode].qualityRounds;
      const row: QualityRow = { kind: "rework", round: e.round, label: e.label };
      const idx = rounds.findIndex((r) => r.kind === "rework" && r.round === e.round && r.label === e.label);
      const next = idx >= 0 ? rounds.map((r, i) => (i === idx ? row : r)) : [...rounds, row];
      return { ...prev, [mode]: { ...prev[mode], qualityRounds: next } };
    });
  }, []);

  const setInput = useCallback(
    (mode: GenMode, v: string) => patchMode(mode, { input: v }),
    [patchMode]
  );

  const run = useCallback(
    (mode: GenMode, text: string) => {
      if (!text.trim() || data[mode].running) return;
      const controller = new AbortController();
      abortRefs.current[mode] = controller;
      patchMode(mode, {
        input: text,
        running: true,
        result: null,
        error: null,
        rows: initialRows(mode),
        qualityRounds: [],
      });

      generateProject(
        text,
        mode,
        (e) => applyProgress(mode, e),
        controller.signal,
        ({ jobId, jobToken }) => saveStoredJob(mode, { jobId, jobToken, input: text }),
        { onQuality: (e) => applyQuality(mode, e), onRework: (e) => applyRework(mode, e) }
      )
        .then((res) => {
          patchMode(mode, { result: res, running: false });
        })
        .catch((err) => {
          if (err instanceof DOMException && err.name === "AbortError") return;
          // 被新任务取代：静默收尾（新任务会自己驱动 UI），不弹错误、不清空
          if (err instanceof CancelledError) {
            patchMode(mode, { running: false });
            return;
          }
          console.error(err);
          patchMode(mode, {
            error: err instanceof Error ? err.message : "生成失败，请稍后重试。",
            running: false,
          });
          saveStoredJob(mode, null); // 失败的 job 不必再重连
        })
        .finally(() => {
          if (abortRefs.current[mode] === controller) abortRefs.current[mode] = null;
        });
    },
    [data, patchMode, applyProgress, applyQuality, applyRework]
  );

  const reset = useCallback(
    (mode: GenMode) => {
      abortRefs.current[mode]?.abort();
      abortRefs.current[mode] = null;
      saveStoredJob(mode, null);
      setData((prev) => ({ ...prev, [mode]: emptyMode(mode) }));
    },
    []
  );

  // 挂载时（含刷新后）尝试重连每条模式上次的 job：后端会回放全部历史事件，
  // 把进行中的进度补回；已完成的 job 回放到 done 即恢复结果。只跑一次。
  const reconnectedRef = useRef(false);

  // 重连一条模式的 job，失败时自动重试（最多 maxRetries 次）。
  // 关键：临时失败【不清句柄】——后端 job 仍在后台跑（events_log 持久、随时可回放），
  // 只要还能连回去进度就不丢。只有被新任务取代（CancelledError）才清句柄。
  // 这样一次 WiFi 抖动 / 短暂断网不会把跑了很久的生成清空（修「刷新后被重置」根因）。
  const attemptReconnect = useCallback(
    (mode: GenMode, stored: StoredJob, retriesLeft: number) => {
      const controller = new AbortController();
      abortRefs.current[mode] = controller;
      // 本次连接结束时是否要把 abortRef 清空。重试场景下保持非空，
      // 这样重试守卫 `abortRefs.current[mode] === controller` 仍成立。
      const releaseRef = () => {
        if (abortRefs.current[mode] === controller) abortRefs.current[mode] = null;
      };
      patchMode(mode, {
        input: stored.input,
        running: true,
        result: null,
        error: null,
        rows: initialRows(mode),
        qualityRounds: [],
      });

      reconnectProject(
        stored.jobId,
        stored.input,
        (e) => applyProgress(mode, e),
        controller.signal,
        stored.jobToken || undefined,
        { onQuality: (e) => applyQuality(mode, e), onRework: (e) => applyRework(mode, e) }
      )
        .then((res) => {
          saveStoredJob(mode, null); // 成功拿到结果，句柄使命完成
          patchMode(mode, { result: res, running: false });
          releaseRef();
        })
        .catch((err) => {
          if (err instanceof DOMException && err.name === "AbortError") return; // 被 reset/新任务 abort，ref 已被接管
          if (err instanceof CancelledError) {
            // 被新任务取代：清句柄、静默回到可重新生成的状态
            saveStoredJob(mode, null);
            patchMode(mode, { running: false, error: null, rows: initialRows(mode) });
            releaseRef();
            return;
          }
          // 连接中断：保留句柄。还有重试次数就自动延迟重连（后端会回放历史进度）。
          // 注意此处【不清 abortRef】——下面的重试守卫要靠它仍等于本 controller 才触发。
          if (retriesLeft > 0) {
            patchMode(mode, { running: true, error: null });
            console.warn(`[generation] 重连 ${mode} 中断，${RECONNECT_RETRY_DELAY_MS}ms 后自动重试（剩 ${retriesLeft} 次）`);
            setTimeout(() => {
              if (abortRefs.current[mode] === controller) {
                attemptReconnect(mode, stored, retriesLeft - 1);
              }
            }, RECONNECT_RETRY_DELAY_MS);
            return;
          }
          // 重试用尽仍连不上：解除 running 并提示可手动重连，但【仍保留句柄】，
          // 让用户刷新或点重连还能连回后台仍在跑的 job。
          patchMode(mode, {
            running: false,
            error: "连接中断，进行中的生成可能仍在后台运行。请检查网络后刷新页面重连。",
            rows: initialRows(mode),
          });
          console.warn(`[generation] 重连 ${mode} job 多次失败：`, err);
          releaseRef();
        });
    },
    [patchMode, applyProgress]
  );

  useEffect(() => {
    if (reconnectedRef.current) return;
    reconnectedRef.current = true;
    for (const mode of MODES) {
      const stored = loadStoredJob(mode);
      if (stored) attemptReconnect(mode, stored, RECONNECT_MAX_RETRIES);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  const slices: Record<GenMode, GenerationSlice> = {
    web: makeSlice("web"),
    python: makeSlice("python"),
  };

  function makeSlice(mode: GenMode): GenerationSlice {
    const m = data[mode];
    return {
      mode,
      input: m.input,
      setInput: (v: string) => setInput(mode, v),
      rows: m.rows,
      running: m.running,
      result: m.result,
      error: m.error,
      qualityRounds: m.qualityRounds,
      run: (text: string) => run(mode, text),
      reset: () => reset(mode),
      canReset: !!abortRefs.current[mode],
    };
  }

  return <GenerationContext.Provider value={slices}>{children}</GenerationContext.Provider>;
}

export function useGeneration(mode: GenMode): GenerationSlice {
  const ctx = useContext(GenerationContext);
  if (!ctx) throw new Error("useGeneration 必须在 GenerationProvider 内使用");
  return ctx[mode];
}


