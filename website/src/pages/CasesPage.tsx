import { useEffect, useMemo, useRef, useState } from "react";
import casesData from "../data/cases.json";
import type { CasesData, GeneratedCase } from "../data/types";

const data = casesData as CasesData;

type Filter = "all" | "web" | "python";

export default function CasesPage() {
  const [filter, setFilter] = useState<Filter>("all");
  const [active, setActive] = useState<GeneratedCase | null>(null);

  const cases = useMemo(() => {
    if (filter === "all") return data.cases;
    if (filter === "web") return data.cases.filter((c) => c.app_type === "web");
    return data.cases.filter((c) => c.app_type !== "web");
  }, [filter]);

  return (
    <>
      <section className="container" style={{ paddingTop: "3rem", paddingBottom: "2rem" }}>
        <p className="label mb-2">{data.stats.total_cases} 个真实案例</p>
        <h1 className="section-title">案例展示</h1>
        <div className="flex gap-2 mt-4">
          {(["all", "web", "python"] as Filter[]).map((f) => (
            <button
              key={f}
              className={`btn${filter === f ? " btn-primary" : ""}`}
              onClick={() => setFilter(f)}
            >
              {f === "all" ? "全部" : f === "web" ? "Web" : "Python"}
            </button>
          ))}
        </div>
      </section>

      <section className="container" style={{ paddingBottom: "4rem" }}>
        <div
          className="grid-12"
          style={{ gap: "1px", background: "var(--color-border)", border: "1px solid var(--color-border)" }}
        >
          {cases.map((c, i) => (
            <button
              key={`${c.app_type}-${c.user_input}`}
              className="case-cell"
              onClick={() => setActive(c)}
              style={{
                gridColumn: "span 4",
                background: "var(--color-bg-primary)",
                padding: "1.75rem",
                textAlign: "left",
                border: "none",
                transition: "var(--transition)",
              }}
            >
              <div className="flex justify-between items-baseline mb-2">
                <span className="label mono">{String(i + 1).padStart(2, "0")}</span>
                <span className="label">{c.app_type === "web" ? "WEB" : "PYTHON"}</span>
              </div>
              <h3 className="headline mb-2" style={{ fontSize: "1.25rem" }}>
                {c.user_input.length > 40 ? c.user_input.slice(0, 40) + "…" : c.user_input}
              </h3>
              <div className="flex gap-4 mono" style={{ fontSize: "0.875rem", color: "var(--color-text-muted)" }}>
                <span>{c.elapsed_sec}s</span>
                <span>{(c.total_tokens / 1000).toFixed(1)}k tok</span>
                <span>{c.file_count} 文件</span>
              </div>
            </button>
          ))}
        </div>
      </section>

      {active && <CaseDetail c={active} onClose={() => setActive(null)} />}
    </>
  );
}

function CaseDetail({ c, onClose }: { c: GeneratedCase; onClose: () => void }) {
  const maxTokens = Math.max(...c.roles.map((r) => r.total_tokens), 1);
  const modalRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  // Esc 关闭 + 打开时把焦点移入弹窗 + 在弹窗内做简单焦点陷阱（Tab 不逃逸到背景）
  useEffect(() => {
    closeRef.current?.focus();
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
        return;
      }
      if (e.key !== "Tab" || !modalRef.current) return;
      const focusable = modalRef.current.querySelectorAll<HTMLElement>(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
      );
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal"
        ref={modalRef}
        role="dialog"
        aria-modal="true"
        aria-label={`案例详情：${c.user_input}`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex justify-between items-baseline mb-4">
          <span className="label">{c.app_framework}</span>
          <button ref={closeRef} className="btn" onClick={onClose} style={{ padding: "0.5rem 1rem" }}>
            关闭 ✕
          </button>
        </div>
        <h2 className="headline mb-4">{c.user_input}</h2>
        <div className="flex gap-4 flex-wrap mb-4 mono">
          <Metric label="总耗时" value={`${c.elapsed_sec}s`} />
          <Metric label="总 token" value={c.total_tokens.toLocaleString()} />
          <Metric label="调用次数" value={String(c.total_calls)} />
          <Metric label="文件数" value={String(c.file_count)} />
        </div>
        <hr className="divider mb-4" />
        <p className="label mb-2">各角色 token 消耗</p>
        <div className="flex flex-col gap-2">
          {c.roles.map((r) => (
            <div key={r.role}>
              <div className="flex justify-between mono" style={{ fontSize: "0.875rem" }}>
                <span>{r.label}</span>
                <span style={{ color: "var(--color-text-muted)" }}>
                  {r.total_tokens.toLocaleString()} tok · {r.elapsed_sec}s
                </span>
              </div>
              <div className="bar-track">
                <div className="bar-fill" style={{ width: `${(r.total_tokens / maxTokens) * 100}%` }} />
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div style={{ minWidth: "6rem" }}>
      <div className="accent" style={{ fontSize: "1.5rem", fontWeight: 900 }}>
        {value}
      </div>
      <div className="label">{label}</div>
    </div>
  );
}
