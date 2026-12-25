---
id: happywan
display_name: HappyWan
type: video
family: wan
status: catalog
supports_start_end_frame: true
native_audio: true
max_clip_seconds: 45
allowed_durations: [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45]
aspect_ratios: ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]
cost_tier: medium
providers:
  wavespeed:
    id: alibaba/happywan/image-to-video
    supports_start_end: true
    max_clip_seconds: 45
    resolutions: [480p, 720p, 1080p]
    usd_per_sec: 0.095
    contract:
      default_resolution: 720p
      native_resolutions: [480p, 720p, 1080p]
      require_start: false
      end_field: last_image
      fixed: {generate_audio: false}
      rates: {480p: 0.0475, 720p: 0.095, 1080p: 0.19}
---

# HappyWan

Универсальная анимация с широким диапазоном длительностей. API принимает первый, последний или оба кадра. Для отрезка с двумя кадрами используется один запрос.
