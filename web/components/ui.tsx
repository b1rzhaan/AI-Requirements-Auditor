import Link from "next/link";
import type { ReactNode } from "react";
import { AlertCircle, ArrowUpRight, FileSearch, LoaderCircle, Plus } from "lucide-react";
import { label } from "../lib/audit";

export function Title({ title, subtitle, children }: { title: string; subtitle?: string; children?: ReactNode }) {
  return <div className="page-title">
    <div><h1>{title}</h1>{subtitle && <p>{subtitle}</p>}</div>
    {children && <div className="actions">{children}</div>}
  </div>;
}

export function Pane({ title, action, children, className = "" }: {
  title: string; action?: ReactNode; children: ReactNode; className?: string;
}) {
  return <section className={"pane " + className}>
    <div className="pane-title"><h2>{title}</h2>{action}</div>
    {children}
  </section>;
}

const good = new Set(["ready", "completed", "confirmed", "supported"]);
const attention = new Set(["partial", "review_required", "insufficient_evidence", "high", "medium", "open", "insufficient"]);
const critical = new Set(["blocked", "failed", "critical"]);
const active = new Set(["running", "started", "queued"]);

export function Status({ value }: { value: string }) {
  const appearance = good.has(value) ? "good" : attention.has(value) ? "attention" : critical.has(value) ? "alert" : active.has(value) ? "running" : "neutral";
  return <span className={"status " + appearance}><span className="status-mark" />{label(value)}</span>;
}

export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return <div className="empty">
    <FileSearch aria-hidden="true" size={24} strokeWidth={1.5} />
    <div><h3>{title}</h3>{children && <p>{children}</p>}</div>
    {action}
  </div>;
}

export function Loading({ text = "Загрузка данных" }: { text?: string }) {
  return <div className="loading" role="status"><LoaderCircle size={17} aria-hidden="true" className="spinner"/>{text}</div>;
}

export function ErrorBanner({ error, retry }: { error: string; retry?: () => void }) {
  return <div className="error-banner" role="alert">
    <AlertCircle size={17} aria-hidden="true" /><span>{error}</span>
    {retry && <button className="button quiet" onClick={retry}>Повторить</button>}
  </div>;
}

export function UploadButton({ children = "Новый аудит" }: { children?: ReactNode }) {
  return <Link href="/upload" className="button primary"><Plus size={16} aria-hidden="true" />{children}</Link>;
}

export function TextLink({ href, children }: { href: string; children: ReactNode }) {
  return <Link href={href} className="text-link">{children}<ArrowUpRight size={14} aria-hidden="true" /></Link>;
}

export function MetricStrip({ metrics }: { metrics: { label: string; value: ReactNode; unit?: string }[] }) {
  return <dl className="metric-strip">{metrics.map((metric) => (
    <div key={metric.label}><dt>{metric.label}</dt><dd>{metric.value}{metric.unit && <small>{metric.unit}</small>}</dd></div>
  ))}</dl>;
}
