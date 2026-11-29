# Local Memory Synchronization (v3 Object Sync)

Multi-device synchronization for local Hindsight PostgreSQL replicas using `hindsight-sync-server`.

## Overview

Each device runs an independent local PostgreSQL database and remains completely usable offline. Changes are tracked inside each PostgreSQL write transaction (`sync_object_state` and `sync_change_log`) and synchronized incrementally through a standalone Linux Go relay (`hindsight-sync-server`).

- **Protocol v3 (Object-Level Sync)**: Synchronizes individual objects (`working_rule`, `bank`, `directive`, `document` with chunks/facts/entities/causal links, `memory_unit`, `observation`, `mental_model`, `knowledge_page`, `kb_document`, `webhook`) plus content-addressed attachments (`v3/blobs/<sha256>`).
- **Causal Merge & Immediate Deletion**: Disjoint edits on different objects merge automatically across replicas. A client `op='delete'` removes the object from the relay immediately; the append-only change log remains the deletion receipt, and an authoritative protocol-2 baseline represents the object's absence. Explicit restores generate new causal versions (`op='restore'`).
- **Per-Object Conflict Audit & Restore**: Concurrent conflicting edits to the same object keep the configured winner (default `remote` when `HINDSIGHT_SYNC_AUTO_RESOLVE=true`) while persisting the full local/remote snapshots and origin device IDs into `sync_conflicts` BEFORE applying the change. Both CLI and Control Plane allow line/JSON comparison, confirmation with notes, and optimistic-locked object restoration (`--expected-version`).
- **Rebuildable vs Synced Data**: Canonical documents, facts, entities, causal links, observations, mental models, working rules, directives, pages, webhooks, and KB documents/passages are synced transactionally; `bank_stats_cache`, FTS vectors, and per-bank vector indexes remain derived/local.

## 历史保留与空间回收

中继在启动时及每小时执行一次维护，也可通过管理员令牌认证的 `POST /v3/maintenance` 触发。`GET /v3/maintenance` 返回当前日志大小、最早可用序号及保留策略。

| 配置 | 默认值 | 行为 |
|---|---|---|
| `HINDSIGHT_SYNC_HISTORY_RETENTION_DAYS` | `30` | 超期变更退出增量窗口 |
| `HINDSIGHT_SYNC_HISTORY_MAX_BYTES` | `67108864` | 维护时保留的日志字节目标；至少保留最后一条记录 |
| `HINDSIGHT_SYNC_BLOB_GRACE_HOURS` | `24` | 无引用附件在宽限期结束后回收 |

这些参数必须为正整数。日志上限在维护周期执行时生效，两个周期之间的新增变更会暂时超过目标。当前有效对象及被引用附件随有效数据增长，不受历史窗口限制；`HINDSIGHT_SYNC_MAX_BYTES` 仍只限制单次附件上传。

附件标记范围包括当前对象、保留的历史变更和仍在使用的分页基线。上传中的临时文件不参与附件清扫；新上传的无引用文件受宽限期保护。变更日志通过稀疏序号索引定位，不再为每页拉取重复扫描全部历史。

对象状态保存在 `v3/objects/<key-hash>.json`，普通提交的恢复日志只包含变更对象。启动时会导入旧 `objects.json`，持久化完成标记后移除旧文件；中断的迁移和提交可在下次访问时继续。维护替换日志与对象删除共用提交恢复流程。基线分页固定在首个请求取得的状态，最多缓存两个基线，空闲五分钟后过期。

客户端提交永久删除时，中继立即删除对应对象记录，并在 `changes.jsonl` 保留删除事件；删除事件是唯一的删除凭证，不写入对象墓碑。中继启动和周期维护会立即清理旧版本遗留的 `Deleted` 对象，并按删除事件把 `baseline_protocol` 切到 2。协议 2 基线具有缺席删除语义：缺席删除只涉及之前有共同中继版本的对象，未上传的新对象保留；基线压缩后，缺席的待上传创建会先进入 `sync_conflicts`，再按 local/remote 策略处理。此时无法仅凭本地零版本区分“从未上传”和“上传成功但确认丢失”，因此载荷须先保存到冲突记录。库级删除也会先捕获未上传子对象的载荷。基线保留的独立记忆不会随来源文档的缺席删除而被级联清除。

客户端通过 `X-Hindsight-Baseline-Protocol: 2` 声明支持。首次永久删除把中继切到协议 2 后，旧客户端的基线与推送请求返回 HTTP 426，需升级客户端。部署时应先更新所有客户端，再更新中继。旧游标若落在保留窗口之前，会收到 `reset_required` 并改用基线；不要直接截断日志。

新对象布局及压缩后的日志不能由旧中继直接读取。迁移验证窗口可以使用临时备份；服务通过隔离数据验证和线上端点检查后，必须删除该临时备份。服务器不保留更新完成后的回退归档。

冲突记录引用的附件按摘要保存到本地 `file_storage` 的 `sync-conflict-blobs/` 命名空间。两侧使用相同存储键但内容不同时，各版本分别保留；恢复冲突时先恢复所选附件，再应用对象载荷，因此不依赖中继继续保留历史附件。

## Relay Deployment (Linux)

1. Build or unpack `hindsight-sync-server-linux-{x64,arm64}.tar.gz`.
2. Configure environment for the systemd unit:
   - `HINDSIGHT_SYNC_DATA_DIR`: persistent relay directory (default `$XDG_DATA_HOME/hindsight-sync`)
   - `HINDSIGHT_SYNC_TOKEN`: admin/bootstrap bearer token (>= 32 printable non-space ASCII characters)
   - `HINDSIGHT_SYNC_PORT`: loopback bind port (default `9078`, always bound to `127.0.0.1`)
   - `HINDSIGHT_SYNC_MAX_BYTES`: single payload/blob cap (default `536870912`)
