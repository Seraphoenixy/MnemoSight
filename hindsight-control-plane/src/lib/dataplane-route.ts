/**
 * Maps legacy Next.js BFF `/api/...` paths directly to `hindsight-api-slim` `/v1/default/...` endpoints
 * so the static Vite SPA can talk to the Python FastAPI server without a Node.js proxy layer.
 */

export function resolveDataplanePath(path: string, options?: RequestInit): string {
  if (!path.startsWith("/api/")) {
    return path;
  }

  const [rawPathname, rawSearch = ""] = path.split("?");
  const params = new URLSearchParams(rawSearch);

  const popBankIdFromQuery = (): string => {
    const id = params.get("bank_id") || params.get("agent_id") || "";
    params.delete("bank_id");
    params.delete("agent_id");
    return id;
  };

  const popBankIdFromBody = (): string => {
    if (typeof options?.body === "string") {
      try {
        const parsed = JSON.parse(options.body) as { bank_id?: string };
        if (parsed?.bank_id) return parsed.bank_id;
      } catch {
        // ignore non-JSON body
      }
    }
    return "";
  };

  const qs = () => {
    const s = params.toString();
    return s ? `?${s}` : "";
  };

  if (rawPathname === "/api/version") return `/version${qs()}`;
  if (rawPathname === "/api/health" || rawPathname === "/api/liveness") return `/health${qs()}`;

  if (rawPathname.startsWith("/api/banks")) {
    return `/v1/default/banks${rawPathname.slice("/api/banks".length)}${qs()}`;
  }
  if (rawPathname.startsWith("/api/knowledge-banks")) {
    return `/v1/default/knowledge-banks${rawPathname.slice("/api/knowledge-banks".length)}${qs()}`;
  }
  if (rawPathname.startsWith("/api/working-rules")) {
    return `/v1/default/working-rules${rawPathname.slice("/api/working-rules".length)}${qs()}`;
  }
  if (rawPathname.startsWith("/api/operations/")) {
    const bankId = rawPathname.slice("/api/operations/".length);
    const opId = params.get("operation_id");
    if (opId) {
      params.delete("operation_id");
      return `/v1/default/banks/${bankId}/operations/${encodeURIComponent(opId)}${qs()}`;
    }
    return `/v1/default/banks/${bankId}/operations${qs()}`;
  }
  if (rawPathname.startsWith("/api/stats/")) {
    const rest = rawPathname.slice("/api/stats/".length);
    const [bankId, ...sub] = rest.split("/");
    const suffix = sub.length ? `/${sub.join("/")}` : "";
    return `/v1/default/banks/${bankId}/stats${suffix}${qs()}`;
  }
  if (rawPathname === "/api/recall") {
    const bankId = popBankIdFromBody() || popBankIdFromQuery();
    return `/v1/default/banks/${encodeURIComponent(bankId)}/memories/recall${qs()}`;
  }
  if (rawPathname === "/api/reflect") {
    const bankId = popBankIdFromBody() || popBankIdFromQuery();
    return `/v1/default/banks/${encodeURIComponent(bankId)}/reflect${qs()}`;
  }
  if (rawPathname === "/api/memories/retain" || rawPathname === "/api/memories/retain_async") {
    const bankId = popBankIdFromBody() || popBankIdFromQuery();
    return `/v1/default/banks/${encodeURIComponent(bankId)}/memories${qs()}`;
  }
  if (rawPathname.startsWith("/api/memories/")) {
    const bankId = popBankIdFromQuery() || popBankIdFromBody();
    const sub = rawPathname.slice("/api/memories".length);
    return `/v1/default/banks/${encodeURIComponent(bankId)}/memories${sub}${qs()}`;
  }
  if (rawPathname === "/api/chunks") {
    const chunkId = params.get("chunk_id") || "";
    params.delete("chunk_id");
    return `/v1/default/chunks/${encodeURIComponent(chunkId)}${qs()}`;
  }
  if (rawPathname === "/api/list") {
    const bankId = popBankIdFromQuery();
    return `/v1/default/banks/${encodeURIComponent(bankId)}/memories/list${qs()}`;
  }
  if (rawPathname === "/api/graph") {
    const bankId = popBankIdFromQuery();
    return `/v1/default/banks/${encodeURIComponent(bankId)}/graph${qs()}`;
  }
  if (rawPathname === "/api/observations/tree") {
    const bankId = popBankIdFromQuery();
    return `/v1/default/banks/${encodeURIComponent(bankId)}/observations/tree${qs()}`;
  }
  if (rawPathname === "/api/entities" || rawPathname.startsWith("/api/entities/")) {
    const bankId = popBankIdFromQuery();
    const sub = rawPathname.slice("/api/entities".length);
    return `/v1/default/banks/${encodeURIComponent(bankId)}/entities${sub}${qs()}`;
  }
  if (rawPathname === "/api/pages" || rawPathname.startsWith("/api/pages/")) {
    const bankId = popBankIdFromQuery();
    const sub = rawPathname.slice("/api/pages".length);
    return `/v1/default/banks/${encodeURIComponent(bankId)}/pages${sub}${qs()}`;
  }
  if (rawPathname === "/api/documents" || rawPathname.startsWith("/api/documents/")) {
    const bankId = popBankIdFromQuery();
    const sub = rawPathname.slice("/api/documents".length);
    const docId = params.get("document_id") || "";
    if (docId) {
      params.delete("document_id");
    }
    if (bankId) {
      if (
        docId &&
        (sub === "" || sub === "/chunks" || sub === "/history" || sub === "/reprocess")
      ) {
        return `/v1/default/banks/${encodeURIComponent(bankId)}/documents/${encodeURIComponent(docId)}${sub}${qs()}`;
      }
      return `/v1/default/banks/${encodeURIComponent(bankId)}/documents${sub}${qs()}`;
    }
    return `/v1/default/documents${sub}${qs()}`;
  }
  if (rawPathname === "/api/files/download") {
    const filePath = params.get("path") || "";
    if (filePath.startsWith("/v1/")) return filePath;
  }
  if (rawPathname === "/api/files/retain") {
    let bankId = popBankIdFromQuery();
    if (!bankId && options?.body instanceof FormData) {
      const reqPart = options.body.get("request");
      if (typeof reqPart === "string") {
        try {
          bankId = (JSON.parse(reqPart) as { bank_id?: string }).bank_id || "";
        } catch {
          // ignore
        }
      }
    }
    return `/v1/default/banks/${encodeURIComponent(bankId)}/files/retain${qs()}`;
  }

  return `/v1/default${rawPathname.slice("/api".length)}${qs()}`;
}
