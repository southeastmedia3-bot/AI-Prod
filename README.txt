BLENDER STUDIO — LOCAL MVP

A starter Windows desktop app that sends a simple video edit to Blender's Video Sequence Editor.

WHAT IT DOES
- Runs locally on Windows.
- Select a source video, Blender executable, output folder, resolution and frame rate.
- Adds an optional title overlay.
- Exports an MP4 through Blender in background mode.

REQUIREMENTS
- Windows 10/11
- Blender installed
- Python 3.10+ available as "python", "python3", or via the Windows "py" launcher (Tkinter included in most Windows Python installs)

RUN
1. Extract this ZIP.
2. Double-click run_app.bat.
3. If Python is not on PATH, the launcher will try the Windows Python launcher automatically.
4. Browse to blender.exe (often inside C:\Program Files\Blender Foundation\Blender <version>\).
5. Choose video and output folder, then click BUILD & RENDER MP4.
6. Test with a short clip first.

MVP LIMITATIONS
This is a starter build, not a full nonlinear editor. It currently creates one video strip and an optional text strip. Multi-clip trimming, audio mixing, keyframed motion graphics, transitions, project files, render queue and templates are not included yet. Blender's VSE API can vary between versions; if a Blender version reports an API error, the generated script may need version-specific adjustment.

BUSINESS ROADMAP
Phase 1: multi-clip timeline, trim/split, audio controls, fades, save/load projects.
Phase 2: reusable motion-graphics templates, lower thirds, logo reveals, kinetic typography, animated 3D titles and brand presets.
Phase 3: batch exports, naming conventions, render queue, client profiles, logs and error recovery.
Phase 4: team dashboard, asset library, approval versions, roles and delivery checklist.

Recommended approach: use this app as the workflow layer and Blender as the rendering/animation engine.
