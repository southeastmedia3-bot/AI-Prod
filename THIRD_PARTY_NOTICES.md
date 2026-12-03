# Third-party notices

This notice covers only dependencies present in the current development
environment. It is not a substitute for each dependency's full license text.
The machine-readable component inventory and exact versions are in
[`sbom.json`](./sbom.json). No third-party source repositories or model weights
are copied into this project.

## Runtime dependencies

- **Pydantic 2.14.1** — MIT License. Copyright Pydantic contributors.
  https://github.com/pydantic/pydantic
- **pydantic-core 2.50.1** — MIT License. Copyright Pydantic contributors.
  https://github.com/pydantic/pydantic-core
- **setuptools 80.9.0** — MIT License. Build-time dependency.
  https://github.com/pypa/setuptools
- **PySide6 6.12.0**, **PySide6_Essentials 6.12.0**, **PySide6_Addons
  6.12.0**, **PySide6_Pdf 6.12.0.140**, **PySide6_WebEngine 6.12.0.140**, and
  **shiboken6 6.12.0** — LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only.
  Copyright The Qt Company Ltd and contributors. See the licenses distributed
  with each wheel and https://www.qt.io/licensing/.

## Development dependencies

- **pytest 8.4.2** — MIT License. https://github.com/pytest-dev/pytest
- **Ruff 0.17.3** — MIT License. https://github.com/astral-sh/ruff
- **annotated-types 0.8.0** — MIT License.
- **colorama 0.4.6** — BSD-3-Clause.
- **iniconfig 2.3.1** — MIT License.
- **packaging 26.3** — Apache-2.0 OR BSD-2-Clause.
- **pluggy 1.7.0** — MIT License.
- **Pygments 2.21.0** — BSD-2-Clause.
- **typing-inspection 0.4.4** — MIT License.
- **typing_extensions 4.16.0** — PSF-2.0.

## Separately installed companion applications

Blender 5.2.1, Comfy Desktop 1.1.8, and their separately managed components
remain under their own upstream licenses and are not redistributed by this
project. ComfyUI server code is GPL-3.0; Blender as a whole is
GPL-3.0-or-later. See [LICENSE_AUDIT.md](./LICENSE_AUDIT.md) before any
packaging or redistribution.
