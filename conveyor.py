#!/usr/bin/env python3
"""
Shorts Conveyor Engine (shorts-conveyor)
High-retention batch video generation pipeline for viral YouTube Shorts / Reels / TikTok.
Supports standalone and multi-part cliffhanger series with TikTok/Reels Safe Zone RosPlat banner.
"""

import argparse
import asyncio
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
TEMP_CACHE = "/tmp/conveyor_cache"

FFMPEG = "/opt/homebrew/bin/ffmpeg" if os.path.exists("/opt/homebrew/bin/ffmpeg") else (shutil.which("ffmpeg") or "ffmpeg")
FFPROBE = "/opt/homebrew/bin/ffprobe" if os.path.exists("/opt/homebrew/bin/ffprobe") else (shutil.which("ffprobe") or "ffprobe")

SAFE_W = 972
SAFE_BANNER_Y = 248
SUBTITLE_Y_CENTER = 720
CROSSFADE_SEC = 0.35

UPLOADER_DIR = os.path.expanduser(os.environ.get("YOUTUBE_UPLOADER_DIR") or "~/youtube-uploader")
CHANNEL_QUEUES = {
    "biribro": os.path.join(UPLOADER_DIR, "channels", "biribro", "pending"),
    "ai_series": os.path.join(UPLOADER_DIR, "channels", "ai_series", "pending"),
    "blwsmex": os.path.join(UPLOADER_DIR, "pending"),
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


def auto_trim_banner(banner_path, save_path, target_w=SAFE_W):
    """Trim transparent margins around banner PNG and return path plus Safe Zone target size."""
    im = Image.open(banner_path).convert("RGBA")
    alpha = im.getchannel("A")
    bbox = alpha.point(lambda p: 255 if p >= 8 else 0).getbbox()
    if bbox:
        pad = 2
        im = im.crop((
            max(0, bbox[0] - pad),
            max(0, bbox[1] - pad),
            min(im.width, bbox[2] + pad),
            min(im.height, bbox[3] + pad),
        ))
    im.save(save_path, "PNG")
    bw, bh = im.size
    nw = int(target_w)
    nh = max(2, int(round(bh * nw / bw)))
    return save_path, nw, nh


def create_fallback_scene(save_path, seed_idx=0):
    """Generate a dark atmospheric procedural gradient frame when offline."""
    w, h = 1080, 1920
    img = Image.new("RGB", (w, h), (10, 14, 24))
    draw = ImageDraw.Draw(img)
    base_colors = [
        ((10, 16, 30), (28, 48, 86)),
        ((18, 12, 26), (62, 24, 42)),
        ((8, 22, 24), (20, 64, 62)),
    ]
    c_edge, c_glow = base_colors[seed_idx % len(base_colors)]
    for y in range(h):
        k = 1.0 - abs((y / h) - 0.5) * 2.0
        k = k * k
        r = int(c_edge[0] + (c_glow[0] - c_edge[0]) * k)
        g = int(c_edge[1] + (c_glow[1] - c_edge[1]) * k)
        b = int(c_edge[2] + (c_glow[2] - c_edge[2]) * k)
        draw.line([(0, y), (w, y)], fill=(r, g, b))
    img.save(save_path, quality=92)


def search_and_download_image(query, save_path, used_urls):
    """Search Bing for high-res thematic scenes, deduplicating URLs within a story."""
    import requests

    search_terms = [f"{query} cinematic 4k wallpaper", f"{query} 4k", query]
    candidates_low = []

    for term in search_terms:
        for attempt in range(2):
            try:
                url = f"https://www.bing.com/images/search?q={requests.utils.quote(term)}&form=HDRSC2&first=1"
                r = requests.get(url, headers=HEADERS, timeout=6)
                if r.status_code != 200:
                    continue
                murls = re.findall(r'&quot;murl&quot;:&quot;(http[^&]+)&quot;', r.text)
                for u in murls[:10]:
                    if u in used_urls:
                        continue
                    try:
                        r_img = requests.get(u, headers=HEADERS, timeout=6)
                        if r_img.status_code != 200:
                            continue
                        img = Image.open(io.BytesIO(r_img.content)).convert("RGB")
                        if img.width >= 900 and img.height >= 600:
                            img.save(save_path, quality=94)
                            used_urls.add(u)
                            print(f"[+] Downloaded HD scene for '{query}': {img.size}")
                            return True
                        if img.width >= 720 and img.height >= 480 and not candidates_low:
                            candidates_low.append((u, img))
                    except Exception:
                        continue
                break
            except Exception as e:
                if attempt == 1:
                    print(f"[-] Search error for '{term}': {e}")
                time.sleep(0.4)

    if candidates_low:
        u, img = candidates_low[0]
        img.save(save_path, quality=94)
        used_urls.add(u)
        print(f"[+] Downloaded fallback-res scene for '{query}': {img.size}")
        return True
    return False


def render_scene_frame(sc, prog, idx_dir=1):
    """Render one Ken Burns frame with cosine ease-in-out zoom and gentle horizontal pan."""
    ease = 0.5 - 0.5 * math.cos(math.pi * prog)
    if sc["idx"] % 2 == 0:
        zoom = 0.98 - 0.12 * ease
    else:
        zoom = 0.86 + 0.12 * ease

    cw = int(sc["max_w"] * zoom)
    ch = int(sc["max_h"] * zoom)
    avail_x = max(0, sc["iw"] - cw)
    avail_y = max(0, sc["ih"] - ch)

    pan_t = ease if (sc["idx"] % 2 == 0) else (1.0 - ease)
    pan_factor_x = 0.35 + 0.30 * (pan_t if idx_dir > 0 else 1.0 - pan_t)
    cx = int(avail_x * pan_factor_x)
    cy = int(avail_y * 0.5)

    return sc["img"].crop((cx, cy, cx + cw, cy + ch)).resize((1080, 1920), Image.Resampling.LANCZOS)


def cluster_subtitles(word_events):
    """Group word timestamps into punchy cards and bridge micro-gaps < 0.12s."""
    raw_cues = []
    current_cluster = []
    for w in word_events:
        clean_word = w["text"].upper()
        current_cluster.append(w)

        has_punct = any(clean_word.endswith(p) for p in [".", ",", "!", "?", "—", ":", "..."])
        words_length = sum(len(x["text"]) for x in current_cluster)

        if has_punct or len(current_cluster) >= 3 or words_length > 18:
            raw_cues.append([
                current_cluster[0]["start"],
                current_cluster[-1]["end"],
                " ".join(x["text"].upper().strip(".,!?:—") for x in current_cluster),
            ])
            current_cluster = []

    if current_cluster:
        raw_cues.append([
            current_cluster[0]["start"],
            current_cluster[-1]["end"],
            " ".join(x["text"].upper().strip(".,!?:—") for x in current_cluster),
        ])

    for i in range(len(raw_cues) - 1):
        gap = raw_cues[i + 1][0] - raw_cues[i][1]
        if 0 < gap < 0.12:
            raw_cues[i][1] = raw_cues[i + 1][0]

    return [(st, en, txt) for st, en, txt in raw_cues]


def build_part_badge_overlay(part_num, series_name, font_path, by0):
    """Pre-render static series/part badge onto a 1080x1920 RGBA layer."""
    layer = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    if not part_num:
        return layer
    draw = ImageDraw.Draw(layer)
    font_badge = ImageFont.truetype(font_path, 34)
    badge_txt = f"ЧАСТЬ {part_num}  |  {series_name.upper()}"
    b_box = font_badge.getbbox(badge_txt)
    text_w = b_box[2] - b_box[0]
    text_h = b_box[3] - b_box[1]

    bw = min(960, text_w + 76)
    bh = text_h + 26
    bx0 = 540 - bw // 2

    draw.rounded_rectangle(
        [bx0, by0, bx0 + bw, by0 + bh],
        radius=16,
        fill=(10, 12, 20, 222),
        outline=(255, 45, 45, 240),
        width=3,
    )
    dot_cx = bx0 + 26
    dot_cy = by0 + bh // 2
    r = 7
    draw.ellipse([dot_cx - r - 2, dot_cy - r - 2, dot_cx + r + 2, dot_cy + r + 2], fill=(255, 40, 40, 90))
    draw.ellipse([dot_cx - r, dot_cy - r, dot_cx + r, dot_cy + r], fill=(255, 45, 45, 255))
    draw.text((bx0 + 44, by0 + bh // 2), badge_txt, font=font_badge, fill=(255, 255, 255, 255), anchor="lm")
    return layer


def build_subtitle_card_image(phrase, font_path, shock_keywords, y_center=SUBTITLE_Y_CENTER):
    """Pre-render one kinetic subtitle card within horizontal Safe Zone bounds."""
    is_shock = any(k in phrase for k in shock_keywords)
    lines = textwrap.wrap(phrase, width=15)
    font_size = 62 if len(lines) > 1 else 68
    font_sub = ImageFont.truetype(font_path, font_size)

    # Shrink font if a single long word risks overflowing Safe Zone (max box inner width 860px)
    while font_size > 40:
        line_bboxes = [font_sub.getbbox(ln) for ln in lines]
        max_w = max((b[2] - b[0]) for b in line_bboxes) if line_bboxes else 0
        if max_w <= 860:
            break
        font_size -= 4
        font_sub = ImageFont.truetype(font_path, font_size)

    line_bboxes = [font_sub.getbbox(ln) for ln in lines]
    line_widths = [b[2] - b[0] for b in line_bboxes]
    line_heights = [b[3] - b[1] for b in line_bboxes]
    max_w = max(line_widths) if line_widths else 100
    line_spacing = 16
    total_h = sum(line_heights) + max(0, len(lines) - 1) * line_spacing

    pad_x = 40
    pad_y = 22
    x0 = max(60, 540 - max_w // 2 - pad_x)
    x1 = min(1020, 540 + max_w // 2 + pad_x)
    y0 = y_center - total_h // 2 - pad_y
    y1 = y_center + total_h // 2 + pad_y

    card = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)
    border_col = (255, 55, 0, 245) if is_shock else (255, 215, 0, 245)
    draw.rounded_rectangle([x0, y0, x1, y1], radius=24, fill=(10, 12, 20, 225), outline=border_col, width=5)

    curr_y = y_center - total_h // 2 + line_heights[0] // 2
    for i, line in enumerate(lines):
        txt_col = (255, 75, 20, 255) if is_shock else (255, 230, 20, 255)
        draw.text(
            (540, curr_y),
            line,
            font=font_sub,
            fill=txt_col,
            anchor="mm",
            stroke_width=5,
            stroke_fill=(0, 0, 0, 255),
        )
        if i + 1 < len(lines):
            curr_y += line_heights[i] + line_spacing

    return card


def apply_alpha_scale(rgba_img, opacity):
    """Return a copy of rgba_img with its alpha channel scaled by opacity (0.0..1.0)."""
    if opacity >= 0.999:
        return rgba_img
    out = rgba_img.copy()
    alpha = out.getchannel("A").point(lambda p: int(p * opacity))
    out.putalpha(alpha)
    return out


def wait_and_check_ffmpeg(proc, log_fh, log_path, step_label):
    """Close stdin, flush stderr log, wait for FFmpeg exit, and raise on failure."""
    proc.stdin.close()
    ret = proc.wait()
    log_fh.close()
    if ret != 0:
        tail = ""
        if os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                tail = "".join(f.readlines()[-15:])
        raise RuntimeError(f"FFmpeg failed in {step_label} (exit {ret}):\n{tail}")


class RenderPreflightError(ValueError):
    pass


def preflight_render(story, banner_mode, banner_path, channel, debug_safe_zone):
    active_banner_mode = banner_mode or story.get("banner_mode") or "rosplat"
    active_banner_path = banner_path or os.path.join(ASSETS_DIR, "rosplat_banner.png")
    required = [os.path.join(ASSETS_DIR, name) for name in (
        "signature_hook_mastered.wav", "horror_bg.mp3", "fire.ogv"
    )]
    if active_banner_mode == "rosplat":
        required.append(active_banner_path)
    elif active_banner_mode == "stitch":
        required.append(os.path.join(ASSETS_DIR, "stitch_banner.mp4"))
    elif active_banner_mode != "none":
        raise RenderPreflightError(f"Unknown banner mode: {active_banner_mode!r}")
    if debug_safe_zone:
        required.append(os.path.join(ASSETS_DIR, "safe_zones_mask.jpg"))

    problems = []
    for path in required:
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            problems.append(f"Missing or unreadable media asset: {path}")

    queue_dir = None
    if channel != "none":
        queue_dir = CHANNEL_QUEUES.get(channel)
        if not queue_dir or not os.path.isdir(queue_dir) or not os.access(queue_dir, os.W_OK | os.X_OK):
            problems.append(
                f"Upload queue unavailable for {channel}: {queue_dir or '(unknown channel)'}. "
                "Set up the uploader queue or pass --channel none to render locally."
            )

    if problems:
        raise RenderPreflightError("\n".join(problems))
    return active_banner_mode, active_banner_path, queue_dir


def generate_video(story, banner_mode=None, banner_path=None, channel="biribro", debug_safe_zone=False):
    """Render one vertical Short from a story dict with RosPlat Safe Zone banner placement."""
    story_id = story["id"]
    active_banner_mode, active_banner_path, queue_dir = preflight_render(
        story, banner_mode, banner_path, channel, debug_safe_zone
    )
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    print("\n=======================================================")
    print(f"🚀 CONVEYOR: [{story_id}] | banner_mode={active_banner_mode} | channel={channel}")
    print(f"Title: {story['title']}")
    print("=======================================================")

    story_tmp = os.path.join(TEMP_CACHE, story_id)
    os.makedirs(story_tmp, exist_ok=True)

    voice_path = os.path.join(story_tmp, "voice.mp3")
    bg_video_path = os.path.join(story_tmp, "bg.mp4")
    subs_mov = os.path.join(story_tmp, "subs.mov")
    mixed_audio = os.path.join(story_tmp, "master_audio.m4a")
    trimmed_banner_path = os.path.join(story_tmp, "banner_trimmed.png")
    bg_log_path = os.path.join(story_tmp, "ffmpeg_bg.log")
    subs_log_path = os.path.join(story_tmp, "ffmpeg_subs.log")

    try:
        # 1. VOICE SYNTHESIS VIA EDGE-TTS WITH WORD BOUNDARY
        print("🎙 Step 1: Synthesizing voiceover with WordBoundary timestamps...")
        import edge_tts
        word_events = []

        async def run_tts():
            comm = edge_tts.Communicate(story["script"], "ru-RU-DmitryNeural", rate="+5%", boundary="WordBoundary")
            with open(voice_path, "wb") as f_voice:
                async for chunk in comm.stream():
                    if chunk["type"] == "audio":
                        f_voice.write(chunk["data"])
                    elif chunk["type"] == "WordBoundary":
                        st = chunk["offset"] / 1e7
                        dur = chunk["duration"] / 1e7
                        txt = chunk["text"].strip()
                        if txt:
                            word_events.append({"text": txt, "start": st, "end": st + dur})

        asyncio.run(run_tts())

        res = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", voice_path],
            capture_output=True, text=True, check=True,
        )
        total_duration = float(res.stdout.strip())
        print(f"✓ Voiceover ready: {total_duration:.2f}s, {len(word_events)} words.")

        # 2. GROUP WORDS INTO KINETIC SUBTITLE CARDS
        print("📝 Step 2: Clustering words into kinetic subtitle badges...")
        sub_cues = cluster_subtitles(word_events)
        print(f"✓ Created {len(sub_cues)} subtitle cards.")

        # 3. DOWNLOAD / PREPARE SCENE IMAGES
        print("🖼 Step 3: Downloading & caching thematic scenes...")
        scene_paths = []
        used_urls = set()
        fallback_dir = os.path.join(ASSETS_DIR, "fallback")
        for idx, q in enumerate(story["scenes"]):
            img_p = os.path.join(story_tmp, f"scene_{idx}.jpg")
            if not os.path.exists(img_p):
                success = search_and_download_image(q, img_p, used_urls)
                if not success:
                    fb = os.path.join(fallback_dir, f"scene{(idx % 5) + 1}.jpg")
                    if os.path.exists(fb):
                        img_p = fb
                    else:
                        create_fallback_scene(img_p, seed_idx=idx)
            scene_paths.append(img_p)

        num_scenes = len(scene_paths)
        scene_duration = total_duration / max(1, num_scenes)
        print(f"✓ {num_scenes} scenes ready (~{scene_duration:.2f}s per scene).")

        # 4. RENDER DYNAMIC KEN BURNS BACKGROUND WITH CROSSFADES (1080x1920 @ 30fps)
        print("🎥 Step 4: Rendering Ken Burns background (LANCZOS + crossfade)...")
        fps = 30
        total_frames = int(math.ceil(total_duration * fps))
        aspect = 1080 / 1920

        loaded_scenes = []
        for idx, p in enumerate(scene_paths):
            img = Image.open(p).convert("RGB")
            iw, ih = img.size
            if iw / ih > aspect:
                max_h = ih
                max_w = int(ih * aspect)
            else:
                max_w = iw
                max_h = int(iw / aspect)
            loaded_scenes.append({
                "idx": idx,
                "start": idx * scene_duration,
                "end": (idx + 1) * scene_duration if idx + 1 < num_scenes else total_duration,
                "img": img,
                "iw": iw, "ih": ih,
                "max_w": max_w, "max_h": max_h,
            })

        cmd_bg = [
            FFMPEG, "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1080x1920", "-r", str(fps), "-i", "-",
            "-c:v", "h264_videotoolbox", "-b:v", "9000k", "-pix_fmt", "yuv420p", bg_video_path,
        ]
        bg_log_fh = open(bg_log_path, "w", encoding="utf-8")
        p_bg = subprocess.Popen(cmd_bg, stdin=subprocess.PIPE, stderr=bg_log_fh)

        fade_sec = min(CROSSFADE_SEC, scene_duration * 0.25) if num_scenes > 1 else 0.0
        for f_idx in range(total_frames):
            t = f_idx / fps
            sc_idx = min(num_scenes - 1, int(t / scene_duration))
            sc = loaded_scenes[sc_idx]
            sc_dur = max(0.1, sc["end"] - sc["start"])
            prog = min(1.0, max(0.0, (t - sc["start"]) / sc_dur))

            frame = render_scene_frame(sc, prog)

            if fade_sec > 0 and sc_idx + 1 < num_scenes:
                rem = sc["end"] - t
                if rem < fade_sec:
                    alpha = min(1.0, max(0.0, (fade_sec - rem) / fade_sec))
                    next_sc = loaded_scenes[sc_idx + 1]
                    next_frame = render_scene_frame(next_sc, 0.0)
                    frame = Image.blend(frame, next_frame, alpha)

            p_bg.stdin.write(frame.tobytes())

        wait_and_check_ffmpeg(p_bg, bg_log_fh, bg_log_path, "Ken Burns background")
        print("✓ Ken Burns background rendered!")

        # 5. PRE-RENDER CACHED SUBTITLES & SAFE-ZONE PART BADGE
        print("🎨 Step 5: Rendering cached kinetic subtitles & series badge overlay...")
        font_sub_path = "/System/Library/Fonts/Supplemental/Arial Black.ttf"
        shock_keywords = [w.upper() for w in story.get("shock_words", [])] + [
            "УЖАС", "ВЗРЫВ", "СМЕРТЬ", "ЖУТКО", "КРИКИ", "ВЫРВАЛОСЬ", "ЗАВАРИЛИ", "ШОК",
            "СМОТРИ", "ЧАСТЬ", "ТАЙНА", "ЧЕЛОВЕЧЕСТВА", "АД", "МОНСТР"
        ]

        badge_y0 = 438 if active_banner_mode == "rosplat" else 256
        badge_layer = build_part_badge_overlay(
            story.get("part"), story.get("series_name", "ТАЙНЫ"), font_sub_path, badge_y0
        )

        # Pre-render unique subtitle cards once
        unique_phrases = sorted({txt for _, _, txt in sub_cues})
        card_cache = {
            phrase: build_subtitle_card_image(phrase, font_sub_path, shock_keywords, SUBTITLE_Y_CENTER)
            for phrase in unique_phrases
        }
        cue_frames = [
            (int(round(st * fps)), int(round(en * fps)), txt)
            for st, en, txt in sub_cues
        ]

        cmd_subs = [
            FFMPEG, "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "1080x1920", "-r", str(fps), "-i", "-",
            "-c:v", "qtrle", subs_mov,
        ]
        subs_log_fh = open(subs_log_path, "w", encoding="utf-8")
        p_subs = subprocess.Popen(cmd_subs, stdin=subprocess.PIPE, stderr=subs_log_fh)

        base_bytes = badge_layer.tobytes()
        cue_idx = 0
        num_cues = len(cue_frames)
        for frame_idx in range(total_frames):
            while cue_idx < num_cues and frame_idx > cue_frames[cue_idx][1]:
                cue_idx += 1

            active = None
            if cue_idx < num_cues and cue_frames[cue_idx][0] <= frame_idx <= cue_frames[cue_idx][1]:
                active = cue_frames[cue_idx]

            if not active:
                p_subs.stdin.write(base_bytes)
            else:
                st_f, _, phrase = active
                age = frame_idx - st_f + 1
                card_img = card_cache[phrase]
                if age < 3:
                    card_img = apply_alpha_scale(card_img, age / 3.0)
                composed = badge_layer.copy()
                composed.alpha_composite(card_img)
                p_subs.stdin.write(composed.tobytes())

        wait_and_check_ffmpeg(p_subs, subs_log_fh, subs_log_path, "Subtitles overlay")
        print("✓ Overlays & subtitles rendered!")

        # 6. AUDIO MASTERING (NO normalize=0 GAIN DROP + ALIMITER; STITCH ONLY IF SELECTED)
        print("🔊 Step 6: Mastering audio layers...")
        hook_wav = os.path.join(ASSETS_DIR, "signature_hook_mastered.wav")
        bg_music = os.path.join(ASSETS_DIR, "horror_bg.mp3")
        stitch_vid = os.path.join(ASSETS_DIR, "stitch_banner.mp4")

        audio_inputs = [
            "-i", voice_path,
            "-i", hook_wav,
            "-stream_loop", "-1", "-ss", "12", "-i", bg_music,
        ]
        filter_parts = [
            "[0:a]volume=1.22,compand=attacks=0.02:decays=0.1:points=-80/-80|-20/-10|-8/-3|0/0[v]",
            "[1:a]volume=1.10[h]",
            f"[2:a]volume=0.16,afade=t=in:st=0:d=1.0,afade=t=out:st={max(0.0, total_duration - 1.2):.2f}:d=1.2[b]",
        ]

        if active_banner_mode == "stitch":
            audio_inputs += ["-i", stitch_vid]
            filter_parts.append("[3:a]adelay=5000|5000,volume=0.90[st]")
            filter_parts.append(
                "[v][h][b][st]amix=inputs=4:duration=first:dropout_transition=2:normalize=0,"
                "alimiter=limit=0.95:attack=5:release=50[out]"
            )
        else:
            filter_parts.append(
                "[v][h][b]amix=inputs=3:duration=first:dropout_transition=2:normalize=0,"
                "alimiter=limit=0.95:attack=5:release=50[out]"
            )

        cmd_audio = (
            [FFMPEG, "-y", "-loglevel", "error"]
            + audio_inputs
            + ["-filter_complex", ";".join(filter_parts), "-map", "[out]", "-t", f"{total_duration:.3f}",
               "-c:a", "aac", "-b:a", "192k", mixed_audio]
        )
        subprocess.run(cmd_audio, check=True)
        print("✓ Audio track mastered cleanly (normalize=0 + alimiter)!")

        # 7. FINAL MULTI-LAYER COMPOSITE
        print(f"⚡ Step 7: Final assembly (banner_mode={active_banner_mode}, VideoToolbox H.264)...")
        fire_vid = os.path.join(ASSETS_DIR, "fire.ogv")
        output_mp4 = os.path.join(OUTPUT_DIR, f"{story_id}.mp4")

        comp_inputs = [
            "-i", bg_video_path,
            "-ss", "1.8", "-i", fire_vid,
            "-i", subs_mov,
        ]
        next_idx = 3

        v_filters = [
            "[0:v]eq=contrast=1.12:saturation=1.22:brightness=-0.02[base]",
            "[1:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            "colorkey=0x000000:0.18:0.1,format=yuva420p[fire]",
            "[base][fire]overlay=enable='lte(t,0.5)':x=0:y=0[with_fire]",
        ]
        cur = "with_fire"

        if active_banner_mode == "rosplat" and os.path.exists(active_banner_path):
            trimmed_p, nw, nh = auto_trim_banner(active_banner_path, trimmed_banner_path, SAFE_W)
            ox = (1080 - nw) // 2
            comp_inputs += ["-i", trimmed_p]
            v_filters.append(f"[{next_idx}:v]scale={nw}:{nh},format=rgba[rosplat]")
            v_filters.append(f"[{cur}][rosplat]overlay={ox}:{SAFE_BANNER_Y}[with_banner]")
            cur = "with_banner"
            next_idx += 1
        elif active_banner_mode == "stitch" and os.path.exists(stitch_vid):
            comp_inputs += ["-itsoffset", "5", "-i", stitch_vid]
            v_filters.append(f"[{next_idx}:v]scale=660:-1,colorkey=0x00FF00:0.3:0.1,format=yuva420p[stitch]")
            v_filters.append(f"[{cur}][stitch]overlay=enable='between(t,5.0,11.04)':x=(W-w)/2:y=H-h-160[with_banner]")
            cur = "with_banner"
            next_idx += 1

        v_filters.append(f"[{cur}][2:v]overlay=0:0[with_subs]")
        cur = "with_subs"

        if debug_safe_zone:
            mask_path = os.path.join(ASSETS_DIR, "safe_zones_mask.jpg")
            if os.path.exists(mask_path):
                comp_inputs += ["-i", mask_path]
                v_filters.append(f"[{next_idx}:v]scale=1080:1920,format=rgba,colorchannelmixer=aa=0.45[szmask]")
                v_filters.append(f"[{cur}][szmask]overlay=0:0[with_mask]")
                cur = "with_mask"
                next_idx += 1

        v_filters.append(f"[{cur}]format=yuv420p[final_v]")
        audio_idx = next_idx
        comp_inputs += ["-i", mixed_audio]

        cmd_final = (
            [FFMPEG, "-y", "-loglevel", "error"]
            + comp_inputs
            + [
                "-t", f"{total_duration:.2f}",
                "-filter_complex", ";".join(v_filters),
                "-map", "[final_v]",
                "-map", f"{audio_idx}:a",
                "-c:v", "h264_videotoolbox",
                "-b:v", "8500k",
                "-pix_fmt", "yuv420p",
                "-c:a", "copy",
                "-movflags", "+faststart",
                output_mp4,
            ]
        )
        subprocess.run(cmd_final, check=True)

        # 8. METADATA JSON FOR YOUTUBE UPLOADER
        promo_prefix = ""
        if story.get("promo_line"):
            promo_prefix = f"{story['promo_line']}\n\n"
        elif active_banner_mode == "stitch":
            promo_prefix = "🎁 Промокод: SHORTS\n\n"

        description = (
            f"{promo_prefix}"
            f"{story['title']}\n\n"
            f"Смотри продолжение в профиле и подписывайся, чтобы не пропустить развязку!\n\n"
            f"#шортс #истории #факты #мистика #катастрофы #тайны #наука #шок #крипота #выживание"
        )

        meta = {
            "id": story_id,
            "title": story["title"],
            "series": story.get("series_name", ""),
            "part": story.get("part"),
            "banner_mode": active_banner_mode,
            "description": description,
            "tags": ["шортс", "истории", "факты", "мистика", "катастрофы", "тайны", "наука", "шок", "крипота", "выживание"],
            "duration": total_duration,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        meta_path = os.path.join(OUTPUT_DIR, f"{story_id}.json")
        with open(meta_path, "w", encoding="utf-8") as f_meta:
            json.dump(meta, f_meta, ensure_ascii=False, indent=2)

        if queue_dir is not None:
            dest_vid = os.path.join(queue_dir, f"{story_id}.mp4")
            dest_json = os.path.join(queue_dir, f"{story_id}.json")
            # Write metadata first so the uploader does not see a video with no sidecar.
            shutil.copy2(meta_path, dest_json)
            shutil.copy2(output_mp4, dest_vid)
            print(f"📦 Скопировано в очередь канала {channel}: {dest_vid}")

        print(f"\n🎉 DONE! Finished video rendered to: {output_mp4}")
        return output_mp4

    finally:
        # Auto-cleanup heavy intermediate files (~1 GB per render), keeping cached scene_*.jpg
        for tmp_f in [bg_video_path, subs_mov, mixed_audio, voice_path, trimmed_banner_path, bg_log_path, subs_log_path]:
            if os.path.exists(tmp_f):
                try:
                    os.remove(tmp_f)
                except OSError:
                    pass


def main():
    ap = argparse.ArgumentParser(description="Shorts Conveyor Engine — генерация вертикальных Shorts")
    ap.add_argument("story_file", help="Путь к JSON-сценарию")
    ap.add_argument("--banner-mode", choices=["rosplat", "stitch", "none"], default=None,
                    help="Баннер: rosplat (по умолчанию), stitch или none")
    ap.add_argument("--banner", default=os.path.join(ASSETS_DIR, "rosplat_banner.png"),
                    help="Путь к PNG-баннеру для режима rosplat")
    ap.add_argument("--channel", choices=["biribro", "ai_series", "blwsmex", "none"], default="biribro",
                    help="В чью очередь YouTube копировать результат (по умолчанию: biribro)")
    ap.add_argument("--debug-safe-zone", action="store_true",
                    help="Наложить маску Safe Zones поверх кадра для визуальной проверки")
    ap.add_argument("--check-only", action="store_true",
                    help="Check required media files and queue without rendering or uploading")
    args = ap.parse_args()

    with open(args.story_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    stories = data if isinstance(data, list) else [data]
    options = dict(banner_mode=args.banner_mode, banner_path=args.banner,
                   channel=args.channel, debug_safe_zone=args.debug_safe_zone)
    try:
        # Validate all stories before the first render starts.
        for item in stories:
            preflight_render(item, **options)
        if args.check_only:
            print("Preflight passed: required media and selected queue are available.")
            return 0
        for item in stories:
            generate_video(item, **options)
    except (RenderPreflightError, OSError) as exc:
        print(f"Conveyor stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
