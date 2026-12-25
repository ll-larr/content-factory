---
id: muse_video_2
display_name: Muse Video 2
type: video
family: muse
status: catalog
supports_refs: true
supports_start_end_frame: false
native_audio: true
max_clip_seconds: 30
allowed_durations: [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30]
aspect_ratios: ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]
cost_tier: medium
providers:
  wavespeed:
    id: meta/muse-video-2/image-to-video
    supports_start_end: false
    supports_refs: true
    max_refs: 19
    max_clip_seconds: 30
    resolutions: [720p]
    usd_per_sec: 0.08
    contract:
      default_resolution: 720p
      native_resolutions: [720p]
      resolution_field: null
      max_prompt_length: 9900
      rates: {720p: 0.08}
      refs:
        id: meta/muse-video-2/reference-to-video
        refs_field: reference_images
        opening_ref: "@Image1"
        max_prompt_length: null
---

# Muse Video 2

Анимация персонажей и предметов по стартовому кадру, с возможностью добавить визуальные референсы. Видео генерируется в 720p.
