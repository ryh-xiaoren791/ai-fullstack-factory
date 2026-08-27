import { Link } from "react-router-dom";
import { downloadUrl, SAMPLE_PROMPTS, type GenMode } from "../services/generator";
import { useGeneration, type QualityRow } from "../context/GenerationContext";

const MODE_META: Record<GenMode, { kicker: string; title: string; placeholder: string; blurb: string }> = {
  web: {
    kicker: "输入需求 · 观察流水线",
    title: "Web 程序生成",
    placeholder:
      "用一句话描述你想要的 Web 项目，例如：做一个博客系统，支持注册登录和文章发布",
    blurb:
      "FastAPI + React + SQLite 全栈。需求分析、系统架构、UI 设计、前后端开发、质量审查七个角色协作。",
  },
  python: {
    kicker: "输入需求 · 观察流水线",
    title: "Python 程序生成",
    placeholder:
      "用一句话描述你想要的桌面/工具程序，例如：做一个番茄钟计时器，支持工作休息切换和提醒",
    blurb:
      "tkinter / pygame 桌面程序。需求分析、Python UI 设计、代码开发三个角色协作，自动选库并附带一键启动脚本。",
  },
};

export default function GeneratorPage({ mode }: { mode: GenMode }) {
  const { input, setInput, rows, running, result, error, qualityRounds, run, reset, canReset } = useGeneration(mode);
  const meta = MODE_META[mode];
  const samples = SAMPLE_PROMPTS[mode];

  return (
    <>
      <section className="container" style={{ paddingTop: "3rem", paddingBottom: "2rem" }}>
        <p className="label mb-2">{meta.kicker}</p>
        <h1 className="section-title">{meta.title}</h1>
      </section>

      <section className="container" style={{ paddingBottom: "4rem" }}>
        <div className="grid-12">
          {/* 输入区 */}
          <div className="section-label">
            <label className="label mb-2" htmlFor="prompt-input">需求输入</label>
          </div>
          <div className="section-content">
            <textarea
              id="prompt-input"
              className="prompt-input"
              placeholder={meta.placeholder}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              disabled={running}
              rows={3}
            />
            <div className="flex gap-1 flex-wrap mt-2">
              {samples.map((p) => (
                <button
                  key={p}
                  className="sample-chip"
                  onClick={() => setInput(p)}
                  disabled={running}
                >
                  {p.length > 18 ? p.slice(0, 18) + "…" : p}
                </button>
              ))}
            </div>
            <div className="flex gap-2 mt-4">
              <button className="btn btn-primary" onClick={() => run(input)} disabled={running || !input.trim()}>
                {running ? "生成中…" : "开始生成 →"}
              </button>
              <button className="btn" onClick={reset} disabled={running && !canReset}>
                重置
              </button>
            </div>
            <p className="label mt-4" style={{ textTransform: "none", letterSpacing: 0, color: "var(--color-text-muted)" }}>
              {meta.blurb} 连接后端时实时驱动真实生成；切换页面或刷新都不会中断进行中的生成。
            </p>
          </div>
        </div>

        {/* 流水线进度 */}
        <div className="grid-12 mt-6">
          <div className="section-label">
            <p className="label mb-2">流水线</p>
          </div>
          <div className="section-content">
            <div className="pipeline">
              {rows.map((r, i) => (
                <div key={r.role} className={`pipeline-row pipeline-${r.state}`}>
                  <span className="label mono pipeline-no">{String(i + 1).padStart(2, "0")}</span>
                  <span className="pipeline-label">{r.label}</span>
                  <span className="pipeline-status mono">
                    {r.state === "idle" && "待运行"}
                    {r.state === "running" && "运行中…"}
                    {r.state === "done" && `${r.elapsed_sec}s · ${r.total_tokens.toLocaleString()} tok`}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* 质量评审与迭代返工：逐轮显示打分与返工，让用户看到迭代优化真的在发生 */}
        {qualityRounds.length > 0 && (
          <div className="grid-12 mt-6">
            <div className="section-label">
              <p className="label mb-2">质量评审与返工</p>
            </div>
            <div className="section-content">
              <div className="pipeline">
                {qualityRounds.map((q, i) => (
                  <QualityRowView key={`${q.kind}-${q.round}-${q.label}-${i}`} q={q} />
                ))}
              </div>
            </div>
          </div>
        )}

        {/* 错误提示 */}
        {error && (
          <div className="grid-12 mt-6" role="alert">
            <div className="section-label">
              <p className="label mb-2">出错了</p>
            </div>
            <div className="section-content">
              <div className="card" style={{ borderColor: "var(--color-danger, #d33)" }}>
                <p className="label mb-2" style={{ color: "var(--color-danger, #d33)" }}>生成失败</p>
                <p style={{ margin: 0 }}>{error}</p>
                <div className="flex gap-2 mt-4">
                  <button className="btn btn-primary" onClick={() => run(input)} disabled={running || !input.trim()}>
                    重试
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 结果 */}
        {result && (
          <div className="grid-12 mt-6">
            <div className="section-label">
              <p className="label mb-2">结果</p>
            </div>
            <div className="section-content">
              <div className="card">
                <p className="label mb-2 accent">生成完成</p>
                <h3 className="headline mb-4">{result.matchedCase.user_input}</h3>
                <div className="flex gap-4 flex-wrap mono">
                  <ResultStat label="技术栈" value={result.matchedCase.app_framework} />
                  <ResultStat label="总耗时" value={`${result.totalElapsed}s`} />
                  <ResultStat label="总 token" value={result.totalTokens.toLocaleString()} />
                  <ResultStat label="文件数" value={String(result.fileCount)} />
                </div>
                <div className="flex gap-2 mt-4 flex-wrap">
                  {result.jobId && (
                    <a className="btn btn-primary" href={downloadUrl(result.jobId)}>
                      下载产物 ↓
                    </a>
                  )}
                  <Link to="/cases" className="btn">
                    查看更多案例 →
                  </Link>
                </div>
              </div>
            </div>
          </div>
        )}
      </section>
    </>
  );
}

function ResultStat({ label, value }: { label: string; value: string }) {
  return (
    <div style={{ minWidth: "7rem" }}>
      <div style={{ fontSize: "1.125rem", fontWeight: 700 }}>{value}</div>
      <div className="label">{label}</div>
    </div>
  );
}

/** 单行质量记录：评审轮（带分数与达标/返工结论）或返工行。 */
function QualityRowView({ q }: { q: QualityRow }) {
  if (q.kind === "rework") {
    // round=0 是评审前的「构建返工」（构建验证发现问题，回开发角色重做一次）；
    // round>=1 是质量评审某轮未达标触发的返工。
    const reworkText = q.round === 0 ? `${q.label}（构建返工）` : `${q.label}（返工 ${q.round}）`;
    return (
      <div className="pipeline-row pipeline-running">
        <span className="label mono pipeline-no">↻</span>
        <span className="pipeline-label">{reworkText}</span>
        <span className="pipeline-status mono">返工中…</span>
      </div>
    );
  }
  const passed = q.outcome === "passed";
  const stopped = passed || q.outcome === "max_reached";
  const state = stopped ? "done" : "running";
  let status: string;
  if (passed) status = `${q.score}/${q.target} 分 · 达标放行 ✓`;
  else if (q.outcome === "max_reached") status = `${q.score}/${q.target} 分 · 到轮次上限放行`;
  else status = `${q.score}/${q.target} 分 · 未达标，返工${q.reworkLabel || ""} ✗`;
  return (
    <div className={`pipeline-row pipeline-${state}`}>
      <span className="label mono pipeline-no">{passed ? "✓" : "✗"}</span>
      <span className="pipeline-label">{q.label} 第 {q.round} 轮</span>
      <span className="pipeline-status mono">{status}</span>
    </div>
  );
}
