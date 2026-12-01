// Shared graph data model + conversion used by the memory visualizations
// (Constellation, entities view). The Cytoscape-based "Graph" view that used to
// live here was removed; only the framework-agnostic types and the API-response
// converter remain, since the constellation and entity views build on them.

// ============================================================================
// Types & Interfaces
// ============================================================================

export interface GraphNode {
  id: string;
  label?: string;
  color?: string;
  size?: number;
  group?: string;
  metadata?: Record<string, unknown>;
}

export interface GraphLink {
  source: string;
  target: string;
  color?: string;
  width?: number;
  type?: string;
  entities?: string[];
  weight?: number;
  metadata?: Record<string, unknown>;
}

export interface GraphData {
  nodes: GraphNode[];
  links: GraphLink[];
}

// ============================================================================
// Utility Functions
// ============================================================================

export function convertHindsightGraphData(hindsightData: {
  nodes?: Array<{ data: { id: string; label?: string | null; color?: string | null } }>;
  edges?: Array<{
    data: {
      source: string;
      target: string;
      color?: string | null;
      lineStyle?: string | null;
      linkType?: string;
      entityName?: string;
      weight?: number;
      similarity?: number;
    };
  }>;
  table_rows?: Array<{ id: string; text?: string; entities?: string; context?: string }>;
}): GraphData {
  const rowsById = new Map((hindsightData.table_rows || []).map((r) => [r.id, r]));
  const nodes: GraphNode[] = (hindsightData.nodes || []).map((n) => {
    const tableRow = rowsById.get(n.data.id);
    // Use memory text as label, truncated to ~40 chars
    let label = n.data.label;
    if (!label && tableRow?.text) {
      label = tableRow.text.length > 40 ? tableRow.text.substring(0, 40) + "..." : tableRow.text;
    }
    if (!label) {
      label = n.data.id.substring(0, 8);
    }
    return {
      id: n.data.id,
      label,
      color: n.data.color ?? undefined,
      metadata: tableRow,
    };
  });

  const links: GraphLink[] = [];
  const entityLinks = new Map<string, { link: GraphLink; names: Set<string> }>();
  for (const { data } of hindsightData.edges ?? []) {
    const link: GraphLink = {
      source: data.source,
      target: data.target,
      color: data.color ?? undefined,
      type: data.linkType || (data.lineStyle === "dashed" ? "temporal" : "semantic"),
      weight: data.weight ?? data.similarity,
    };
    if (link.type !== "entity") {
      links.push(link);
      continue;
    }
    const pair = JSON.stringify([link.source, link.target].sort());
    let entry = entityLinks.get(pair);
    if (!entry) {
      entry = { link, names: new Set() };
      entityLinks.set(pair, entry);
      links.push(link);
    }
    if (data.entityName) entry.names.add(data.entityName);
  }
  for (const { link, names } of entityLinks.values()) {
    link.entities = Array.from(names).sort((first, second) => first.localeCompare(second));
  }

  return { nodes, links };
}
