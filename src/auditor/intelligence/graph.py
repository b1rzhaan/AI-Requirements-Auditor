from collections import defaultdict, deque
from itertools import combinations
import re

from auditor.evidence import SourceIndex
from auditor.schemas import Document, Finding, FindingKind, Requirement, RequirementKind

from .facts import canonical, fields, operations, ref, requirement_ids


def _unique_evidence(evidence):
    keyed = {}
    for span in evidence:
        if hasattr(span, "model_dump"):
            span = span.model_dump(mode="json")
        keyed.setdefault((span.get("block_id"), span.get("start"), span.get("end")), span)
    return list(keyed.values())


def build_graph(
    document: Document, requirements: list[Requirement], findings: list[Finding], scenarios: list[dict],
) -> dict:
    """Build a typed, document-grounded graph. Depends-on points toward the prerequisite."""
    source_index = SourceIndex(document)
    nodes = {}
    edges = {}
    known = {r.id: r for r in requirements}
    source_ids = defaultdict(list)
    for requirement in requirements:
        nodes[requirement.id] = {
            "id": requirement.id,
            "label": requirement.summary,
            "kind": "requirement",
            "requirement_kind": requirement.kind.value,
            "source_id": requirement.source_id,
            "evidence": _unique_evidence(requirement.evidence),
        }
        if requirement.source_id:
            source_ids[canonical(requirement.source_id)].append(requirement)

    def edge(start, end, kind, status, evidence, **meta):
        if start == end or start not in nodes or end not in nodes:
            return
        if kind == "conflicts_with":
            start, end = sorted((start, end))
        key = (start, end, kind)
        if key in edges:
            previous = edges[key]
            evidence = [*previous["evidence"], *evidence]
            if previous["status"] == "confirmed":
                status = "confirmed"
        evidence = _unique_evidence(evidence)
        if not evidence:
            return
        edges[key] = {"source": start, "target": end, "kind": kind, "status": status,
                      "evidence": evidence, **meta}

    for requirement in requirements:
        for source_id, preceding in source_ids.items():
            if requirement.source_id and source_id == canonical(requirement.source_id):
                continue
            marker = re.compile(r"(?<![\w-])" + re.escape(source_id) + r"(?![\w-])", re.I)
            citations = [span for span in requirement.evidence if marker.search(canonical(span.quote))]
            if not citations:
                continue
            for dependency in preceding:
                status = "confirmed" if len(preceding) == 1 else "inferred"
                edge(requirement.id, dependency.id, "depends_on", status, [*citations, *dependency.evidence])

    declarations = operations(document)
    operation_ids = {}
    for index, declaration in enumerate(declarations, 1):
        identifier = f"API{index:03}"
        operation_ids[declaration.block.id] = identifier
        if (span := source_index.locate(ref(declaration.block))) is None:
            continue
        nodes[identifier] = {
            "id": identifier,
            "label": f"{declaration.method} {declaration.path or ''}".strip(),
            "kind": "api_operation", "method": declaration.method, "path": declaration.path,
            "evidence": _unique_evidence([span]),
        }
        for req_id in requirement_ids(requirements, declaration.block):
            edge(identifier, req_id, "implements", "confirmed", [span, *known[req_id].evidence])
        if declaration.path:
            path = declaration.path.casefold()
            for requirement in requirements:
                if requirement.kind == RequirementKind.INTEGRATION and any(
                    path in s.quote.casefold() for s in requirement.evidence
                ):
                    edge(identifier, requirement.id, "implements", "inferred", [span, *requirement.evidence])

    fields_with_requirements = set()
    field_ids = {}
    for declaration in fields(document, declarations):
        if (span := source_index.locate(ref(declaration.block))) is None:
            continue
        owner = operation_ids.get(declaration.operation.block.id) if declaration.operation else None
        key = (owner or tuple(declaration.block.section), declaration.side, declaration.name)
        identifier = field_ids.setdefault(key, f"DATA{len(field_ids) + 1:03}")
        if identifier not in nodes:
            nodes[identifier] = {
                "id": identifier, "kind": "data_field", "label": declaration.name,
                "type": declaration.value_type, "unit": declaration.unit, "direction": declaration.side,
                "evidence": _unique_evidence([span]),
            }
        else:
            node = nodes[identifier]
            node["evidence"] = _unique_evidence([*node["evidence"], span])
        if owner:
            edge(owner, identifier, "depends_on", "confirmed", [span, *nodes[owner]["evidence"]])
        for req_id in requirement_ids(requirements, declaration.block):
            fields_with_requirements.add(req_id)
            edge(req_id, identifier, "depends_on", "confirmed", [span, *known[req_id].evidence])

    for requirement in requirements:
        if requirement.kind != RequirementKind.DATA or requirement.id in fields_with_requirements:
            continue
        identifier = f"DATA-{requirement.id}"
        nodes[identifier] = {
            "id": identifier, "kind": "data_field", "label": requirement.summary,
            "evidence": _unique_evidence(requirement.evidence), "scope": "data_requirement",
        }
        edge(requirement.id, identifier, "depends_on", "inferred", requirement.evidence)

    for scenario in scenarios:
        identifier = scenario["id"]
        nodes[identifier] = {
            "id": identifier, "label": scenario["title"], "kind": "scenario",
            "evidence": scenario.get("evidence", []), "status": scenario.get("status"),
        }
        for requirement_id in scenario.get("requirement_ids", []):
            if requirement_id in known:
                edge(identifier, requirement_id, "verifies", "confirmed",
                     [*scenario.get("evidence", []), *known[requirement_id].evidence])
    for finding in findings:
        if finding.kind not in {FindingKind.CONTRADICTION, FindingKind.API_INCONSISTENCY}:
            continue
        for left, right in combinations(dict.fromkeys(finding.requirement_ids), 2):
            edge(left, right, "conflicts_with", "confirmed" if finding.status == "confirmed" else "inferred",
                 finding.evidence, finding_id=finding.id)
    return {"version": "grounded-graph-v1", "nodes": list(nodes.values()), "edges": list(edges.values())}


def impact_paths(graph: dict, node_ids: list[str]) -> dict[str, list[str]]:
    """Follow dependents and both sides of a conflict, retaining a shortest evidence path."""
    dependents = defaultdict(list)
    for edge in graph.get("edges", []):
        start, end = edge["source"], edge["target"]
        dependents[end].append(start)
        if edge["kind"] == "conflicts_with":
            dependents[start].append(end)
    known = {node["id"] for node in graph.get("nodes", [])}
    queue = deque([identifier] for identifier in dict.fromkeys(node_ids) if identifier in known)
    found = {path[0]: path for path in queue}
    while queue:
        path = queue.popleft()
        for downstream in dependents[path[-1]]:
            if downstream in found:
                continue
            found[downstream] = [*path, downstream]
            queue.append(found[downstream])
    return found


def analyze_impact(graph: dict, node_ids: list[str]) -> list[str]:
    initial = set(node_ids)
    return [identifier for identifier in impact_paths(graph, node_ids) if identifier not in initial]
