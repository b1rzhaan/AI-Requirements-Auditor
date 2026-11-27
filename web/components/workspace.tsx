"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Braces, ChevronRight, CircleHelp, FileStack, GitCompareArrows, History, LayoutDashboard, Menu, Network, Plus, ScanSearch, Settings2, Split, Workflow, X } from "lucide-react";
import { useResource } from "../lib/api";
import { runPath, type AuditSection, type GlobalSection, type Settings } from "../lib/audit";
import { Dashboard, Documents, History as HistoryPage, ProviderSettings, Upload } from "./pages";
import { Run } from "./run";

type WorkspaceProps =
  | { page: "dashboard" | GlobalSection; documentId?: string }
  | { page: "audit"; auditId: string; section: AuditSection; finding?: string };

const mainNav = [
  { href: "/", view: "dashboard", title: "Обзор", Icon: LayoutDashboard },
  { href: "/documents", view: "documents", title: "Документы", Icon: FileStack },
  { href: "/history", view: "history", title: "История аудитов", Icon: History },
] as const;
const caseNav = [
  { section: "agents", title: "Панель агентов", Icon: Workflow },
  { section: "findings", title: "Замечания", Icon: ScanSearch },
  { section: "questions", title: "Вопросы", Icon: CircleHelp },
  { section: "graph", title: "Граф связей", Icon: Network },
  { section: "scenarios", title: "Сценарии", Icon: Split },
  { section: "compare", title: "Сравнение версий", Icon: GitCompareArrows },
] as const;

export function Workspace(props: WorkspaceProps) {
  const { page } = props;
  const runId = props.page === "audit" ? props.auditId : undefined;
  const [knownRun, setKnownRun] = useState<string>();
  const [menuOpen, setMenuOpen] = useState(false);
  const provider = useResource<Settings>("/settings");
  useEffect(() => {
    if (!menuOpen) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [menuOpen]);
  useEffect(() => {
    if (runId) sessionStorage.setItem("auditor-last-run", runId);
    else {
      const stored = sessionStorage.getItem("auditor-last-run");
      if (stored) setKnownRun(stored);
    }
  }, [runId]);

  const selectedRun = runId ?? knownRun;
  const currentSection = props.page === "audit" ? props.section : undefined;
  const title = page === "dashboard" ? "Обзор" : page === "audit" ? "Прогон аудита" :
    page === "upload" ? "Загрузка документа" : page === "settings" ? "AI-провайдеры" :
    mainNav.find((entry) => entry.view === page)?.title;

  return <div className="workspace">
    <a href="#main-content" className="skip">К содержимому</a>
    <header className="topbar">
      <button type="button" className="icon-button mobile-menu" aria-expanded={menuOpen} aria-controls="sidebar"
        aria-label={menuOpen ? "Закрыть навигацию" : "Открыть навигацию"} onClick={() => setMenuOpen(!menuOpen)}>
        {menuOpen ? <X size={21} /> : <Menu size={21} />}
      </button>
      <div className="crumb"><span className="crumb-workspace">Рабочая область</span><ChevronRight size={14} aria-hidden="true" /><span>{title}</span></div>
      <Link href="/settings" className="environment">
        <span className={provider.data?.primary.configured ? "environment-dot online" : "environment-dot"} />
        <span>{provider.data?.primary.provider ?? "AI-провайдеры"}</span>
        {provider.data?.primary.configured && <span className="environment-state">Настроен</span>}
      </Link>
    </header>
    <aside className={"sidebar" + (menuOpen ? " mobile-open" : "")} id="sidebar">
      <Link className="brand" href="/" onClick={() => setMenuOpen(false)}>
        <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
        <span><strong>Requirements Auditor</strong><small>BCC-HUB × MNU</small></span>
      </Link>
      <Link className="button secondary sidebar-new" href="/upload" onClick={() => setMenuOpen(false)}><Plus size={15} />Новый аудит</Link>
      <nav className="nav-group" aria-label="Рабочая область">
        {mainNav.map(({ href, view, title: itemTitle, Icon }) => <Link href={href} key={href}
          aria-current={page === view ? "page" : undefined} className={page === view ? "current" : ""} onClick={() => setMenuOpen(false)}>
          <Icon size={16} aria-hidden="true" />{itemTitle}
        </Link>)}
      </nav>
      <div className="nav-heading">Результаты аудита</div>
      <nav className="nav-group" aria-label="Разделы последнего аудита">
        {caseNav.map(({ section, title: itemTitle, Icon }) => <Link key={section} href={selectedRun ? runPath(selectedRun, section) : "/history"}
          aria-current={currentSection === section ? "page" : undefined} className={currentSection === section ? "current" : ""}
          onClick={() => setMenuOpen(false)}><Icon size={16} aria-hidden="true" />{itemTitle}</Link>)}
      </nav>
      <nav className="nav-group aside-bottom" aria-label="Конфигурация">
        <Link href={selectedRun ? runPath(selectedRun, "export") : "/history"} aria-current={currentSection === "export" ? "page" : undefined}
          className={currentSection === "export" ? "current" : ""} onClick={() => setMenuOpen(false)}><Braces size={16} />Экспорт</Link>
        <Link href="/settings" aria-current={page === "settings" ? "page" : undefined}
          className={page === "settings" ? "current" : ""} onClick={() => setMenuOpen(false)}><Settings2 size={16} />AI-провайдеры</Link>
      </nav>
    </aside>
    {menuOpen && <button className="mobile-scrim" aria-label="Закрыть навигацию" onClick={() => setMenuOpen(false)} />}
    <main id="main-content" className="sheet">
      <div className="sheet-content">
        {page === "dashboard" && <Dashboard />}
        {page === "documents" && <Documents />}
        {page === "history" && <HistoryPage />}
        {page === "upload" && <Upload selectedDocument={props.documentId} />}
        {page === "settings" && <ProviderSettings />}
        {page === "audit" && <Run id={props.auditId} section={props.section} finding={props.finding} />}
      </div>
    </main>
  </div>;
}
