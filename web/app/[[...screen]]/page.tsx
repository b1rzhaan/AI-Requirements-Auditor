import { notFound } from "next/navigation";
import { Workspace } from "../../components/workspace";
import { auditSections, globalSections, type AuditSection, type GlobalSection } from "../../lib/audit";

type Props = {
  params: Promise<{ screen?: string[] }>;
  searchParams: Promise<{ document?: string; finding?: string }>;
};

export default async function Page({ params, searchParams }: Props) {
  const [{ screen = [] }, { document, finding }] = await Promise.all([params, searchParams]);
  if (screen[0] === "audits" && screen[1] && screen.length <= 3) {
    const section = screen[2] ?? "overview";
    if (auditSections.some((entry) => entry.id === section)) {
      return <Workspace page="audit" auditId={screen[1]} section={section as AuditSection}
        finding={typeof finding === "string" && /^F\d+$/.test(finding) ? finding : undefined} />;
    }
  }
  if (!screen.length) return <Workspace page="dashboard" />;
  if (screen.length === 1 && globalSections.includes(screen[0] as GlobalSection)) {
    return <Workspace page={screen[0] as GlobalSection} documentId={document} />;
  }
  notFound();
}
