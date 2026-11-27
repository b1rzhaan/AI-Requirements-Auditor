"use client";

import Link from "next/link";
import { Background, Controls, MarkerType, Position, ReactFlow, type Edge, type Node, type ReactFlowInstance } from "@xyflow/react";
import { useEffect, useMemo, useState } from "react";
import { label, runPath, type AuditDetail } from "../lib/audit";
import { asRecord, StructuredData, text } from "./analysis";
import { Empty, Pane } from "./ui";

type Entry = Record<string, unknown>;
type Item = { id: string; label: string; kind: string; raw: Entry };
const graphKinds = ["requirement", "api_operation", "data_field", "scenario"];

export function AuditGraph({ audit, graph }: { audit: AuditDetail; graph: unknown }) {
  const graphRecord = asRecord(graph);
  const rawNodes = graphRecord?.nodes;
  const rawEdges = graphRecord?.edges;
  const [selected, setSelected] = useState<string>();
  const [flow, setFlow] = useState<ReactFlowInstance<Node, Edge>>();
  useEffect(() => {
    if (!flow) return;
    const duration = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 220;
    void flow.fitView(selected ? { nodes: [{ id: selected }], maxZoom: 1.15, duration } : { duration });
  }, [flow, selected]);
  const items = useMemo(() => {
    if (!Array.isArray(rawNodes)) return [];
    return rawNodes.flatMap((entry): Item[] => {
      const record = asRecord(entry);
      const id = text(record?.id);
      if (!record || !id) return [];
      return [{ id, label: text(record.label) || text(record.title) || text(record.name) || id,
        kind: text(record.kind) || text(record.type) || "requirement", raw: record }];
    });
  }, [rawNodes]);
  const links = useMemo(() => {
    if (!Array.isArray(rawEdges)) return [];
    const ids = new Set(items.map((item) => item.id));
    return rawEdges.flatMap((entry, index) => {
      const record = asRecord(entry);
      const source = text(record?.source) || text(record?.from_id);
      const target = text(record?.target) || text(record?.to_id);
      if (!record || !ids.has(source) || !ids.has(target)) return [];
      return [{ id: text(record.id) || "edge-" + index, source, target, kind: text(record.kind) || text(record.type) || text(record.relation), raw: record }];
    });
  }, [items, rawEdges]);
  const kinds = [...new Set(items.map((item) => item.kind))].sort((a, b) =>
    (graphKinds.includes(a) ? graphKinds.indexOf(a) : graphKinds.length) -
    (graphKinds.includes(b) ? graphKinds.indexOf(b) : graphKinds.length),
  );
  const neighbors = new Set(selected ? [selected] : []);
  const directLinks = selected ? links.filter((edge) => edge.source === selected || edge.target === selected) : [];
  directLinks.forEach((edge) => { neighbors.add(edge.source); neighbors.add(edge.target); });
  const columns = new Map<string, number>();
  const nodes: Node[] = items.map((item) => {
    const index = columns.get(item.kind) ?? 0;
    columns.set(item.kind, index + 1);
    return {
      id: item.id,
      type: "default",
      className: "graph-node " + (item.id === selected ? "node-selected" : selected && !neighbors.has(item.id) ? "node-muted" : ""),
      position: { x: kinds.indexOf(item.kind) * 245, y: index * 66 },
      data: { label: <><code>{item.id}</code><span>{item.label}</span></> },
      style: { width: 208 },
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
      ariaLabel: item.id + ", " + item.label,
    };
  });
  const edges: Edge[] = links.map((edge) => {
    const conflict = edge.kind === "conflicts_with";
    const strong = selected && (edge.source === selected || edge.target === selected);
    return {
      id: edge.id,
      source: edge.source,
      target: edge.target,
      label: strong ? label(edge.kind) : undefined,
      type: "smoothstep",
      markerEnd: { type: MarkerType.ArrowClosed, width: 15, height: 15, color: conflict ? "#a33d35" : "#9ba9ad" },
      style: { stroke: conflict ? "#a33d35" : "#9ba9ad", opacity: !selected || strong ? 1 : 0.2, strokeDasharray: conflict ? "4 3" : undefined },
      ariaLabel: edge.source + " " + label(edge.kind) + " " + edge.target,
    };
  });
  const active = items.find((item) => item.id === selected);

  if (!items.length) return <Pane title="Граф зависимостей">
    <Empty title={audit.profile === "core" ? "Граф доступен в мультиагентном профиле" : "Связи не обнаружены"}>
      {audit.profile === "core" ? "Перейдите к повторному аудиту и выберите мультиагентный профиль." : "Граф строится по связям, найденным в исходном документе."}
    </Empty>
  </Pane>;

  return <>
    <Pane title="Граф зависимостей" action={<span className="small muted">{items.length} узлов · {links.length} связей</span>}>
      <div className="graph-toolbar">
        <label>Просмотр узла<select value={selected ?? ""} onChange={(event) => setSelected(event.target.value || undefined)}>
          <option value="">Все узлы</option>{items.map((item) => <option value={item.id} key={item.id}>{item.id} · {item.label}</option>)}
        </select></label>
        <div className="graph-legend"><span><i /> Связь</span><span><i className="conflict" /> Противоречие</span></div>
      </div>
      <div className="graph-area">
        <ReactFlow nodes={nodes} edges={edges} onInit={setFlow} fitView minZoom={0.1} maxZoom={2.5}
          nodesDraggable={false} nodesConnectable={false} zoomOnScroll={false}
          onNodeClick={(_, node) => setSelected(node.id)} onNodeDoubleClick={(_, node) => setSelected(node.id)}
          onPaneClick={() => setSelected(undefined)} zoomOnDoubleClick={false}>
          <Background gap={22} size={1} color="#d6dfe0" /><Controls showInteractive={false} />
        </ReactFlow>
      </div>
    </Pane>
    {active && <Pane title={active.id + " · " + active.label}
      action={<Link className="text-link" href={runPath(audit.id, "requirements")}>К требованиям</Link>}>
      <div className="pane-body scenario-detail">
        <p>{label(active.kind)}</p>
        <StructuredData value={Object.fromEntries(Object.entries(active.raw).filter(([key]) => !["id", "label", "kind", "type", "name", "title"].includes(key)))} />
        <h3>Связи выбранного узла</h3>
        {directLinks.length ? <ul className="link-list">{directLinks.map((edge) => (
          <li key={edge.id}><div><code>{edge.source}</code> {label(edge.kind)} <code>{edge.target}</code></div>
            {edge.raw.evidence != null && <StructuredData value={edge.raw.evidence} />}</li>
        ))}</ul> : <p className="muted">Прямых связей нет.</p>}
      </div>
    </Pane>}
  </>;
}
