---
id: vidu_q4
display_name: Vidu Q4
type: video
family: vidu
status: catalog
supports_refs: true
supports_start_end_frame: true
native_audio: true
max_clip_seconds: 16
allowed_durations: [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
aspect_ratios: ["16:9", "9:16", "1:1", "3:4", "4:3"]
cost_tier: medium
providers:
  wavespeed:
    id: vidu/q4/image-to-video
    supports_start_end: true
    supports_refs: true
    max_refs: 14
    max_clip_seconds: 16
    resolutions: [540p, 720p, 1080p, 2k, 4k]
    usd_per_sec: 0.08
    contract:
      default_resolution: 720p
      native_resolutions: [540p, 720p, 1080p, 2k, 4k]
      send_aspect: false
      fixed: {generate_audio: false}
      rates: {540p: 0.045, 720p: 0.08, 1080p: 0.08, 2k: 0.16, 4k: 0.32}
      end:
        id: vidu/q4/start-end-to-video
        end_field: last_image
        send_aspect: true
        native_resolutions: [720p, 1080p, 2k, 4k]
        allowed_durations: [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
      refs:
        id: vidu/q4/reference-to-video
        refs_field: images
        opening_ref: "@1"
        send_aspect: true
---

# Vidu Q4

Анимация рисунков, стилизованных сцен и персонажей. Стык по двум кадрам доступен в отдельном режиме длительностью от 4 до 15 секунд, начиная с 720p.
