import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import HomePage from "./pages/HomePage";
import GeneratorPage from "./pages/GeneratorPage";
import CasesPage from "./pages/CasesPage";
import { GenerationProvider } from "./context/GenerationContext";

function Nav() {
  return (
    <nav className="nav">
      <div className="container nav-inner">
        <NavLink to="/" className="nav-brand">
          AI·FULLSTACK
        </NavLink>
        <div className="nav-links">
          <NavLink to="/" className="nav-link" end>
            首页
          </NavLink>
          <NavLink to="/generator/web" className="nav-link">
            Web 生成
          </NavLink>
          <NavLink to="/generator/python" className="nav-link">
            Python 生成
          </NavLink>
          <NavLink to="/cases" className="nav-link">
            案例
          </NavLink>
        </div>
      </div>
    </nav>
  );
}

function Footer() {
  return (
    <footer className="section">
      <div className="container grid-12">
        <div className="section-label label">© 2026</div>
        <div className="section-content">
          <p className="body-text">
            多 AI 角色协作的全自动全栈代码生成系统。一句话需求，零人工干预，
            产出可直接运行的完整项目。
          </p>
        </div>
      </div>
    </footer>
  );
}

export default function App() {
  return (
    <GenerationProvider>
      <Nav />
      <main>
        <Routes>
          <Route path="/" element={<HomePage />} />
          <Route path="/generator/web" element={<GeneratorPage mode="web" />} />
          <Route path="/generator/python" element={<GeneratorPage mode="python" />} />
          {/* 旧链接 /generator 重定向到 Web 生成，避免书签失效 */}
          <Route path="/generator" element={<Navigate to="/generator/web" replace />} />
          <Route path="/cases" element={<CasesPage />} />
        </Routes>
      </main>
      <Footer />
    </GenerationProvider>
  );
}
