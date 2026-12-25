---
id: gemini_omni_1_2_flash
display_name: Gemini Omni 1.2 Flash
type: video
family: gemini
status: catalog
supports_start_end_frame: true
native_audio: true
max_clip_seconds: 15
allowed_durations: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
aspect_ratios: ["16:9", "9:16"]
cost_tier: low
providers:
  wavespeed:
    id: google/gemini-omni-1.2-flash/image-to-video
    supports_start_end: true
    max_clip_seconds: 15
    resolutions: [360p, 720p, 1080p, 4k]
    usd_per_sec: 0.07
    contract:
      default_resolution: 720p
      native_resolutions: [360p, 720p, 1080p, 4k]
      default_duration: 8
      end_field: last_image
      rates: {360p: 0.023, 720p: 0.07, 1080p: 0.105, 4k: 0.21}
---

# Gemini Omni 1.2 Flash

Короткие демонстрации предметов и последовательностей действий. Поддерживает начальный и завершающий кадры в горизонтальном и вертикальном форматах.
