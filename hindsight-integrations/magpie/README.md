# MnemoSight for Magpie

Build Magpie with `npm run build` in `../coding-agents`. The root release build
puts this plugin at `package/magpie/` inside the combined
`mnemosight-coding-agents-<version>.tgz` artifact, so it ships with the MCP
server, hooks and companion skills. For source-checkout testing, register this
directory with `magpie plugin add <repo-root>/hindsight-integrations/magpie`.

Magpie's Hindsight page reports the API's `/health` status and opens its bundled management UI at `/ui/`. The UI and memory API share one process and one port. The plugin can start a local `hindsight-api --daemon`; for a remote or separately managed API it only checks health. Install `mnemosight-api` so `hindsight-api` is on PATH, or set `HINDSIGHT_API_COMMAND` to its executable path. The default port is 8888; keep the Magpie `port` option aligned with `apiPort` in the Coding Agents config when changing it.

Configure the model and restart the service in the authenticated `/ui/settings` page. The retired `hindsight-embed ops` profile and independent UI controls are no longer used.

To configure Coding Agent access, initialize the server's PAKE password and enable MCP, then enter the password in the Magpie page's “Coding Agent 凭证” form. The page completes PAKE without sending the password to the plugin host. After it verifies the server proof, the host saves a 30-day Bearer token to `~/.hindsight/coding-agent.json` (or `HINDSIGHT_CONFIG`). The token is tied to the current PAKE verifier and expires on password rotation. The API URL must use HTTPS or a loopback address. Log in again to renew it.

The page communicates with Magpie's options bridge; the plugin host publishes status through `page/.runtime/state.js`. Each click has an exclusive receipt under `~/.hindsight/magpie/requests` to prevent replay after host reloads. Closing Magpie does not stop the shared API service.
