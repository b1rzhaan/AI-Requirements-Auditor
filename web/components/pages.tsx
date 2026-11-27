"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";
import { ArrowRight, ArrowUpRight, Check, CloudUpload, Download, FileText, GitBranch, Plus, ShieldCheck } from "lucide-react";
import { api, message, send, useResource } from "../lib/api";
import {
  apiPath, classes, label, location, number, profiles, runPath, when,
  type Audit, type AuditDetail, type Classification, type Document, type Profile, type Settings, type Version,
} from "../lib/audit";
import { Empty, ErrorBanner, Loading, MetricStrip, Pane, Status, TextLink, Title, UploadButton } from "./ui";

type List<T> = { items: T[] };

export function AuditTable({ audits }: { audits: Audit[] }) {
  return <div className="table-scroll"><table>
    <thead><tr><th>Документ</th><th>Профиль</th><th>Состояние</th><th className="numeric">Требования</th><th>Запуск</th><th><span className="sr-only">Открыть</span></th></tr></thead>
    <tbody>{audits.map((audit) => <tr key={audit.id}>
      <td><Link className="row-title" href={runPath(audit.id)}><FileText size={15} aria-hidden="true" /><span>{audit.document_name}</span></Link></td>
      <td>{profiles[audit.profile]}</td>
      <td><Status value={audit.status} /></td>
      <td className="numeric">{number(audit.summary?.requirements)}</td>
      <td className="tabular nowrap">{when(audit.created_at)}</td>
      <td><Link className="icon-button" href={runPath(audit.id)} aria-label={"Открыть аудит " + audit.document_name}><ArrowUpRight size={16} /></Link></td>
    </tr>)}</tbody>
  </table></div>;
}

export function Dashboard() {
  const router = useRouter();
  const audits = useResource<List<Audit>>("/audits");
  const latest = audits.data?.items.find((audit) => Boolean(audit.summary));
  const report = useResource<AuditDetail>(latest ? "/audits/" + latest.id : null);
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState("");
  async function importCase() {
    setImportError("");
    setImporting(true);
    try {
      const data = await api<AuditDetail>("/demo/import", { method: "POST" });
      router.push(runPath(data.id));
    } catch (error) {
      setImportError(message(error));
    } finally {
      setImporting(false);
    }
  }

  const metrics = latest?.summary;
  const reportData = report.data?.report;
  const excerptFinding = reportData?.findings.find((finding) => finding.evidence.length > 0);
  const firstSpan = excerptFinding?.evidence[0];

  return <>
    <Title title="Обзор аудита" subtitle="Статическая проверка требований с исходными доказательствами.">
      <UploadButton />
    </Title>
    {audits.error && <ErrorBanner error={audits.error} retry={audits.refresh} />}
    {!audits.error && !audits.data && <Loading text="Загрузка истории аудитов" />}
    {importError && <ErrorBanner error={importError} />}
    {audits.data && !latest && <section className="onboarding">
      <div className="onboarding-mark" aria-hidden="true"><span /><span /><span /></div>
      <div><h2>Начните с документа</h2><p>Загрузите своё ТЗ или откройте сохранённый реальный прогон официального кейса BCC-HUB × MNU.</p>
      <button className="button secondary" onClick={importCase} disabled={importing}><FileText size={15} />{importing ? "Импорт отчёта…" : "Открыть официальный кейс"}</button></div>
    </section>}
    {latest && metrics && <div className="dashboard-grid">
      <Pane title="Последний отчёт" action={<TextLink href={runPath(latest.id)}>Открыть</TextLink>}>
        <div className="last-name">
          <div><strong>{latest.document_name}</strong><p>{profiles[latest.profile]} профиль · {when(latest.created_at)}</p></div>
          <Status value={latest.status} />
        </div>
        <MetricStrip metrics={[
          { label: "Требования", value: number(metrics.requirements) },
          { label: "Подтверждено", value: number(metrics.confirmed) },
          { label: "На проверку", value: number(metrics.risks) },
          { label: "Вопросы", value: number(metrics.questions) },
        ]} />
        <div className="pane-footnote"><span className="mono">RUN {latest.id.slice(0, 8)}</span><span>{reportData ? reportData.configured_model : profiles[latest.profile]}</span></div>
      </Pane>
      <Pane title="Источник замечания" action={<ShieldCheck size={17} aria-hidden="true" />} className="source-feature">
        <div className="source-feature-body">
          {excerptFinding && firstSpan ? <>
            <div className="evidence-meta"><span className="mono">{excerptFinding.id}</span><Status value={excerptFinding.status} /></div>
            <blockquote>{firstSpan.quote}</blockquote>
            <div className="source-caption">{location(firstSpan)} · {firstSpan.block_id}</div>
            <TextLink href={runPath(latest.id, "findings")}>Сверить доказательства</TextLink>
          </> : report.error ? <ErrorBanner error={report.error} retry={report.refresh} /> : reportData ? (
            <Empty title="Нет замечаний с цитатой">Результаты и локаторы доступны в отчёте.</Empty>
          ) : <Loading text="Загрузка доказательства" />}
        </div>
      </Pane>
    </div>}
    {audits.data && <Pane title="Недавние аудиты" action={<TextLink href="/history">Вся история</TextLink>}>
      {audits.data.items.length > 0 ? <AuditTable audits={audits.data.items.slice(0, 5)} /> :
        <Empty title="История пуста">Сохранённые и запущенные проверки появятся здесь.</Empty>}
    </Pane>}
  </>;
}

