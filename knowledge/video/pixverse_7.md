---
id: pixverse_7
display_name: PixVerse V7
type: video
family: pixverse
status: catalog
supports_start_end_frame: false
native_audio: true
max_clip_seconds: 60
allowed_durations: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60]
aspect_ratios: ["16:9", "9:16", "1:1"]
cost_tier: medium
providers:
  wavespeed:
    id: pixverse/pixverse-v7/image-to-video
    supports_start_end: false
    max_clip_seconds: 60
    resolutions: [480p, 720p, 1080p, 2k]
    usd_per_sec: 0.08
    contract:
      default_resolution: 720p
      native_resolutions: [480p, 720p, 1080p, 2k]
      send_aspect: false
      max_prompt_length: 20000
      fixed: {generate_audio: false}
      rates: {480p: 0.04, 720p: 0.08, 1080p: 0.16, 2k: 0.3}
---

# PixVerse V7

Длинная анимация из одного кадра. В промпте можно указать последовательность действий с привязкой ко времени. Формат видео следует за изображением.
