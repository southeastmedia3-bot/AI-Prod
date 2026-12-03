import os, json, subprocess, threading, tkinter as tk
from tkinter import ttk, filedialog, messagebox

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".blender_studio_config.json")

def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f: return json.load(f)
    except Exception: return {}

def save_config(data):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f: json.dump(data, f, indent=2)
    except Exception: pass

def make_blender_script(video, output, title, width, height, fps, quality):
    # Safely encode user text/path as Python string literals.
    import reprlib
    video_lit, output_lit, title_lit = repr(video), repr(output), repr(title)
    return f"""
import bpy, os
video_path = {video_lit}
output_path = {output_lit}
title_text = {title_lit}
width, height, fps = {width}, {height}, {fps}
quality = {quality!r}

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.sequence_editor_create()
editor = scene.sequence_editor
strips = editor.strips if hasattr(editor, 'strips') else editor.sequences
movie = strips.new_movie(name='Source Video', filepath=video_path, channel=1, frame_start=1)
duration = max(1, int(movie.frame_duration))
scene.frame_start, scene.frame_end = 1, duration
scene.render.fps = fps
scene.render.resolution_x, scene.render.resolution_y = width, height
scene.render.resolution_percentage = 100
# Blender 5 only offers video formats after switching the media type.
if hasattr(scene.render.image_settings, 'media_type'):
    scene.render.image_settings.media_type = 'VIDEO'
scene.render.image_settings.file_format = 'FFMPEG'
scene.render.ffmpeg.format = 'MPEG4'
scene.render.ffmpeg.codec = 'H264'
scene.render.ffmpeg.constant_rate_factor = quality
scene.render.ffmpeg.ffmpeg_preset = 'GOOD'
scene.render.filepath = output_path
scene.render.use_file_extension = True
scene.render.use_sequencer = True
scene.render.use_compositing = False

if title_text.strip():
    # Blender 5 sizes effect strips with 'length'; older releases use 'frame_end'.
    effect_parameters = strips.bl_rna.functions['new_effect'].parameters
    span = {{'length': duration}} if 'length' in effect_parameters else {{'frame_end': duration}}
    text_strip = strips.new_effect(name='Title Overlay', type='TEXT', channel=2, frame_start=1, **span)
    text_strip.text = title_text
    text_strip.font_size = max(28, int(height * 0.055))
    text_strip.location = (0.5, 0.12)
    if hasattr(text_strip, 'anchor_x'):
        text_strip.anchor_x, text_strip.anchor_y = 'CENTER', 'CENTER'
    else:
        text_strip.align_x, text_strip.align_y = 'CENTER', 'CENTER'
    text_strip.use_shadow = True
    text_strip.blend_type = 'ALPHA_OVER'

bpy.ops.render.render(animation=True)
print('BLENDER_STUDIO_RENDER_COMPLETE')
"""

