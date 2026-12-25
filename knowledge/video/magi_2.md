---
id: magi_2
display_name: MAGI-2
type: video
family: magi
status: catalog
supports_start_end_frame: true
native_audio: true
max_clip_seconds: 30
allowed_durations: [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30]
aspect_ratios: ["16:9", "9:16", "1:1", "4:3", "3:4"]
cost_tier: medium
providers:
  wavespeed:
    id: sand-ai/magi-2/image-to-video
    supports_start_end: true
    max_clip_seconds: 30
    resolutions: [1080p]
    usd_per_sec: 0.08
    contract:
      default_resolution: 1080p
      native_resolutions: [1080p]
      resolution_field: null
      max_prompt_length: 15000
      end_field: last_image
      fixed: {generate_audio: false}
      rates: {1080p: 0.08}
---

# MAGI-2

Кинематографичные планы и движения камеры в 1080p. Можно зафиксировать последний кадр для монтажного перехода.
