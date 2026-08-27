import { Link } from "react-router-dom";
import casesData from "../data/cases.json";
import type { CasesData } from "../data/types";

const data = casesData as CasesData;

const CAPABILITIES = [
  {
    no: "01",
    title: "全自动 · 零干预",
    desc: "从一句话需求到可运行项目，全程无人工介入。失败自动重试、自动降级，验证不过自动返工。",
  },
  {
    no: "02",
    title: "高质量产物",
    desc: "代码可直接运行。前端含 loading / error / 空状态三态，后端路由完整无假数据，附带一键启动脚本。",
  },
  {
    no: "03",
    title: "通用技术栈",
    desc: "支持 Web 应用（FastAPI + React）、桌面 GUI（tkinter / pygame）、命令行脚本，技术栈不硬编码。",
  },
  {
    no: "04",
    title: "模型可配置",
    desc: "每个角色独立配置模型，支持多 provider（Claude / GPT / DeepSeek 等），主模型失败自动切 fallback。",
  },
  {
    no: "05",
    title: "可观测",
    desc: "每次运行输出各角色的耗时与 token 消耗，方便对比不同模型的性价比与速度。",
  },
  {
    no: "06",
    title: "模糊需求补全",
    desc: "只说「做一个博客平台」也能跑，系统自动参考行业标准补全功能模块。",
  },
];

export default function HomePage() {
  const { stats } = data;
  return (
    <>
      {/* Hero */}
      <section className="container" style={{ paddingTop: "4rem", paddingBottom: "4rem" }}>
        <p className="label mb-2">多 AI 角色 · 全栈代码生成</p>
        <h1 className="hero-title">
          一句话
          <br />
          <span className="accent">生成项目</span>
        </h1>
        <div className="grid-12 mt-6">
          <div className="section-label" />
          <div className="section-content">
            <p className="body-text" style={{ maxWidth: "44rem" }}>
              输入一句话需求，多个 AI 角色协作完成需求分析、架构设计、前后端开发与质量审查，
              产出一个可直接运行、可演示交付的完整软件项目。
            </p>
            <div className="flex gap-2 mt-4 flex-wrap">
              <Link to="/generator/web" className="btn btn-primary">
                Web 生成 →
              </Link>
              <Link to="/generator/python" className="btn btn-primary">
                Python 生成 →
              </Link>
              <Link to="/cases" className="btn">
                查看案例
              </Link>
            </div>
          </div>
        </div>
      </section>

      {/* 指标亮点 */}
      <section className="section">
        <div className="container grid-12">
          <div className="section-label label">实测数据</div>
          <div className="section-content">
            <div className="flex gap-4 flex-wrap">
              <Stat value={String(stats.total_cases)} label="已生成案例" />
              <Stat value={String(stats.web_cases)} label="Web 应用" />
              <Stat value={String(stats.python_cases)} label="Python 应用" />
              <Stat value={`${stats.avg_elapsed_sec}s`} label="平均耗时" />
            </div>
          </div>
        </div>
      </section>

      {/* 六大能力 */}
      <section className="section">
        <div className="container grid-12">
          <div className="section-label label">核心能力</div>
          <div className="section-content">
            <h2 className="section-title mb-4">六个维度</h2>
            <div className="grid-12" style={{ gap: "1px", background: "var(--color-border)", border: "1px solid var(--color-border)" }}>
              {CAPABILITIES.map((c) => (
                <div
                  key={c.no}
                  style={{ gridColumn: "span 6", background: "var(--color-bg-primary)", padding: "2rem" }}
                >
                  <span className="label mono">{c.no}</span>
                  <h3 className="headline mt-2 mb-2">{c.title}</h3>
                  <p className="body-text">{c.desc}</p>
                </div>
              ))}
            </div>
          </div>
        </div>
      </section>
    </>
  );
}

function Stat({ value, label }: { value: string; label: string }) {
  return (
    <div style={{ minWidth: "8rem" }}>
      <div className="mono accent" style={{ fontSize: "3.5rem", fontWeight: 900, lineHeight: 1, letterSpacing: "-0.03em" }}>
        {value}
      </div>
      <div className="label mt-2">{label}</div>
    </div>
  );
}