export function History() {
  const resource = useResource<List<Audit>>("/audits");
  const [filter, setFilter] = useState("all");
  const [query, setQuery] = useState("");
  const shown = resource.data?.items.filter((audit) =>
    (filter === "all" || audit.status === filter) && audit.document_name.toLowerCase().includes(query.trim().toLowerCase()),
  );
  return <>
    <Title title="История аудитов" subtitle="Ход работы и отчёты по версиям документов."><UploadButton /></Title>
    {resource.error && <ErrorBanner error={resource.error} retry={resource.refresh} />}
    {!resource.data && !resource.error && <Loading />}
    {shown && <Pane title="Прогоны" action={<span className="muted small">{number(shown.length)} записей</span>}>
      <div className="filters">
        <label>Документ<input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Поиск по имени" /></label>
        <label>Состояние<select value={filter} onChange={(event) => setFilter(event.target.value)}>
          <option value="all">Все состояния</option>
          {["queued", "running", "completed", "partial", "failed"].map((value) => <option key={value} value={value}>{label(value)}</option>)}
        </select></label>
      </div>
      {shown.length > 0 ? <AuditTable audits={shown} /> : <Empty title="Аудиты не найдены">Измените фильтры или запустите новый аудит.</Empty>}
    </Pane>}
  </>;
}

