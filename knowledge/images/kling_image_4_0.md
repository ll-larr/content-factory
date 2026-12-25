---
id: kling_image_4_0
display_name: Kling Image 4.0
type: image
family: kling
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "3:2", "2:3", "3:4", "4:3", "9:16", "16:9", "21:9"]
cost_tier: medium
providers:
  wavespeed:
    id: kwaivgi/kling-image-v4.0/edit
    supports_refs: true
    max_refs: 10
    resolutions: [480p, 720p, 1080p, 2k, 4k, 8k]
    usd_per_image: 0.063
    contract:
      default_resolution: 2k
      native_resolutions: [2k, 4k, 8k]
      resolution_aliases: {480p: 2k, 720p: 2k, 1080p: 2k}
      rates: {2k: 0.063, 4k: 0.094, 8k: 0.157}
      text: {id: kwaivgi/kling-image-v4.0/text-to-image}
      refs: {refs_field: images, usd_per_ref: 0.003}
---

# Kling Image 4.0

Фотореалистичные кадры, лица и товары по одному или нескольким референсам. Минимальное выходное разрешение 2K.
