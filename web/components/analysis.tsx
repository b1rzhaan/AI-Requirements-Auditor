"use client";

import Link from "next/link";
import { useState } from "react";
import { routeDescription } from "../lib/support";
import { label, runPath, type AuditDetail } from "../lib/audit";
import { Empty, Pane, Status, TextLink } from "./ui";

type RecordValue = Record<string, unknown>;

export function asRecord(value: unknown): RecordValue | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : null;
}

export function text(value: unknown) {
  return typeof value === "string" ? value : "";
}

const fieldTitles: Record<string, string> = {
  id: "Идентификатор", title: "Название", name: "Название", kind: "Тип", status: "Состояние",
  explanation: "Описание", detail: "Подробности", event: "Событие", events: "События", assumptions: "Условия",
  inputs: "Входные данные", outputs: "Результат", expected: "Ожидаемый исход", actual: "Фактический исход",
  trace: "Трасса", traces: "Трассы", steps: "Шаги", initial: "Начало", final: "Итог", outcome: "Исход",
  result: "Результат", condition: "Условие", reason: "Основание", decision: "Решение",
  before: "До", after: "После", source: "Источник", source_text: "Исходная формулировка",
  summary: "Описание", quote: "Цитата", page: "Страница", line_start: "Первая строка", line_end: "Последняя строка",
  requirement_id: "Требование", requirement_ids: "Требования", block_id: "Блок", block_ids: "Исходные блоки",
  alternative: "Трактовка", alternatives: "Альтернативы", impact: "Влияние", provider: "Провайдер",
  rounds: "Раунды", decisions: "Решения верификатора", review_queue: "На ручную проверку",
  finding_id: "Замечание", round: "Раунд", checkpoint: "Шаг", version: "Версия", checks: "Проверки",
  sources: "Источники", evidence: "Доказательства", affected: "Затронутые требования",
  transition: "Переход", state: "Состояние", consequences: "Последствия",
};

export function StructuredData({ value, depth = 0 }: { value: unknown; depth?: number }) {
  if (depth > 7) return null;
  if (Array.isArray(value)) {
    if (!value.length) return <span className="muted">—</span>;
    if (value.every((item) => typeof item === "string")) {
      return <div className="data-values">{value.map((item, index) => <span key={String(item) + index}>{label(String(item))}</span>)}</div>;
    }
    return <ol className="structured-list">{value.map((item, index) => (
      <li key={index}><StructuredData value={item} depth={depth + 1} /></li>
    ))}</ol>;
  }

  const record = asRecord(value);
  if (record) {
    const rows = Object.entries(record).filter(([, item]) => item != null && item !== "");
    return rows.length ? <dl className="structured-data">{rows.map(([key, item]) => (
      <div key={key}><dt>{fieldTitles[key] ?? key.replaceAll("_", " ")}</dt>
        <dd><StructuredData value={item} depth={depth + 1} /></dd></div>
    ))}</dl> : <span className="muted">—</span>;
  }
  if (typeof value === "boolean") return <span>{value ? "Да" : "Нет"}</span>;
  if (typeof value === "string") return <span>{label(value)}</span>;
  return <span className="mono">{typeof value === "number" ? value : "—"}</span>;
}

export function ScenarioList({ audit, scenarios }: { audit: AuditDetail; scenarios: unknown }) {
  const model = asRecord(scenarios);
  const items = Array.isArray(scenarios) ? scenarios : Array.isArray(model?.scenarios) ? model.scenarios : [];
  const [selected, setSelected] = useState(0);
  if (!items.length) return <Pane title="Сценарии">
    <Empty title={audit.profile === "core" ? "Симуляция доступна в мультиагентном профиле" : "Сценарии не построены"}>
      {audit.profile === "core" ? "Выберите мультиагентный профиль при повторном аудите." : "Проверьте результаты Scenario Simulation Agent."}
    </Empty>
  </Pane>;

  const current = asRecord(items[selected]) ?? {};
  const title = text(current.title) || text(current.name) || text(current.id) || "Сценарий";
  const rationale = text(current.description) || text(current.explanation) || text(current.summary);
  const status = text(current.status) || text(current.outcome);
  const details = Object.fromEntries(Object.entries(current).filter(([key]) =>
    !["id", "title", "name", "description", "summary", "explanation", "status"].includes(key),
  ));
  return <div className="finding-grid">
    <Pane title="Сценарии" action={<span className="mono muted small">{items.length}</span>}>
      <ul className="finding-list">{items.map((item, index) => {
        const entry = asRecord(item) ?? {};
        const explicitId = text(entry.id);
        const summary = text(entry.title) || text(entry.name) || explicitId || "Сценарий";
        return <li key={explicitId || index}><button data-current={selected === index} aria-pressed={selected === index}
          onClick={() => setSelected(index)}>
          <div>{explicitId && <code>{explicitId}</code>}<strong>{summary}</strong>
            <p>{text(entry.description) || text(entry.explanation)}</p></div>
          {text(entry.status) && <Status value={text(entry.status)} />}
        </button></li>;
      })}</ul>
    </Pane>
    <Pane title={title} action={status ? <Status value={status} /> : undefined}>
      <div className="pane-body scenario-detail">
        {rationale && <p>{rationale}</p>}
        <StructuredData value={details} />
      </div>
    </Pane>
  </div>;
}

export function Comparison({ audit, comparison }: { audit: AuditDetail; comparison: unknown }) {
  const details = asRecord(comparison);
  return <Pane title="Изменения относительно предыдущего прогона" action={audit.previous_audit_id ?
    <TextLink href={runPath(audit.previous_audit_id)}>Исходный прогон</TextLink> : undefined}>
    {details?.status === "compared" ? <div className="comparison-grid">
      {[
        { key: "added", label: "Добавлено" },
        { key: "removed", label: "Удалено" },
        { key: "changed", label: "Изменено" },
        { key: "impact", label: "Влияние изменений" },
      ].map(({ key, label: title }) => {
        const group = details[key];
        return <section className="comparison-group" key={key}>
          <h3>{title}{Array.isArray(group) && <code className="muted">{group.length}</code>}</h3>
          {group != null && (!Array.isArray(group) || group.length) ? <StructuredData value={group} /> :
            <p className="muted">Нет данных для этой группы.</p>}
        </section>;
      })}
      {details.unchanged != null && <div className="unchanged-data">Без изменений <span className="mono">{Array.isArray(details.unchanged) ? details.unchanged.length : String(details.unchanged)}</span></div>}
    </div> : <Empty title="Сравнение пока отсутствует" action={audit.previous_audit_id ? <Link className="button secondary" href={runPath(audit.previous_audit_id)}>Предыдущий прогон</Link> : undefined}>
      {routeDescription.compare}
    </Empty>}
  </Pane>;
}