export function Documents() {
  const router = useRouter();
  const resource = useResource<List<Document>>("/documents");
  const [requesting, setRequesting] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [profile, setProfile] = useState<Profile>("core");

  async function launch(version: Version) {
    setRequesting(version.id);
    setError("");
    try {
      const audit = await send<Audit>("/audits", { version_id: version.id, profile });
      router.push(runPath(audit.id));
    } catch (failure) {
      setError(message(failure));
    } finally {
      setRequesting(null);
    }
  }

  return <>
    <Title title="Документы" subtitle="Исходные материалы и неизменяемые версии."><UploadButton>Загрузить документ</UploadButton></Title>
    {resource.error && <ErrorBanner error={resource.error} retry={resource.refresh} />}
    {error && <ErrorBanner error={error} />}
    {!resource.data && !resource.error && <Loading />}
    {resource.data && !resource.data.items.length && <Pane title="Хранилище"><Empty title="Документов пока нет" action={<UploadButton>Загрузить документ</UploadButton>}>Доступны PDF и Markdown.</Empty></Pane>}
    {Boolean(resource.data?.items.length) && <div className="top-filter"><label>Профиль нового аудита
      <select value={profile} onChange={(event) => setProfile(event.target.value as Profile)}>
        <option value="core">Базовый</option><option value="multi">Мультиагентный</option>
      </select>
    </label></div>}
    {resource.data?.items.map((document) => (
      <Pane key={document.id} title={document.name} action={
        <Link className="button secondary" href={"/upload?document=" + encodeURIComponent(document.id)}><GitBranch size={15} />Новая версия</Link>
      }>
        <div className="table-scroll"><table>
          <thead><tr><th>Версия</th><th>Файл</th><th>Классификация</th><th>Загружена</th><th>Действия</th></tr></thead>
          <tbody>{document.versions.slice().reverse().map((version) => (
            <tr key={version.id}>
              <td className="mono">v{version.number}</td>
              <td><strong>{version.name}</strong><div className="small muted mono">{version.sha256.slice(0, 12)}</div></td>
              <td>{classes[version.classification]}</td><td className="nowrap">{when(version.created_at)}</td>
              <td><div className="actions">
                <a className="icon-button" aria-label="Скачать исходник" href={apiPath("/documents/" + document.id + "/versions/" + version.id + "/source")}><Download size={16} /></a>
                <button className="button secondary" disabled={requesting !== null || !mayAudit(version.classification)} onClick={() => void launch(version)}>
                  {requesting === version.id ? "Запуск…" : "Аудит"}<ArrowRight size={14} />
                </button>
              </div></td>
            </tr>
          ))}</tbody>
        </table></div>
      </Pane>
    ))}
  </>;
}

function mayAudit(value: Classification) {
  return value === "public" || value === "synthetic";
}

function versionFrom(data: Document | Version) {
  if ("versions" in data) {
    const version = data.versions.at(-1);
    if (!version) throw new Error("Сервис не вернул версию документа.");
    return version;
  }
  return data;
}

