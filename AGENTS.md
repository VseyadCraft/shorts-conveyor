# Shorts Conveyor (`~/shorts-conveyor`)

Локальный конвейер генерации вертикальных видео (`1080x1920 @ 30fps`, H.264 `h264_videotoolbox`) на Apple Silicon.

## Ключевые файлы
- `conveyor.py` — основной движок: озвучка `edge-tts` (WordBoundary), поиск HD-сцен в Bing с дедупликацией, Ken Burns (`LANCZOS` + кроссфейды `0.35s`), кешированные кинетические субтитры (`y=720`), верхний баннер RosPlat в Safe Zone (`y=248..446`), мастеринг звука (`amix normalize=0` + `alimiter`).
- `stories/*.json` — спецификации серий и историй.
- `assets/` — аудио-хуки, оверлеи, `rosplat_banner.png` и маска Safe Zone.
- `output/` — отрендеренные `.mp4` и `meta.json` (в `.gitignore`).

## Запуск и проверка
- Базовый рендер (использовать venv из `youtube-uploader`):
  `/usr/bin/caffeinate -i -m -s /Users/tim/youtube-uploader/venv/bin/python3 conveyor.py stories/<story>.json`
- Полезные флаги: `--banner-mode rosplat|stitch`, `--banner assets/rosplat_banner.png`, `--channel biribro|none`, `--debug-safe-zone`.
- Для длительных батч-рендеров всегда оборачивать команду в `/usr/bin/caffeinate -i -m -s`.

## Git и гигиена диска
- Запрещено коммитить `output/`, `/tmp/conveyor_cache/`, `*.mp4`, `*.mov`, `*.wav`, `*.mp3`, `*.ogv`, `*.m4a`, `*.bak`, `.env`, `__pycache__/`.
- После крупных рендеров проверять и сообщать размер артефактов (`du -sh output/`).
