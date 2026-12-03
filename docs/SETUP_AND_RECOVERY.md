# Setup and Recovery

## Local application

1. Install Blender and ComfyUI using approved distribution channels.
2. Start ComfyUI on loopback only. The Studio defaults to
   `http://127.0.0.1:8188`; do not expose the unauthenticated ComfyUI API to a
   network.
3. Configure the Blender executable and, if required, an explicit ComfyUI
   startup executable/arguments in **Configure paths**.
4. Configure an API-format ComfyUI workflow and explicit positive/negative
   prompt node/input mappings. Only the configured prompt strings are modified.
   The workflow also needs its required checkpoint and custom nodes installed.
5. Run the Blender and ComfyUI checks before submitting generation work.

Settings, SQLite task records, logs, encrypted local bridge credentials, and
application-managed outputs are stored under
`%LOCALAPPDATA%\AIProductionPipelineStudio`. Generated ComfyUI assets are placed
in the app-managed asset directory unless a configured, allowed project root is
selected.

## VS Code extension

The desktop application starts an authenticated API bound only to
`127.0.0.1:8765` by default. Windows DPAPI encrypts its token for the current
Windows user in `credentials.dpapi`.

1. Install Node.js/npm and VS Code using an approved method.
2. In `vscode-extension`, run `npm install`, `npm test`, and `npm run compile`.
3. Open `vscode-extension` in VS Code and press F5 to launch the Extension
   Development Host.
4. In the desktop app, click **Copy VS Code connection token**. In the
   Extension Host, run **AI Production Studio: Configure Connection** and paste
   the token. VS Code stores it in `SecretStorage`.
5. Use the extension Command Palette for task submission, progress monitoring,
   cancellation, artifact access, script diffs, and diagnostics.

The API is loopback-only and bearer-authenticated. Its token grants access to
task creation, task details, cancellation, and local diagnostics; treat it as a
credential. Do not paste it into source control, logs, or messages. The token is
not sent over the network by the extension except to the configured loopback
address.

## Task recovery

- Tasks and status events are persisted in SQLite. On startup, a task left in an
  active state is marked failed with a recovery explanation; it is not assumed
  safe to replay an external ComfyUI generation automatically.
- Tasks blocked by prerequisites remain visible as
  `waiting_for_dependencies`. A failed/cancelled prerequisite causes dependent
  tasks to fail with a diagnostic.
- Review a failed task's error details and event log before using **Retry
  selected**. Retry count and the next retry time are persisted. Retry delay
  grows exponentially up to the configured limit.
- Blender task cancellation stops its local subprocess. A queued ComfyUI prompt
  may be removed, but already-running server work may continue; verify ComfyUI
  history and output state before retrying.
- Keep the Studio closed before making a simple file-level backup of its
  database. For a live backup, use SQLite's backup API rather than copying the
  database while writes are active. Preserve the matching output/assets
  directories. DPAPI-encrypted credentials are tied to the Windows user and
  should not be assumed portable to another account or machine.
- If the app cannot reopen its database, preserve the original database and
  logs before attempting repair. Do not delete the original as a recovery step.

## Git installation and initialization

Git is available and this workspace is already a repository. Use `git status`
to inspect the worktree before editing or staging. Review ignore rules for
credentials, generated renders/assets, model weights, caches, virtual
environments, and private project files before staging. Do not initialize a
second repository inside this workspace.

## Known gaps

- Image and video generation use separately configured local ComfyUI workflows;
  Qwen-assisted shot planning uses a separate local OpenAI-compatible endpoint.
  Hosted-provider routing and automated model-quality comparison are not
  implemented.
- The Director can queue local shot generation and assemble reviewed video,
  but prompt-directed Blender composition and a complete automated
  approval-to-delivery pipeline remain outstanding.
- On 2026-12-01, ComfyUI was not responding; the VS Code extension compiled and
  its two automated tests passed. A VS Code Extension Host acceptance run
  remains unverified.
