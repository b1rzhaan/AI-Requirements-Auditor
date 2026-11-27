export const auditSections = [
  { id: "overview", label: "Результаты" },
  { id: "agents", label: "Агенты" },
  { id: "findings", label: "Замечания" },
  { id: "requirements", label: "Требования" },
  { id: "questions", label: "Вопросы" },
  { id: "graph", label: "Граф связей" },
  { id: "scenarios", label: "Сценарии" },
  { id: "compare", label: "Сравнение" },
  { id: "export", label: "Экспорт" },
] as const;

export type AuditSection = (typeof auditSections)[number]["id"];
export const globalSections = ["documents", "upload", "history", "settings"] as const;
export type GlobalSection = (typeof globalSections)[number];
export type Profile = "core" | "multi";
export type Classification = "public" | "synthetic" | "confidential" | "unknown";

export type Version = {
  id: string;
  number: number;
  name: string;
  sha256: string;
  classification: Classification;
  created_at: string;
};

export type Document = {
  id: string;
  name: string;
  created_at: string;
  versions: Version[];
};

export type Summary = {
  requirements: number;
  confirmed: number;
  risks: number;
  questions: number;
};

export type Audit = {
  id: string;
  document_id: string;
  version_id: string;
  document_name: string;
  profile: Profile;
  status: string;
  created_at: string;
  updated_at: string;
  error?: string | null;
  progress: number;
  summary?: Summary | null;
};

export type Evidence = {
  document_sha256: string;
  block_id: string;
  quote: string;
  start?: number;
  end?: number;
  section?: string[] | string | null;
  line_start?: number | null;
  line_end?: number | null;
  page?: number | null;
};

export type Finding = {
  id: string;
  status: string;
  kind: string;
  severity: string;
  requirement_ids: string[];
  evidence: Evidence[];
  explanation: string;
  recommendation: string;
  verification_note?: string;
  detected_by?: string[];
  consolidation?: {
    reason: string;
    contributions: {
      finding_id: string;
      detected_by: string[];
      explanation: string;
    }[];
  } | null;
};

export type Requirement = {
  id: string;
  source_id?: string | null;
  summary: string;
  kind: string;
  evidence: Evidence[];
};

export type Question = {
  requirement_ids: string[];
  evidence: Evidence[];
  question: string;
  impact: string;
};

export type StatusEvent = { agent: string; status: string; progress: number; detail: string; at: string };
export type ReviewStatus = "confirmed" | "dismissed" | "open";
export type Review = { finding_id: string; status: ReviewStatus; note: string; created_at: string };
export type Verification = {
  status: string;
  provider?: string | null;
  model?: string | null;
  rounds: number;
  failure_reason?: string | null;
  review_queue: string[];
  decisions: { finding_id: string; round: number; status: string; reason: string; provider: string }[];
};

export type Report = {
  run_id: string;
  status: string;
  started_at: string;
  agent_version: string;
  document_sha256: string;
  configured_model: string;
  duration_seconds: number;
  findings: Finding[];
  requirements: Requirement[];
  questions: Question[];
  coverage: {
    block_count: number;
    submitted_blocks: number;
    assessed_requirements: number;
    set_review_complete: boolean;
  };
  model_calls: {
    stage: string;
    model: string;
    provider?: string | null;
    input_tokens?: number | null;
    output_tokens?: number | null;
  }[];
  readiness: { activity: string; status: string; explanation: string; finding_ids: string[] }[];
  limitations: string[];
  graph?: unknown;
  scenarios?: unknown;
  comparison?: unknown;
  agents?: unknown;
  verification?: Verification | null;
  [extension: string]: unknown;
};

export type AuditDetail = Audit & {
  events: StatusEvent[];
  report: Report | null;
  reviews: Review[];
  previous_audit_id?: string | null;
};

export type Provider = { provider: string; model: string; configured: boolean };
export type Settings = { primary: Provider; verifier: Provider };

