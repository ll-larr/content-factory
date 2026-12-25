---
id: minimax_hailuo
display_name: MiniMax H3
type: video
family: hailuo
status: catalog
supports_start_end_frame: true
native_audio: true
max_clip_seconds: 15
allowed_durations: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
aspect_ratios: ["16:9", "9:16", "1:1"]
cost_tier: low
max_duration_sec: 15
providers:
  wavespeed:
    id: wavespeed-ai/minimax-h3/image-to-video
    supports_start_end: true
    max_clip_seconds: 15
    resolutions: [480p, 540p, 720p, 768p, 1080p]
    usd_per_sec: 0.04
    contract:
      default_resolution: 768p
      native_resolutions: [480p, 540p, 768p, 1080p]
      resolution_aliases: {720p: 768p}
      send_aspect: false
      end_field: last_image
      rates: {480p: 0.02, 540p: 0.03, 768p: 0.04, 1080p: 0.08}
---

# MiniMax H3

Экономичная анимация по первому кадру с возможностью задать завершающий. Поддерживаются целые длительности от 3 до 15 секунд. Формат следует за первым кадром.

Пресет проекта 720p использует нативный режим 768p за $0.04/с. Режим 1080p стоит $0.08/с.
