# 🎬 Shorts Conveyor Engine

> **High-retention batch video generation pipeline for viral vertical videos (YouTube Shorts, Reels, TikTok).**  
> 100% automated local rendering on **Apple Silicon (M-series)** using hardware-accelerated FFmpeg (`h264_videotoolbox`).

---

## 🚀 Key Highlights

* **TikTok / Reels / Shorts Safe-Zone RosPlat Banner (`rosplat` mode by default):** Automatically trims transparent margins on `assets/rosplat_banner.png` and places it cleanly in the Top Safe Zone (`x=54..1026`, `y=248..446`) for the entire video, above the fire intro flash.
* **Non-Overlapping UI Hierarchy:** Part badge (`y=466`) and cached kinetic subtitles (`y=720`, auto-shrunk if needed, micro-gaps `<0.12s` bridged, 3-frame fade-in) stay strictly inside the Safe Zone above the right-side UI button notch.
* **Cinematic Ken Burns + Crossfades:** Uses `LANCZOS` resampling, cosine ease-in-out zoom/pan, and smooth `0.35s` crossfades between downloaded HD scenes (URL-deduplicated per story, offline procedural gradient fallback).
* **Mastered Multi-Layer Audio:** Combines neural `edge-tts` voiceover, hook riser, looping ambient drone, and optional Stitch sound (`stitch` mode only) with `amix normalize=0` + `alimiter` so loudness never drops.
* **Hardware Accelerated Render:** Leverages Apple Silicon's Media Engine via `h264_videotoolbox`.
* **Zero Resource Leakage:** Intermediate streams and logs are cleaned up in a `finally` block while keeping cached scene images.

---

## 🛠 Architecture

```
                          ┌───────────────────────────┐
                          │   Story Spec (JSON)       │
                          └─────────────┬─────────────┘
                                        │
             ┌──────────────────────────┼──────────────────────────┐
             ▼                          ▼                          ▼
     [TTS Voiceover]             [Asset Pipeline]          [Kinetic Subtitles]
  edge-tts WordBoundary      Bing HD Scraper + Dedupe     Cached RGBA + Fade-in
             │                          │                          │
             ▼                          ▼                          ▼
   Master Audio Mix         Ken Burns (LANCZOS + Blend)    Safe-Zone Badges/Subs
(normalize=0 + alimiter)     (h264_videotoolbox 9Mbps)     (y=466 / y_center=720)
             │                          │                          │
             └──────────────────────────┼──────────────────────────┘
                                        │
                                        ▼
                         ┌─────────────────────────────┐
                         │   Final Composite & Render  │
                         │   + Top Safe Zone Banner    │
                         │   1080x1920 @ 30fps (H.264) │
                         └──────────────┬──────────────┘
                                        │
                                        ▼
                         ┌─────────────────────────────┐
                         │  output/<id>.mp4 + meta.json│
                         └─────────────────────────────┘
```

---

## 📦 Installation & Setup

### Prerequisites
* macOS with Apple Silicon (M1/M2/M3/M4) recommended.
* FFmpeg with `videotoolbox` support (`brew install ffmpeg`).

### Assets and offline preflight

The Git checkout does **not** contain the source audio/video. Restore these files from your own backup to `assets/` before rendering:

- Required in every mode: `signature_hook_mastered.wav`, `horror_bg.mp3`, `fire.ogv`.
- Default RosPlat mode: `rosplat_banner.png` (included), or a PNG selected with `--banner`.
- Stitch mode: `stitch_banner.mp4`.
- With `--debug-safe-zone`: `safe_zones_mask.jpg`.

Keep a separate private backup of the media. Do not commit files you do not have permission to publish. The uploader queue must already exist for a selected channel. It is under `~/youtube-uploader` by default; set `YOUTUBE_UPLOADER_DIR` to point to a different copy. Use `--channel none` for render-only mode.

### CLI usage

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt

# Check local files without TTS, downloads, rendering or queue writes
python3 conveyor.py stories/kola_borehole.json --check-only --channel none

# Default: render with RosPlat banner and copy into biribro queue
python3 conveyor.py stories/kola_borehole.json

# Render locally with the Stitch banner and do not enqueue
python3 conveyor.py stories/kola_borehole.json --banner-mode stitch --channel none
```

---

## 📁 Repository Structure

```
shorts-conveyor/
├── conveyor.py           # Core production engine
├── requirements.txt      # Python dependencies
├── assets/               # Audio hooks, fire overlays, RosPlat banner & safe zone mask
├── stories/              # JSON-based episode & series definitions
└── output/               # Rendered production videos & metadata
```

---

## 📜 License
MIT License. Created by [VseyadCraft](https://github.com/VseyadCraft).