export const profiles: Record<Profile, string> = { core: "Базовый", multi: "Мультиагентный" };
export const classes: Record<Classification, string> = {
  public: "Публичный",
  synthetic: "Синтетический",
  confidential: "Конфиденциальный",
  unknown: "Не определён",
};

export const labels: Record<string, string> = {
  queued: "В очереди",
  pending: "Ожидает",
  running: "Идёт проверка",
  started: "Запущен",
  completed: "Завершён",
  skipped: "Пропущен",
  failed: "Ошибка",
  partial: "Частичное покрытие",
  not_checked: "Не проверено",
  ready: "Можно начинать",
  blocked: "Требуются исправления",
  insufficient_evidence: "Недостаточно данных",
  confirmed: "Подтверждено",
  review_required: "На проверку",
  dismissed: "Отклонено",
  open: "На рассмотрении",
  supported: "Поддержано",
  refuted: "Опровергнуто",
  insufficient: "Недостаточно опор",
  critical: "Критическая",
  high: "Высокая",
  medium: "Средняя",
  low: "Низкая",
  contradiction: "Противоречие",
  api_inconsistency: "Расхождение API",
  ambiguity: "Двусмысленность",
  unverifiable: "Непроверяемость",
  incomplete: "Неполнота",
  missing_business_rule: "Пробел в бизнес-правиле",
  unnecessary_constraint: "Избыточное ограничение",
  compound_requirement: "Составное требование",
  infeasible: "Невыполнимое требование",
  unnecessary_requirement: "Избыточное требование",
  functional: "Функциональное",
  non_functional: "Нефункциональное",
  business: "Бизнес-правило",
  api: "API",
  integration: "Интеграция",
  data: "Данные",
  constraint: "Ограничение",
  other: "Прочее",
  development: "Разработка",
  testing: "Тестирование",
  requirement: "Требование",
  api_operation: "Операция API",
  data_field: "Поле данных",
  scenario: "Сценарий",
  depends_on: "зависит от",
  implements: "реализует",
  verifies: "проверяет",
  conflicts_with: "противоречит",
};

export const agents = [
  { id: "document", title: "Document Analyzer", detail: "Извлечение и адресация требований" },
  { id: "quality", title: "Quality Agent", detail: "Индивидуальная проверка формулировок" },
  { id: "contradiction", title: "Contradiction Agent", detail: "Согласованность требований и контрактов" },
  { id: "knowledge", title: "Banking Knowledge Agent", detail: "Поиск применимых источников" },
  { id: "business", title: "AI Business Analyst", detail: "Пробелы и уточняющие вопросы" },
  { id: "scenario", title: "Scenario Simulation Agent", detail: "Трассы граничных сценариев" },
  { id: "evidence", title: "Evidence Verification Agent", detail: "Цитаты и независимая сверка" },
] as const;

export function label(next: string) {
  return labels[next] ?? next;
}

export function runPath(id: string, section: AuditSection = "overview") {
  return "/audits/" + encodeURIComponent(id) + "/" + section;
}

export function findingPath(auditId: string, findingId: string) {
  return runPath(auditId, "findings") + "?finding=" + encodeURIComponent(findingId);
}

export function apiPath(path: string) {
  return "/api/v1" + path;
}

export function isRunning(audit: Audit) {
  return audit.status === "queued" || audit.status === "running";
}

export function location(evidence: Evidence) {
  if (evidence.line_start != null) {
    return evidence.line_end && evidence.line_end > evidence.line_start
      ? "Строки " + evidence.line_start + "–" + evidence.line_end
      : "Строка " + evidence.line_start;
  }
  return evidence.page != null ? "Страница " + evidence.page : evidence.block_id;
}

export function when(value: string) {
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? "—" : time.toLocaleString("ru-RU", {
    day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function number(value: number | null | undefined) {
  return value == null ? "—" : value.toLocaleString("ru-RU", { maximumFractionDigits: 1 });
}