class BlenderStudioApp:
    def __init__(self, root):
        self.root = root
        root.title("Blender Studio — Video & Motion Graphics")
        root.geometry("900x700")
        root.minsize(760, 620)
        self.config = load_config()
        self.video = tk.StringVar()
        self.blender = tk.StringVar(value=self.config.get("blender_path", ""))
        self.output = tk.StringVar()
        self.title = tk.StringVar(value="Your Title Here")
        self.resolution = tk.StringVar(value="1920 × 1080")
        self.fps = tk.StringVar(value="30")
        self.quality = tk.StringVar(value="HIGH")
        self.status = tk.StringVar(value="Ready — choose a video and Blender executable.")
        self.build_ui()

    def build_ui(self):
        self.root.configure(bg="#10151d")
        style = ttk.Style()
        try: style.theme_use("clam")
        except Exception: pass
        style.configure("TFrame", background="#10151d")
        style.configure("TLabel", background="#10151d", foreground="#e8edf5", font=("Segoe UI", 10))
        style.configure("Header.TLabel", font=("Segoe UI", 22, "bold"), foreground="#ffffff")
        style.configure("Sub.TLabel", foreground="#aab6c8")
        style.configure("TButton", font=("Segoe UI", 10), padding=7)
        outer = ttk.Frame(self.root, padding=24); outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="BLENDER STUDIO", style="Header.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Local-first video editing • title graphics • Blender rendering", style="Sub.TLabel").pack(anchor="w", pady=(3, 18))
        self.section(outer, "01  SOURCE VIDEO")
        self.file_row(outer, "Video file", self.video, self.pick_video)
        self.file_row(outer, "Blender executable", self.blender, self.pick_blender)
        self.file_row(outer, "Output folder", self.output, self.pick_output)
        self.section(outer, "02  EDIT SETTINGS")
        grid = ttk.Frame(outer); grid.pack(fill="x", pady=(0, 12))
        ttk.Label(grid, text="Resolution").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=5)
        ttk.Combobox(grid, textvariable=self.resolution, values=["1920 × 1080", "3840 × 2160", "1080 × 1920", "1080 × 1080"], state="readonly", width=18).grid(row=0, column=1, sticky="w", padx=(0, 24), pady=5)
        ttk.Label(grid, text="FPS").grid(row=0, column=2, sticky="w", padx=(0, 8), pady=5)
        ttk.Combobox(grid, textvariable=self.fps, values=["24", "25", "30", "50", "60"], state="readonly", width=8).grid(row=0, column=3, sticky="w", pady=5)
        ttk.Label(grid, text="Render quality").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=5)
        ttk.Combobox(grid, textvariable=self.quality, values=["HIGH", "MEDIUM", "LOW"], state="readonly", width=18).grid(row=1, column=1, sticky="w", pady=5)
        ttk.Label(outer, text="Title overlay (leave blank for no title)").pack(anchor="w", pady=(2, 5))
        ttk.Entry(outer, textvariable=self.title).pack(fill="x", pady=(0, 16))
        buttons = ttk.Frame(outer); buttons.pack(fill="x", pady=(0, 14))
        self.render_btn = ttk.Button(buttons, text="▶  BUILD & RENDER MP4", command=self.start_render)
        self.render_btn.pack(side="left")
        ttk.Button(buttons, text="Open output folder", command=self.open_output).pack(side="left", padx=10)
        self.progress = ttk.Progressbar(outer, mode="indeterminate"); self.progress.pack(fill="x", pady=(0, 8))
        ttk.Label(outer, textvariable=self.status, style="Sub.TLabel", wraplength=820).pack(anchor="w")
        ttk.Label(outer, text="MVP: one source video + optional title overlay. Multi-clip editing, keyframed motion graphics and transitions are planned next.", style="Sub.TLabel", wraplength=820).pack(anchor="w", pady=(18, 0))

    def section(self, parent, text):
        ttk.Label(parent, text=text, font=("Segoe UI", 11, "bold"), foreground="#76d7ff").pack(anchor="w", pady=(8, 8))

    def file_row(self, parent, label, variable, command):
        row = ttk.Frame(parent); row.pack(fill="x", pady=4)
        ttk.Label(row, text=label, width=19).pack(side="left")
        ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(row, text="Browse…", command=command).pack(side="right")

    def pick_video(self):
        p = filedialog.askopenfilename(title="Choose source video", filetypes=[("Video files", "*.mp4 *.mov *.mkv *.avi *.webm"), ("All files", "*.*")])
        if p:
            self.video.set(p)
            if not self.output.get(): self.output.set(os.path.dirname(p))

    def pick_blender(self):
        p = filedialog.askopenfilename(title="Choose blender.exe", filetypes=[("Blender executable", "blender.exe"), ("All files", "*.*")])
        if p:
            self.blender.set(p); self.config["blender_path"] = p; save_config(self.config)

    def pick_output(self):
        p = filedialog.askdirectory(title="Choose output folder")
        if p: self.output.set(p)

    def open_output(self):
        p = self.output.get().strip()
        if not p or not os.path.isdir(p):
            messagebox.showinfo("Output folder", "Choose a valid output folder first."); return
        os.startfile(p)

    def start_render(self):
        video, blender, outdir = self.video.get().strip(), self.blender.get().strip(), self.output.get().strip()
        if not video or not os.path.isfile(video):
            messagebox.showerror("Missing video", "Please choose a valid source video."); return
        if not blender or not os.path.isfile(blender):
            messagebox.showerror("Blender not configured", "Browse to blender.exe, usually inside the Blender installation folder."); return
        if not outdir:
            messagebox.showerror("Missing output folder", "Please choose an output folder."); return
        os.makedirs(outdir, exist_ok=True)
        width, height = [int(x.strip()) for x in self.resolution.get().split("×")]
        quality = {"HIGH": "PERC_LOSSLESS", "MEDIUM": "MEDIUM", "LOW": "LOW"}[self.quality.get()]
        output_path = os.path.join(outdir, "blender_studio_export.mp4")
        script_path = os.path.join(outdir, "_blender_studio_render.py")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write(make_blender_script(video, output_path, self.title.get(), width, height, int(self.fps.get()), quality))
        self.render_btn.configure(state="disabled"); self.progress.start(12)
        self.status.set("Launching Blender in background…")
        threading.Thread(target=self.run_blender, args=(blender, script_path, output_path), daemon=True).start()

    def run_blender(self, blender, script_path, output_path):
        try:
            proc = subprocess.Popen([blender, "-b", "--python", script_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            tail = []
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    tail.append(line); tail = tail[-8:]
                    self.root.after(0, self.status.set, line[:180])
            code = proc.wait()
            if code == 0 and os.path.exists(output_path):
                msg = "Render complete: " + output_path
                self.root.after(0, self.status.set, msg)
                self.root.after(0, lambda: messagebox.showinfo("Render complete", msg))
            else:
                msg = "Blender exited with code " + str(code) + ". Last log lines: " + " | ".join(tail[-4:])
                self.root.after(0, self.status.set, msg)
                self.root.after(0, lambda: messagebox.showerror("Render failed", msg))
        except Exception as e:
            error = str(e)  # 'e' is unbound by the time the Tk callback runs.
            self.root.after(0, self.status.set, "Error: " + error)
            self.root.after(0, lambda: messagebox.showerror("Launch error", error))
        finally:
            self.root.after(0, self.progress.stop)
            self.root.after(0, lambda: self.render_btn.configure(state="normal"))

if __name__ == "__main__":
    root = tk.Tk()
    BlenderStudioApp(root)
    root.mainloop()
