---
id: kling_4_5_preview
display_name: Kling 4.5 Preview
type: video
family: kling
status: catalog
supports_start_end_frame: true
native_audio: true
max_clip_seconds: 45
allowed_durations: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45]
aspect_ratios: ["16:9", "9:16", "1:1"]
cost_tier: high
providers:
  wavespeed:
    id: kwaivgi/kling-v4.5-preview/image-to-video
    supports_start_end: true
    max_clip_seconds: 45
    resolutions: [480p, 1080p]
    usd_per_sec: 0.2337
    contract:
      default_resolution: 1080p
      native_resolutions: [480p, 1080p]
      send_aspect: false
      end_field: last_image
      rates: {480p: 0.0627, 1080p: 0.2337}
---

# Kling 4.5 Preview

Длинные планы с управляемым движением и опциональным завершающим кадром. Формат берётся из первого кадра. Доступны 480p и 1080p.
