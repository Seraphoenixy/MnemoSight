# AGENTS.md

See [CLAUDE.md](./CLAUDE.md) for project documentation and coding conventions.

For the first Hindsight lookup in Codex, call `mcp__hindsight__hindsight_search_pages` directly with a focused `query`. The current workspace is inferred. Keep the output to the relevant ranked snippets, then read a specific page by ID when its full body is needed.
