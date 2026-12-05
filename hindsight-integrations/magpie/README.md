# MnemoSight for Magpie

Run `npm run build` in `../coding-agents` to produce
the plugin in the source checkout and produce
`<repo-root>/dist/client/mnemosight-coding-agents-<version>/`. Both that local
package and the Actions release contain `magpie/` and `coding-agents/` as sibling
directories, matching `hindsight-integrations/`. Magpie locates the installer
at `../coding-agents/dist/installer.js` relative to the plugin directory.

Register the source build with `magpie plugin add <repo-root>/hindsight-integrations/magpie`
or register the packaged build with
`magpie plugin add <repo-root>/dist/client/mnemosight-coding-agents-<version>/magpie`.
Move or extract the whole versioned directory so the two components stay together.

To choose another output directory, run `npm run build -- --outdir <directory>`
or `python scripts/release/build.py --skip-sdk --skip-ui --skip-server --outdir <directory>`
from the project root for the Python entry point.

Magpie's Hindsight page reports the API's `/health` status and opens its bundled management UI at `/ui/`. The UI and memory API share one process and one port. The plugin can start a local `hindsight-api --daemon`; for a remote or separately managed API it only checks health. Install `mnemosight-api` so `hindsight-api` is on PATH, or set `HINDSIGHT_API_COMMAND` to its executable path. The default port is 8888; keep the Magpie `port` option aligned with `apiPort` in the Coding Agents config when changing it.

Configure the model and restart the service in the authenticated `/ui/settings` page. The retired `hindsight-embed ops` profile and independent UI controls are no longer used.

To configure Coding Agent access, initialize the server's PAKE password and enable MCP, then enter the password in the Magpie page's “Coding Agent 凭证” form. The page completes PAKE without sending the password to the plugin host. After it verifies the server proof, the host saves a 30-day Bearer token to `~/.hindsight/coding-agent.json` (or `HINDSIGHT_CONFIG`). The token is tied to the current PAKE verifier and expires on password rotation. The API URL must use HTTPS or a loopback address. Log in again to renew it.

The page communicates with Magpie's options bridge; the plugin host publishes status through `page/.runtime/state.js`. Each click has an exclusive receipt under `~/.hindsight/magpie/requests` to prevent replay after host reloads. Closing Magpie does not stop the shared API service.

The host section compares the version and build checksum of the installed Coding Agents runtime with the bundled package. The Update button replaces the shared runtime. Running host processes load the replacement the next time they load the plugin.

Use the global or per-host switch to pause automatic session write-back. A global pause applies to every host. Resuming uses the individual host settings again. The runtime reads the pause setting before sending a write. Start a new session after resuming if the current session was used while write-back was paused. Magpie migrates legacy injection pauses recorded in its receipts. A separate `disabled: true` setting disables the integration.