export function Upload({ selectedDocument }: { selectedDocument?: string }) {
  const router = useRouter();
  const [file, setFile] = useState<File>();
  const [classification, setClass] = useState<Classification>("unknown");
  const [profile, setProfile] = useState<Profile>("core");
  const [dragged, setDragged] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [uploaded, setUploaded] = useState<Version>();
  const fileInput = useRef<HTMLInputElement>(null);
  const docs = useResource<List<Document>>(selectedDocument ? "/documents" : null);
  const parent = docs.data?.items.find((document) => document.id === selectedDocument);

  function selectFile(value?: File) {
    setUploaded(undefined);
    if (!value) return;
    if (!/\.(pdf|md|markdown)$/i.test(value.name)) {
      setFile(undefined);
      setError("Выберите PDF или Markdown.");
    } else if (!value.size || value.size > 12 * 1024 * 1024) {
      setFile(undefined);
      setError("Размер документа должен быть меньше 12 МиБ.");
    } else {
      setFile(value);
      setError("");
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file) return;
    const intent = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value");
    const audit = intent === "audit";
    if (audit && !mayAudit(classification)) return;

    setWorking(true);
    setError("");
    try {
      let version = uploaded;
      if (!version) {
        const data = new FormData();
        data.set("file", file);
        data.set("classification", classification);
        const path = selectedDocument ? "/documents/" + selectedDocument + "/versions" : "/documents";
        version = versionFrom(await api<Document | Version>(path, { method: "POST", body: data }));
        setUploaded(version);
      }
      if (audit) {
        const result = await send<Audit>("/audits", { version_id: version.id, profile });
        router.push(runPath(result.id));
      } else {
        router.push("/documents");
      }
    } catch (failure) {
      setError(message(failure));
    } finally {
      setWorking(false);
    }
  }

  return <>
    <Title title={selectedDocument ? "Новая версия документа" : "Загрузка документа"}
      subtitle={parent?.name ?? "Добавьте PDF или Markdown, затем выберите параметры проверки."}>
      <Link className="button secondary" href="/documents">К документам</Link>
    </Title>
    {error && <ErrorBanner error={error} />}
    {docs.error && <ErrorBanner error={docs.error} retry={docs.refresh} />}
    <form onSubmit={submit} className="upload-grid">
      <Pane title="Исходный файл">
        <input type="file" ref={fileInput} accept=".pdf,.md,.markdown" className="sr-only" aria-label="Исходный файл" onChange={(event) => selectFile(event.target.files?.[0])} />
        <div className="upload-body">
          <button type="button" className={"dropzone" + (dragged ? " is-dragged" : "")}
            onClick={() => fileInput.current?.click()} onDragOver={(event) => { event.preventDefault(); setDragged(true); }}
            onDragLeave={() => setDragged(false)}
            onDrop={(event) => { event.preventDefault(); setDragged(false); selectFile(event.dataTransfer.files[0]); }}>
            {file ? <FileText size={29} strokeWidth={1.5} /> : <CloudUpload size={30} strokeWidth={1.5} />}
            <strong>{file?.name ?? "Выберите файл или перетащите его сюда"}</strong>
            <span>{file ? number(file.size / 1024) + " КиБ · сменить файл" : "PDF или Markdown · до 12 МиБ"}</span>
          </button>
        </div>
      </Pane>
      <Pane title="Настройки проверки">
        <div className="form-stack">
          <label>Класс данных<select value={classification} disabled={Boolean(uploaded)} onChange={(event) => setClass(event.target.value as Classification)}>
            {Object.entries(classes).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select></label>
          <p className="muted small">Внешним AI-провайдерам передаются только публичные и синтетические документы.</p>
          <label>Профиль<select value={profile} onChange={(event) => setProfile(event.target.value as Profile)}>
            {Object.entries(profiles).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select></label>
          {uploaded && <p className="small saved"><Check size={15} /> Версия сохранена</p>}
          <div className="actions form-actions">
            <button value="save" type="submit" className="button secondary" disabled={!file || working}>Сохранить</button>
            <button value="audit" type="submit" className="button primary" disabled={!file || working || !mayAudit(classification)}>
              {working ? "Выполняется…" : "Сохранить и запустить"}<ArrowRight size={15} />
            </button>
          </div>
        </div>
      </Pane>
    </form>
  </>;
}

export function ProviderSettings() {
  const resource = useResource<Settings>("/settings");
  return <>
    <Title title="AI-провайдеры" subtitle="Конфигурация моделей и ключей. Ответ провайдера виден в результатах прогона." />
    {resource.error && <ErrorBanner error={resource.error} retry={resource.refresh} />}
    {!resource.data && !resource.error && <Loading />}
    {resource.data && <div className="settings-panel">
      {[
        { title: "Основная модель", description: "Извлечение, оценка и синтез результатов.", provider: resource.data.primary },
        { title: "Независимый верификатор", description: "Семантическая сверка доказательств.", provider: resource.data.verifier },
      ].map(({ title, provider, description }) => (
        <section className="settings-row" key={title}>
          <div><h2>{title}</h2><p>{description}</p></div>
          <div className="provider-card">
            <div className="provider-head"><strong>{provider.provider || "—"}</strong><Status value={provider.configured ? "configured" : "not_configured"} /></div>
            <div className="mono">{provider.model || "—"}</div>
            {!provider.configured && <p>Добавьте ключ в локальную конфигурацию перед запуском.</p>}
          </div>
        </section>
      ))}
      <section className="settings-row"><div><h2>Конфигурация запуска</h2><p>Секреты хранятся на сервере.</p></div>
        <div className="provider-card"><p>Для изменения модели или провайдера обновите <code>.env</code> в корне проекта и перезапустите API.</p><button className="button secondary" onClick={resource.refresh}>Обновить состояние</button></div>
      </section>
    </div>}
  </>;
}
