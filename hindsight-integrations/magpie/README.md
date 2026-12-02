# MnemoSight for Magpie

Build Magpie with `npm run build` in `../coding-agents`. The root build stages
this plugin under `magpie/` inside `dist/mnemosight-coding-agents-<version>/`,
beside the Coding Agents package's `dist/` directory, so it ships with the MCP
server, hooks and companion skills. For source-checkout testing, register this
generated directory with `magpie plugin add <repo-root>/hindsight-integrations/coding-agents/magpie`.
To build the client alone, run `python scripts/release/build.py --skip-sdk --skip-ui --skip-server --outdir dist/client`, then register `dist/client/mnemosight-coding-agents-<version>/magpie`.
The build does not create an archive; GitHub Actions packages the uploaded
artifact.

Magpie's Hindsight page reports the API's `/health` status and opens its bundled management UI at `/ui/`. The UI and memory API share one process and one port. The plugin can start a local `hindsight-api --daemon`; for a remote or separately managed API it only checks health. Install `mnemosight-api` so `hindsight-api` is on PATH, or set `HINDSIGHT_API_COMMAND` to its executable path. The default port is 8888; keep the Magpie `port` option aligned with `apiPort` in the Coding Agents config when changing it.

Configure the model and restart the service in the authenticated `/ui/settings` page. The retired `hindsight-embed ops` profile and independent UI controls are no longer used.

To configure Coding Agent access, initialize the server's PAKE password and enable MCP, then enter the password in the Magpie page's “Coding Agent 凭证” form. The page completes PAKE without sending the password to the plugin host. After it verifies the server proof, the host saves a 30-day Bearer token to `~/.hindsight/coding-agent.json` (or `HINDSIGHT_CONFIG`). The token is tied to the current PAKE verifier and expires on password rotation. The API URL must use HTTPS or a loopback address. Log in again to renew it.

The page communicates with Magpie's options bridge; the plugin host publishes status through `page/.runtime/state.js`. Each click has an exclusive receipt under `~/.hindsight/magpie/requests` to prevent replay after host reloads. Closing Magpie does not stop the shared API service.

The host injection section reads the version and build checksum of the shared Coding Agents runtime on disk and of the package bundled with Magpie. Both must match to confirm consistency. One Update button replaces the shared runtime and reads back the deployed build identity. The update leaves host configuration intact. Use a host row to install, uninstall, pause, or resume its injection. A running host process uses the replacement on its next plugin load.
