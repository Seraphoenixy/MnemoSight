# ADR-009: Local Multi-Device Memory Synchronization

- **状态**：已废止。提交 cbb3422 移除了跨设备对象同步。
- **Context**. Local PostgreSQL replicas synchronize frequently. The relay supplies the authoritative version of synchronized objects. Local writes awaiting confirmation require retry and recovery handling.
- **Decision**:
  1. **Transactional Change Log (`sync_object_state`, `sync_change_log`)**: Track mutations in the same PostgreSQL transaction as business writes, combining semantic aggregate logging (`mark_sync_tx_managed`) with fallback row triggers (`mark_sync_applying` suppresses remote-apply echoes). Query local pending state via `MAX(seq)` on `sync_change_log`.
  2. **Protocol v3 Object-Level Relay (`hindsight-sync-server`)**: Replace whole-database ZIP exchanges with ordered causal object logs, content-addressed SHA-256 binary blobs (`/v3/blobs`), paginated baselines (`/v3/baseline`), per-replica cursors (`out_seq`, `in_seq`), and `409 Conflict` fencing against stale v1/v2 clients once v3 is bootstrapped.
  3. **Remote-First Reconciliation**. Join from the current baseline and upload independent local objects. Order incoming changes by their relay sequence. Retain deletion receipts by identity digest after the change log expires. When the relay replaces a pending local version, save recovery snapshots for CLI inspection and restore. See [sync maintenance](../../maintenance/linux-sync.md).
  4. **Lifecycle Auto-Sync & Device Credentials**: Run `SyncScheduler` in the daemon lifespan (immediate check, 15s default cadence, write-commit and window-focus wakeups, shared concurrency lock, deferral during active async ops, and clean shutdown) backed by per-device bearer credentials (`/v3/devices`) with independent rotation and revocation (`403 Forbidden`).
