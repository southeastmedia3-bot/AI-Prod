# AI Production Pipeline Studio VS Code extension

The extension talks to the desktop application only through its authenticated
loopback API. It does not contain model credentials, launch external processes,
or expose the Studio API outside the local machine.

## Development

1. Install Node.js and npm from an approved source.
2. From this directory, run `npm install`, `npm test`, and `npm run compile`.
3. Open this directory in VS Code, press F5, then run **AI Production Studio:
   Configure Connection** from the Command Palette.
4. In the desktop app, click **Copy VS Code connection token** and paste the
   token into the extension prompt. VS Code stores it in `SecretStorage`.
5. Submit and watch tasks, cancel them, inspect registered artifacts, compare
   two scripts with the diff editor, or open connection diagnostics through the
   Command Palette.

The API base URL defaults to `http://127.0.0.1:8765`. Only `localhost` and
`127.0.0.1` HTTP URLs are accepted. Task progress is read from the desktop
application's persisted queue; cancellation requests are forwarded to that
application.
