"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState } from "react";
import { ArrowLeft, ArrowRight, Check, ChevronDown, Download, FileText, GitBranch, RotateCw, ScrollText } from "lucide-react";
import { message, send, useResource } from "../lib/api";
import {
  agents, apiPath, auditSections, findingPath, isRunning, label, location, number, profiles, runPath, when,
  type Audit, type AuditDetail, type AuditSection, type Document, type Evidence, type Finding,
  type Profile, type Report, type Review, type ReviewStatus, type Verification,
} from "../lib/audit";
import { Comparison, ScenarioList } from "./analysis";
import { AuditGraph } from "./graph";
import { Empty, ErrorBanner, Loading, MetricStrip, Pane, Status, TextLink, Title } from "./ui";

export function Run({ id, section, finding }: { id: string; section: AuditSection; finding?: string }) {
  const result = useResource<AuditDetail>("/audits/" + id, isRunning);
  const record = result.data;
  return <>
    <Link href="/history" className="back-link"><ArrowLeft size={15} />История аудитов</Link>
    <Title title={record?.document_name ?? "Аудит документа"}
      subtitle={record ? profiles[record.profile] + " профиль · " + when(record.created_at) : undefined}>
      {record && <Status value={record.status} />}
      {record?.report && <Link className="button secondary" href={runPath(id, "export")}><Download size={15} />Экспорт</Link>}
    </Title>
    {result.error && <ErrorBanner error={result.error} retry={result.refresh} />}
    {!record && !result.error && <Loading text="Загрузка прогона аудита" />}
    {record && <RunBody key={id} audit={record} section={section} finding={finding} refresh={result.refresh} />}
  </>;
}

function RunBody({ audit, section, finding, refresh }: {
  audit: AuditDetail; section: AuditSection; finding?: string; refresh: () => void;
}) {
  const report = audit.report;
  return <>
    <nav className="run-tabs" aria-label="Разделы аудита">
      {auditSections.map(({ id, label: title }) => <Link key={id} href={runPath(audit.id, id)}
        aria-current={section === id ? "page" : undefined}
        className={section === id ? "selected" : ""}>{title}</Link>)}
    </nav>
    {audit.status === "failed" && <>
      <ErrorBanner error={audit.error || "Сервер остановил аудит до формирования отчёта."} />
      {section !== "compare" && <TextLink href={runPath(audit.id, "compare")}>Настроить повторный аудит</TextLink>}
    </>}
    {section === "agents" && <Agents audit={audit} />}
    {section === "compare" && <Rerun audit={audit} />}
    {isRunning(audit) && section !== "agents" && <RunProgress audit={audit} />}
    {!report && !isRunning(audit) && !["agents", "compare"].includes(section) && (
      <Pane title="Результаты"><Empty title="Отчёт пока недоступен">Запустите проверку ещё раз или выберите другой прогон.</Empty></Pane>
    )}
    {report && section === "overview" && <RunOverview audit={audit} report={report} />}
    {report && section === "findings" && <Findings key={finding ?? "list"} audit={audit} report={report}
      initialFinding={finding} refresh={refresh} />}
    {report && section === "requirements" && <Requirements audit={audit} report={report} />}
    {report && section === "questions" && <Questions audit={audit} report={report} />}
    {report && section === "graph" && <AuditGraph audit={audit} graph={report.graph} />}
    {report && section === "scenarios" && <ScenarioList audit={audit} scenarios={report.scenarios} />}
    {report && section === "compare" && <Comparison audit={audit} comparison={report.comparison} />}
    {report && section === "export" && <Export audit={audit} report={report} />}
  </>;
}

