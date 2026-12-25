---
id: seedance_2_6
display_name: Seedance 2.6
type: video
family: seedance
status: catalog
supports_refs: true
supports_start_end_frame: true
native_audio: true
max_clip_seconds: 30
allowed_durations: [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30]
aspect_ratios: ["16:9", "9:16", "4:3", "3:4", "1:1", "21:9"]
cost_tier: high
providers:
  wavespeed:
    id: bytedance/seedance-2.6/image-to-video
    supports_start_end: true
    supports_refs: true
    max_refs: 29
    max_clip_seconds: 30
    resolutions: [720p, 1080p, 4k]
    usd_per_sec: 0.342
    contract:
      default_resolution: 720p
      native_resolutions: [720p, 1080p, 4k]
      send_aspect: false
      end_field: last_image
      fixed: {generate_audio: false}
      rates: {720p: 0.342, 1080p: 0.855, 4k: 1.368}
      refs:
        id: bytedance/seedance-2.6/reference-to-video
        refs_field: reference_images
        opening_ref: "@Image 1"
        send_aspect: true
---

# Seedance 2.6

Кинематографичные сцены со сложным движением камеры и персонажей. В режиме с референсами первый элемент массива — стартовый кадр, остальные поддерживают внешность персонажей, оформление и композицию.
