---
id: nano_banana_3
display_name: Nano Banana 3
type: image
family: nano-banana
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "3:2", "2:3", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9", "1:4", "4:1", "1:8", "8:1"]
cost_tier: medium
providers:
  wavespeed:
    id: google/nano-banana-3/edit
    supports_refs: true
    max_refs: 14
    resolutions: [480p, 720p, 1080p, 1k, 2k, 4k, 8k]
    usd_per_image: 0.036
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 2k, 4k, 8k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      rates: {1k: 0.036, 2k: 0.054, 4k: 0.108, 8k: 0.315}
      text: {id: google/nano-banana-3/text-to-image}
      refs: {refs_field: images, usd_per_ref: 0.0018}
---

# Nano Banana 3

Кадры с узнаваемыми персонажами, заданной композицией и деталями из нескольких изображений. Текстовые кадры и редактирование используют разные маршруты.