function RunProgress({ audit }: { audit: AuditDetail }) {
  const progress = Math.min(100, Math.max(0, Math.round(audit.progress)));
  const recent = audit.events.at(-1);
  return <Pane title="Ход проверки" action={<Status value={audit.status} />}>
    <div className="progress-body">
      <div><strong>{recent?.detail || (audit.status === "queued" ? "Документ в очереди" : "Проверяем требования")}</strong><span className="mono">{number(progress)}%</span></div>
      <progress aria-label="Прогресс аудита" max={100} value={progress} />
      <TextLink href={runPath(audit.id, "agents")}>Подробности по агентам</TextLink>
    </div>
  </Pane>;
}

function RunOverview({ audit, report }: { audit: AuditDetail; report: Report }) {
  const tokens = report.model_calls.flatMap((call) => [call.input_tokens, call.output_tokens].filter((value): value is number => value != null));
  const confirm = report.findings.filter((item) => item.status === "confirmed");
  return <>
    <Pane title="Сводка" action={<span className="mono muted small">{report.configured_model}</span>}>
      <MetricStrip metrics={[
        { label: "Требования", value: number(report.requirements.length) },
        { label: "Подтверждено", value: number(confirm.length) },
        { label: "На проверку", value: number(report.findings.length - confirm.length) },
        { label: "Вопросы", value: number(report.questions.length) },
      ]} />
      <div className="pane-footnote">
        <span>{number(report.duration_seconds)} с · {number(report.model_calls.length)} ответов модели</span>
        <span>{tokens.length > 0 ? number(tokens.reduce((total, value) => total + value, 0)) + " токенов по ответам" : "Токены не указаны"}</span>
      </div>
    </Pane>
    <div className="dashboard-grid">
      <Pane title="Готовность">
        {report.readiness.map((item) => <div className="readiness-row" key={item.activity}>
          <div><strong>{label(item.activity)}</strong><p>{item.explanation}</p>
            {item.finding_ids.length > 0 && <div className="evidence-links" aria-label="Связанные замечания">
              {item.finding_ids.map((id) => <Link key={id} href={findingPath(audit.id, id)}>{id}</Link>)}
            </div>}
          </div><Status value={item.status} />
        </div>)}
        {!report.readiness.length && <Empty title="Оценка недоступна" />}
      </Pane>
      <Pane title="Покрытие и ограничения" action={<Status value={report.status} />}>
        <div className="pane-body modest">
          <div className="coverage-row"><span>Передано блоков</span><span className="mono">{report.coverage.submitted_blocks} / {report.coverage.block_count}</span></div>
          <div className="coverage-row"><span>Оценено требований</span><span className="mono">{report.coverage.assessed_requirements} / {report.requirements.length}</span></div>
          <ul className="note-list">{report.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
        </div>
      </Pane>
    </div>
    <Pane title="Замечания по аудиту" action={<TextLink href={runPath(audit.id, "findings")}>Проверить доказательства</TextLink>}>
      {report.findings.length ? <ul className="short-findings">{report.findings.slice(0, 4).map((item) => (
        <li key={item.id}><Link className="finding-ref" href={findingPath(audit.id, item.id)}>{item.id}</Link>
          <div><strong>{label(item.kind)}</strong><p>{item.explanation}</p></div><Status value={item.severity} /></li>
      ))}</ul> : <Empty title="Проверка без замечаний" />}
    </Pane>
  </>;
}

type AgentResult = { id: string; name?: string; status: string; detail?: string; findings?: string[] };
const aliases: Record<string, string[]> = {
  document: ["document", "document_analyzer", "ingest", "extraction"],
  quality: ["quality", "quality_agent"],
  contradiction: ["contradiction", "contradiction_agent"],
  knowledge: ["knowledge", "banking_knowledge", "banking_knowledge_agent"],
  business: ["business", "business_analyst", "ai_business_analyst"],
  scenario: ["scenario", "scenario_simulation", "scenario_simulation_agent"],
  evidence: ["evidence", "evidence_verification", "evidence_verification_agent"],
};
const agentKey = (name: string) => name.toLowerCase().replace(/[\s-]+/g, "_");

function Agents({ audit }: { audit: AuditDetail }) {
  const results = Array.isArray(audit.report?.agents) ? audit.report.agents as AgentResult[] : [];
  const verification = audit.report?.verification;
  return <>
    {isRunning(audit) && <RunProgress audit={audit} />}
    <Pane title="Панель агентов">
      {audit.profile === "core" && !results.length && <div className="subnotice">Этот прогон выполнялся в базовом профиле. Отдельные результаты семи агентов доступны для мультиагентного профиля.</div>}
      <ul className="agent-list">{agents.map((agent) => {
        const names = aliases[agent.id] ?? [agent.id];
        const result = results.find((item) => names.includes(agentKey(item.id)));
        const event = audit.events.findLast((item) => names.includes(agentKey(item.agent)));
        const status = result?.status ?? event?.status ?? (isRunning(audit) && audit.profile === "multi" ? "pending" : "not_checked");
        return <li key={agent.id}>
          <div className="agent-trace"><span /></div>
          <div><strong>{result?.name ?? agent.title}</strong><p>{result?.detail || event?.detail || agent.detail}</p>
            {result?.findings?.length ? <div className="mono small muted">{result.findings.join(" · ")}</div> : null}</div>
          <Status value={status} />
        </li>;
      })}</ul>
    </Pane>
    {verification && <VerificationPanel auditId={audit.id} verification={verification} />}
    {audit.events.length > 0 && <Pane title="Журнал прогона"><ol className="event-list">{audit.events.map((event, index) => (
      <li key={event.at + index}><time className="mono">{when(event.at)}</time><div>{event.detail || label(event.agent)}</div><Status value={event.status}/></li>
    ))}</ol></Pane>}
  </>;
}

function VerificationPanel({ auditId, verification }: { auditId: string; verification: Verification }) {
  const checked = new Set(verification.decisions.filter((row) => row.round === 0).map((row) => row.finding_id));
  return <Pane title="Независимая сверка" action={<Status value={verification.status} />}>
    <div className="pane-body verification-body">
      {verification.model && <p className="verification-model"><strong>{verification.provider}</strong> <code>{verification.model}</code></p>}
      {verification.failure_reason && <ErrorBanner error={verification.failure_reason} />}
      {verification.status === "not_checked" && <p>Модельные замечания ожидают ручной сверки.</p>}
      <dl className="verification-metrics">
        <div><dt>Проверено кандидатов</dt><dd>{checked.size}</dd></div>
        <div><dt>Дополнительные раунды</dt><dd>{verification.rounds}</dd></div>
        <div><dt>На ручной проверке</dt><dd>{verification.review_queue.length}</dd></div>
      </dl>
      {verification.review_queue.length > 0 && <div className="evidence-links" aria-label="Очередь ручной проверки">
        {verification.review_queue.map((id) => <Link key={id} href={findingPath(auditId, id)}>{id}</Link>)}
      </div>}
      {verification.decisions.length > 0 && <details className="verification-trace">
        <summary>Решения моделей <span className="mono muted">{verification.decisions.length}</span></summary>
        <ul>{verification.decisions.map((row, index) => <li key={`${row.finding_id}:${row.round}:${index}`}>
          <Link className="finding-ref" href={findingPath(auditId, row.finding_id)}>{row.finding_id}</Link>
          <Status value={row.status} /><span className="small muted">{row.provider} · раунд {row.round}</span>
          <p>{row.reason}</p>
        </li>)}</ul>
      </details>}
    </div>
  </Pane>;
}

function EvidenceCards({ evidence, audit }: { evidence: Evidence[]; audit: AuditDetail }) {
  const domId = useId();
  const [opened, setOpened] = useState<number>();
  const blockId = opened == null ? undefined : evidence[opened]?.block_id;
  const block = useResource<{ text?: string; block?: { text?: string } }>(blockId ? "/audits/" + audit.id + "/evidence/" + blockId : null);
  return <div className="evidence-stack">
    {evidence.map((span, index) => <article className="evidence-card" key={span.block_id + index}>
      <div className="evidence-meta"><span>{location(span)}</span><code>{span.block_id}</code></div>
      {span.section && <div className="section-label">{Array.isArray(span.section) ? span.section.join(" / ") : span.section}</div>}
      <blockquote>{span.quote}</blockquote>
      <button className="text-button" type="button" aria-expanded={opened === index}
        aria-controls={`${domId}-proof-${index}`} onClick={() => setOpened(opened === index ? undefined : index)}>
        <ChevronDown size={14} />Контекст блока
      </button>
      {opened === index && <div className="source-context" id={`${domId}-proof-${index}`}>
        {block.error ? <ErrorBanner error={block.error} retry={block.refresh} /> :
          block.data ? <SourceExcerpt span={span} text={block.data.text ?? block.data.block?.text} /> :
          <Loading text="Загрузка исходного блока" />}
      </div>}
    </article>)}
    {!evidence.length && <p className="muted">У этого результата нет доступной цитаты.</p>}
    <a className="text-link" href={apiPath("/documents/" + audit.document_id + "/versions/" + audit.version_id + "/source")}>
      Скачать оригинал<Download size={14} />
    </a>
  </div>;
}

function SourceExcerpt({ span, text }: { span: Evidence; text?: string }) {
  if (!text) return <pre>Текст блока недоступен.</pre>;
  // PDF and Markdown locators use Unicode code points on the Python side.
  const chars = Array.from(text);
  const { start, end } = span;
  if (start == null || end == null || chars.slice(start, end).join("") !== span.quote) return <pre>{text}</pre>;
  return <pre>{chars.slice(0, start).join("")}<mark>{span.quote}</mark>{chars.slice(end).join("")}</pre>;
}

function Findings({ audit, report, initialFinding, refresh }: {
  audit: AuditDetail; report: Report; initialFinding?: string; refresh: () => void;
}) {
  const [filter, setFilter] = useState("all");
  const [severity, setSeverity] = useState("all");
  const [selected, setSelected] = useState<string | undefined>(initialFinding);
  const reviews = new Map(audit.reviews.map((item) => [item.finding_id, item]));
  const visible = report.findings.filter((item) =>
    (filter === "all" || (reviews.get(item.id)?.status ?? item.status) === filter) &&
    (severity === "all" || item.severity === severity),
  );
  const current = visible.find((item) => item.id === selected) ?? visible[0];
  return <div className="finding-grid">
    <Pane title="Список замечаний" action={<span className="mono muted small">{visible.length} / {report.findings.length}</span>}>
      <div className="filters compact">
        <label>Состояние<select value={filter} onChange={(event) => setFilter(event.target.value)}>
          <option value="all">Все</option>
          {["confirmed", "review_required", "open", "dismissed"].map((item) => <option key={item} value={item}>{label(item)}</option>)}
        </select></label>
        <label>Критичность<select value={severity} onChange={(event) => setSeverity(event.target.value)}>
          <option value="all">Любая</option>
          {["critical", "high", "medium", "low"].map((item) => <option key={item} value={item}>{label(item)}</option>)}
        </select></label>
      </div>
      {visible.length ? <ul className="finding-list">{visible.map((item) => (
        <li key={item.id}><button type="button" data-current={current?.id === item.id} aria-pressed={current?.id === item.id}
          onClick={() => setSelected(item.id)}>
          <div><code>{item.id}</code><strong>{label(item.kind)}</strong><p>{item.explanation}</p></div>
          <Status value={item.severity} />
        </button></li>
      ))}</ul> : <Empty title="Замечаний нет">Измените параметры фильтра.</Empty>}
    </Pane>
    {current && <FindingDetails key={current.id} finding={current} audit={audit} review={reviews.get(current.id)} refresh={refresh} />}
  </div>;
}

function detectorName(id: string) {
  return id === "rule_engine" ? "Rule Engine" : agents.find((agent) => agent.id === id)?.title ?? id;
}

function FindingDetails({ finding, audit, review, refresh }: {
  finding: Finding; audit: AuditDetail; review?: Review; refresh: () => void;
}) {
  const [status, setStatus] = useState<ReviewStatus>(review?.status ?? "open");
  const [note, setNote] = useState(review?.note ?? "");
  const [state, setState] = useState<"idle" | "saving" | "saved">("idle");
  const [error, setError] = useState("");
  async function save() {
    setError("");
    setState("saving");
    try {
      await send<Review>("/audits/" + audit.id + "/reviews", { finding_id: finding.id, status, note });
      setState("saved");
      refresh();
    } catch (failure) {
      setError(message(failure));
      setState("idle");
    }
  }
  return <Pane title={finding.id + " · " + label(finding.kind)} action={<Status value={finding.status} />}>
    <div className="pane-body finding-detail">
      <p>{finding.explanation}</p>
      {finding.requirement_ids.length ? <div className="tag-row">{finding.requirement_ids.map((id) => <code key={id}>{id}</code>)}</div> : null}
      {finding.detected_by?.length ? <p className="muted small">Обнаружили: {finding.detected_by.map(detectorName).join(", ")}</p> : null}
      {finding.consolidation && <details>
        <summary>Исходные замечания ({finding.consolidation.contributions.length})</summary>
        <p>{finding.consolidation.reason}</p>
        <ul>{finding.consolidation.contributions.map((item) => <li key={item.finding_id}>
          <strong>{item.finding_id} {item.detected_by.map(detectorName).join(", ")}</strong> — {item.explanation}
        </li>)}</ul>
      </details>}
      <h3>Доказательства</h3>
      <EvidenceCards evidence={finding.evidence} audit={audit} />
      {finding.verification_note && <p className="muted small">{finding.verification_note}</p>}
      {finding.recommendation && <div className="recommendation"><h3>Рекомендация</h3><p>{finding.recommendation}</p></div>}
      <form className="review-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <h3>Решение ревьюера</h3>
        {review && <div className="review-meta"><Status value={review.status} /><time dateTime={review.created_at}>{when(review.created_at)}</time></div>}
        {error && <ErrorBanner error={error} />}
        <label>Состояние<select value={status} onChange={(event) => { setStatus(event.target.value as ReviewStatus); setState("idle"); }}>
          <option value="open">На рассмотрении</option><option value="confirmed">Подтверждено</option><option value="dismissed">Отклонено</option>
        </select></label>
        <label>Обоснование<textarea rows={3} value={note} maxLength={2000} placeholder="Укажите причину решения"
          onChange={(event) => { setNote(event.target.value); setState("idle"); }} /></label>
        <div className="actions"><button className="button secondary" disabled={state === "saving" || (status !== "open" && !note.trim())} type="submit">
          {state === "saving" ? "Сохранение…" : "Сохранить решение"}
        </button>{state === "saved" && <span className="saved" role="status"><Check size={15} />Сохранено</span>}</div>
      </form>
    </div>
  </Pane>;
}

function Requirements({ audit, report }: { audit: AuditDetail; report: Report }) {
  const [query, setQuery] = useState("");
  const filtered = report.requirements.filter((item) =>
    [item.id, item.source_id, item.summary, item.kind].some((value) => value?.toLowerCase().includes(query.trim().toLowerCase())),
  );
  return <Pane title="Извлечённые требования" action={<span className="mono muted small">{filtered.length} / {report.requirements.length}</span>}>
    <div className="filters"><label>Поиск<input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="ID, раздел или содержание" /></label></div>
    {filtered.length ? <div className="details-list">{filtered.map((item) => <details key={item.id}>
      <summary><code>{item.id}</code><span>{item.summary}</span><Status value={item.kind} /><ChevronDown size={16} /></summary>
      <div>{item.source_id && <p className="muted small">ID в оригинале · <code>{item.source_id}</code></p>}
        <EvidenceCards evidence={item.evidence} audit={audit} /></div>
    </details>)}</div> : <Empty title="Требования не найдены" />}
  </Pane>;
}

function Questions({ audit, report }: { audit: AuditDetail; report: Report }) {
  return <Pane title="Уточняющие вопросы" action={<code className="muted">{report.questions.length}</code>}>
    {report.questions.length ? <div className="question-list">{report.questions.map((item, index) => <article key={item.question + index}>
      <h3>{item.question}</h3><p>{item.impact}</p>
      {item.requirement_ids.length ? <div className="tag-row">{item.requirement_ids.map((id) => <code key={id}>{id}</code>)}</div> : null}
      <EvidenceCards evidence={item.evidence} audit={audit} />
    </article>)}</div> : <Empty title="Уточняющих вопросов нет" />}
  </Pane>;
}

function Rerun({ audit }: { audit: AuditDetail }) {
  const router = useRouter();
  const docs = useResource<{ items: Document[] }>("/documents");
  const document = docs.data?.items.find((item) => item.id === audit.document_id);
  const [version, setVersion] = useState(audit.version_id);
  const [profile, setProfile] = useState<Profile>(audit.profile);
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const option = document?.versions.find((item) => item.id === version);
  async function launch() {
    setRunning(true);
    setError("");
    try {
      const next = await send<Audit>("/audits/" + audit.id + "/rerun", { version_id: version, profile });
      router.push(runPath(next.id));
    } catch (failure) {
      setError(message(failure));
    } finally {
      setRunning(false);
    }
  }
  return <Pane title="Повторный аудит" action={document ? <Link className="button secondary" href={"/upload?document=" + encodeURIComponent(document.id)}>
    <GitBranch size={15} />Новая версия
  </Link> : null}>
    {docs.error && <ErrorBanner error={docs.error} retry={docs.refresh} />}
    {error && <ErrorBanner error={error} />}
    {!docs.error && !docs.data && <Loading text="Загрузка версий" />}
    {document && <div className="filters rerun-filters">
      <label>Документ<select value={version} onChange={(event) => setVersion(event.target.value)}>
        {document.versions.map((item) => <option key={item.id} value={item.id}>v{item.number} · {item.name}</option>)}
      </select></label>
      <label>Профиль<select value={profile} onChange={(event) => setProfile(event.target.value as Profile)}>
        {Object.entries(profiles).map(([code, text]) => <option key={code} value={code}>{text}</option>)}
      </select></label>
      <button className="button primary" type="button" onClick={() => void launch()}
        disabled={running || !option || !["public", "synthetic"].includes(option.classification)}>
        <RotateCw size={15} />{running ? "Запуск…" : "Запустить повторно"}
      </button>
    </div>}
  </Pane>;
}

function Export({ audit, report }: { audit: AuditDetail; report: Report }) {
  return <Pane title="Скачать отчёт" action={<Status value={report.status} />}>
    <div className="export-options">
      {[
        { format: "md", label: "Markdown", description: "Читаемый отчёт с цитатами и рекомендациями." },
        { format: "json", label: "JSON", description: "Структурированные данные для сверки и интеграций." },
      ].map((option) => <div className="export-option" key={option.format}>
        <ScrollText size={21} strokeWidth={1.5}/><div><h3>{option.label}</h3><p>{option.description}</p></div>
        <a href={apiPath("/audits/" + audit.id + "/export?format=" + option.format)} className="button secondary"><Download size={15} />Скачать {option.label}</a>
      </div>)}
      <div className="export-option"><FileText size={21} strokeWidth={1.5}/><div><h3>Исходный документ</h3><p className="mono">{report.document_sha256}</p></div>
        <a href={apiPath("/documents/" + audit.document_id + "/versions/" + audit.version_id + "/source")} className="button secondary"><ArrowRight size={15} />Скачать оригинал</a>
      </div>
    </div>
  </Pane>;
}
