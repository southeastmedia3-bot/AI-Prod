# Graph Core Architecture and Compatibility

## Initial vertical slice

The desktop application now has an editable Qt Graphics View canvas backed by a
versioned, JSON-serializable graph model. A graph project stores node IDs,
versions (currently version 1 for the implemented node definitions),
parameters, execution/cache state, canvas positions, and typed connections.
Project writes use a temporary file followed by atomic replacement.

The tested executable core contains:

- **Image Read** — validates the actual input path, decodes the image with Qt's
  `QImageReader`, records dimensions, alpha, format, byte count, and a SHA-256
  content hash. Its path parameter is present in the inspector when the node
  is first created and when older projects omit the parameter.
- **Image Copy** — accepts a typed image socket, decodes/verifies the source,
  and writes a uniquely named copy without overwriting different existing
  content. Its output-directory parameter is also initialized for the inspector.
- A selected-node scheduler that runs required upstream nodes in topological
  order, rejects cycles and incompatible sockets, reports failure and waiting
  states, and bypasses a disabled single-input node.
- Cache keys built from the node implementation version, normalized
  parameters, source content identity, and upstream output metadata. Editing
  parameters invalidates that node and only its downstream dependents.
- A Qt canvas with movable/selectable nodes, visible typed sockets and edges,
  pan and zoom, parameter inspector, output metadata and image preview, connection
  controls, selected/full-graph execution, disable/bypass, delete, and
  save/open controls.

Qt's existing Graphics View and image-decoding APIs were used. No node-graph
framework or image dependency was added. This reduces packaging and licensing
surface for the first increment; the canvas currently supports a narrow subset
and is not represented as a Nuke-equivalent compositor.

## Validation performed

The graph unit tests use real temporary PNGs created with Qt, decode/copy those
files, verify content hashes and cached execution, invalidate changed outputs,
reject cycles and invalid sockets, exercise selected-node dependencies and
disabled-node bypass, verify failure propagation, and round-trip/migrate graph
project JSON. The editor was instantiated in an offscreen Qt smoke test and
its canvas, selection inspector, and parameter invalidation behavior are
covered by a focused test.

A separate real run used an actual 1280×720 Blender render frame. The saved
sample project reopened, copied/decoded the source image, and reused its
persisted cache on a second execution:
`%LOCALAPPDATA%\AIProductionPipelineStudio\output\graph-samples\sample_image_copy.aipgraph`.

## Compatibility and current limitations

- Image formats are limited to those the installed Qt image plugins can decode.
  EXR is deliberately not offered by this first reader because the active Qt
  installation does not advertise an EXR reader.
- Media paths are currently stored as absolute paths; portable
  project-relative references and missing-media relinking are not implemented.
- Graph execution is currently synchronous in the editor. Cancellation,
  background resource scheduling, and durable graph-run recovery are not yet
  implemented.
- Implemented node types are limited to Image Read and Image Copy. Video,
  audio, 3D, compositing, AI, and render nodes remain future increments.
- Schema version 0 graph projects are migrated to version 1. Future schema
  migrations must be added explicitly.
- Cache metadata is stored in the graph project. The project does not embed
  media or large outputs.

## Upstream strategy

The initial implementation uses PySide6 already required by the desktop
application. NodeGraphQt, Natron, OpenImageIO, OpenTimelineIO, OpenColorIO, and
additional media libraries are not integrated by this increment; no upstream
license or compatibility claim is made for those components.
