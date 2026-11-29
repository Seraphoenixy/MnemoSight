# MnemoSight

Self-hosted long-term engineering memory for AI coding agents — shared working rules, offline dream consolidation, and cross-device sync.

> Independently evolved from [vectorize-io/hindsight](https://github.com/vectorize-io/hindsight). Internal packages, CLI binaries, and MCP tool identifiers (`hindsight-*`) are preserved for compatibility with upstream bugfix porting and local runtime paths.

---

## Overview

MnemoSight retains Hindsight's core memory model (world facts, experience facts, observations, mental models, and curated project pages) and adapts the stack for self-hosted, multi-device coding-agent workflows:

- **Shared Working Rules**: Revision-tracked global and project-scoped behavioral rules (`hindsight_working_rules`, `hindsight_manage_working_rules`) injected into agent sessions when revisions change.
- **Dream Offline Consolidation**: Scheduled/offline synthesis and organization over accumulated bank history.
- **Cross-Device Sync (`hindsight-sync-server`)**: Synchronization server for sharing banks, pages, and working rules across workstations.
- **Streamlined Coding-Agent Integration (`hindsight-integrations/coding-agents`)**:
  - Retrieval-only automatic hook injection (`autoInject: "recall"` / `"pages"` / `"none"`), without automatic sub-LLM synthesis on prompt hooks.
  - Consolidated `hindsight_search_pages(query?, full?)` (omitting `query` lists project pages; `full: true` returns full page bodies directly) alongside `hindsight_read_page(page_id)`.
  - Concise single-line periodic `<hindsight_page_refresh>` reminders.
- **Control Plane UI (`hindsight-control-plane`)**: Next.js management interface covering banks, pages, `/working-rules`, `/sync`, `/local`, and activity summaries.
- **Trimmed Repository Scope**: Omits `docker/`, `hindsight-all`, `hindsight-cli`, `hindsight-clients/{python,rust}`, and `hindsight-integrations/local-ml`.

---

## Repository Layout

| Directory | Description |
| :--- | :--- |
| [`hindsight-api-slim/`](./hindsight-api-slim) | Python/FastAPI memory API server (`hindsight-api`, PostgreSQL / `pgvector` / `pg0`) |
| [`hindsight-embed/`](./hindsight-embed) | Embedded daemon manager and local launcher (`hindsight-embed`) |
| [`hindsight-control-plane/`](./hindsight-control-plane) | Next.js Control Plane web UI |
| [`hindsight-sync-server/`](./hindsight-sync-server) | Cross-device memory & working-rules sync server |
| [`hindsight-integrations/coding-agents/`](./hindsight-integrations/coding-agents) | MCP server, session/prompt/stop hooks, and skills for coding agents |
| [`hindsight-clients/typescript/`](./hindsight-clients/typescript) | TypeScript SDK (`@vectorize-io/hindsight-client`) |
| [`hindsight-dev/`](./hindsight-dev) | Local development utilities and benchmarks |
| [`hindsight-docs/`](./hindsight-docs) | Documentation and private maintenance records (`docs-private/`) |

---

## Quick Start

### 1. API Server

```bash
# Configure environment variables (LLM provider, API key, database URL if using external PostgreSQL)
# Then start the local API daemon or server:
cd hindsight-api-slim
uv run hindsight-api
```

Default API endpoint: `http://localhost:8888` (health check: `GET /health`).

### 2. Control Plane UI

```bash
cd hindsight-control-plane
npm install
npm run build
node .next/standalone/server.js
```

Default UI endpoint: `http://localhost:18888` (or `http://localhost:9999` in standard dev mode).

### 3. Coding Agents Integration

```bash
cd hindsight-integrations/coding-agents
npm install
npm run skill:build
npm run build
```

---

## Maintenance & Documentation

- [CLAUDE.md](./CLAUDE.md) — Repository development commands and conventions
- [Private Maintenance Index](./hindsight-docs/docs-private/index.md) — Architecture decisions (ADRs), sync records, and troubleshooting
- [Upstream Sync Status](./hindsight-docs/docs-private/upstream/index.md) — Tracked upstream boundary and cherry-pick / port logs