3. Place a TLS-terminating reverse proxy (e.g., Caddy/Nginx HTTPS) in front of `127.0.0.1:9078`. Forward `/v3/`, including `/v3/auth/`. Clients refuse non-HTTPS remote URLs and disable HTTP redirects (`allow_redirects=False`).

## Client & Automatic Sync Configuration

Set on each Hindsight API / daemon process:

- `HINDSIGHT_SYNC_RELAY_URL`: HTTPS relay URL (HTTP permitted for loopback testing only)
- `HINDSIGHT_SYNC_TOKEN`: optional if a device credential is already saved by PAKE login. Existing administrator and provisioned device tokens also work.
- `HINDSIGHT_SYNC_STATE_DIR`: private `0700` directory storing `device.json` and `client.lock`
- `HINDSIGHT_SYNC_AUTO_ENABLED`: `true` (default) to start automatic lifecycle scheduler
- `HINDSIGHT_SYNC_INTERVAL_SECONDS`: `15` (default) check cadence; checks run `HEAD /v3/status` + local `MAX(seq)` HWM and transfer zero memory bodies when unchanged
- `HINDSIGHT_SYNC_AUTO_RESOLVE`: `true` (default) keeps remote on true same-object conflict
- `HINDSIGHT_SYNC_BATCH_MAX_ITEMS`: `100`
- `HINDSIGHT_SYNC_BATCH_MAX_BYTES`: `4194304` (4 MiB)

When auto-sync is disabled, both timer and focus checks are suspended. Manual sync remains available. A rejected credential suspends automatic requests until the local credential changes or a manual retry succeeds. A rate-limited relay can delay the next request with `Retry-After`.

When joining a second replica that already holds independent data alongside a populated relay, automatic sync pauses in `needs_prefer` until an operator chooses `hindsight-admin sync --prefer local|remote <url> --state-dir <dir>` (or confirms in Control Plane `/local` -> **Sync**).

## Per-Device Credentials & Revocation

### Master-password login (PAKE)

With the relay administrator token set in `HINDSIGHT_SYNC_TOKEN`, run this once to set the master password:

```bash
hindsight-admin sync-device pake-init https://sync.example.com
```

In the local Control Plane, open **Local Management → Sync**, select the profile, and enter the relay URL and master password under **Sync Server**. The profile's API daemon must be running. A successful login saves the address and device credential for that profile and takes effect immediately. Automatic sync runs according to the profile's existing sync settings.

For command-line clients, use the same state directory as the sync daemon:

```bash
hindsight-admin sync-device login https://sync.example.com --name laptop-a --state-dir ~/.local/share/hindsight-sync-a
```

Both commands prompt privately. The client derives an access secret with PBKDF2-HMAC-SHA256 (600,000 rounds) and verifies the relay's SRP-6a server proof. The relay stores the registration salts and verifier in `pake.json`, and keeps each login challenge in memory for up to two minutes and one verification attempt. The master password and derived secret stay on the client.

The daemon uses the saved `device.json` for unattended sync. Device tokens remain valid across relay restarts until rotated or revoked. Reusing an existing device ID requires its current token as well as a successful PAKE login. Revocation blocks that ID, and holders of the master password can still enroll a new device. The relay administrator token remains valid for administration and compatibility. PAKE covers authentication, while HTTPS protects sync traffic.

### Direct administration

```bash
# List active/revoked devices
hindsight-admin sync-device list https://sync.example.com

# Provision a dedicated token and save device.json locally
hindsight-admin sync-device register https://sync.example.com --name laptop-a --state-dir ~/.local/share/hindsight-sync-a

# Rotate compromised or aging token
hindsight-admin sync-device rotate https://sync.example.com dev-xxxx --state-dir ~/.local/share/hindsight-sync-a

# Revoke a lost device permanently (blocks reads/writes with HTTP 403 while other devices keep syncing)
hindsight-admin sync-device revoke https://sync.example.com dev-xxxx
```

## Conflict Review & Restore

```bash
# List pending and historical object conflicts (plus legacy snapshot conflicts)
hindsight-admin sync-conflicts --state-dir ~/.local/share/hindsight-sync-a

# Inspect side-by-side metadata and unified JSON diff
hindsight-admin sync-conflicts --show <conflict-id> --diff

# Confirm review with audit note
hindsight-admin sync-conflicts --confirm <conflict-id> --note "Verified merged version"

# Restore local or remote payload with optimistic version check (prevents overwriting newer edits)
hindsight-admin sync-conflicts --restore <conflict-id> --side local --expected-version <cur_ver> --note "Keep local edit"
```

## Upgrading from v1/v2 Snapshot Sync

1. Run database migrations (`hindsight-admin run-migrations`) to install `sync_object_state`, `sync_change_log`, `sync_cursors`, and `sync_conflicts` plus capture triggers.
2. Stop writes to the replica during its one-time upgrade. Run `hindsight-admin sync <relay-url> --state-dir <dir> --prefer remote` to adopt the legacy relay snapshot, or use `--prefer local` to publish the designated local library. Use the original relay credential to read the legacy revision. The relay checks that revision again before activating v3. Bootstrap then uploads the library in bounded batches. Run sync again if there is any remaining backlog.
3. Once v3 is active, `/v1/snapshot`, `/v2/manifest`, and `/v2/blocks` return `409 Conflict`. Keep the legacy archive as a recovery copy until the migrated library has been verified. Supply the relay administrator credential explicitly in the Control Plane device panel or the `X-Hindsight-Sync-Admin-Token` header when managing devices through the local API.
4. Historical `state_dir/conflicts/*.json` and `conflict-*.zip` records remain readable via `hindsight-admin sync-conflicts --state-dir <dir>`.
