# License audit

Snapshot date: 2026-10-28. This is a development-stage inventory, not legal
advice or a complete license review of future distributable builds.

## Current application dependencies

| Component | Version | SPDX license observed | Use / obligations |
|---|---:|---|---|
| AI Production Pipeline Studio | 0.1.0 | Not declared | Project license has not yet been selected. Do not redistribute a release until the owner sets the project license and notices policy. |
| Pydantic | 2.14.1 | MIT | Preserve the copyright and license notice if redistributing source/binaries containing it. |
| pydantic-core | 2.50.1 | MIT | Preserve its notice; built as a separate dependency. |
| setuptools | 80.9.0 | MIT | Pinned build-system dependency; not needed by the running application. |
| PySide6 | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | Qt/PySide is dynamically installed in the development environment. A packaged release must select and comply with an available license, ship required notices, preserve relinking/replacement rights under LGPL where applicable, and review Qt modules/plugins and bundled Qt binaries. |
| PySide6_Essentials | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | Same Qt/PySide licensing and packaging review as above. |
| PySide6_Addons | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | Installed as a dependency of the PySide6 meta-package; currently not directly imported. Avoid bundling unused modules when packaging. |
| PySide6_Pdf | 6.12.0.140 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | Transitive PySide module; not directly imported. |
| PySide6_WebEngine | 6.12.0.140 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | Transitive PySide module; not directly imported. WebEngine also has separate third-party notice obligations to review before bundling. |
| shiboken6 | 6.12.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only | PySide support runtime; retain applicable notices and dynamic-linking compliance if distributing. |
| pytest | 8.4.2 | MIT | Development/test-only; not required for end-user runtime. |
| Ruff | 0.17.3 | MIT | Development-only; not required for end-user runtime. |

Transitive development packages and their installed versions are listed in
[`sbom.json`](./sbom.json). Before distribution, regenerate the SBOM from the
actual platform-specific lock and run a complete dependency/license scanner.

## External applications and candidates

- Blender 5.2.1 and Comfy Desktop 1.1.8 are installed separately and are not
  bundled or modified by this repository. Blender is GPL-3.0-or-later as a
  whole; Comfy Desktop's WinGet package metadata reports GPL-3.0. Their source,
  runtime redistribution, and plugin obligations must be audited separately if
  packaging them.
- The ComfyUI server source is GPL-3.0. This application uses its HTTP API and
  does not copy or link its Python source. Keep ComfyUI independently installed.
- LangGraph (MIT), Ollama (MIT), Cline (Apache-2.0), OpenHands (MIT), and
  Prefect (Apache-2.0) were researched as candidates only; none is a current
  project dependency. Verify exact release contents, subcomponent licenses,
  notices, and terms before adoption.
- No model checkpoint, model API, custom node, workflow, font, texture, or
  generated asset is bundled. A user must verify each applicable model/asset
  license and usage restrictions, including commercial restrictions.

## Open items before a distributable release

1. Choose and declare the license for this project's original code.
2. Re-scan the exact locked and bundled dependency graph for the target Windows
   build, including Qt plugins, Qt WebEngine, and native binaries.
3. Produce the required attribution/license bundle and verify LGPL relinking
   requirements for the selected packaging format.
4. Record Blender/ComfyUI installation channels and exact versions in release
   diagnostics; do not bundle these upstream applications without a separate
   redistribution review.
5. Record model and asset licensing in per-asset metadata when model workflows
   are added.
