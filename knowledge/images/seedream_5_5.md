---
id: seedream_5_5
display_name: Seedream 5.5
type: image
family: seedream
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "1:2", "2:1", "1:3", "3:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "9:21", "21:9"]
cost_tier: low
providers:
  wavespeed:
    id: bytedance/seedream-v5.5/edit
    supports_refs: true
    max_refs: 10
    resolutions: [480p, 720p, 1080p, 1k, 1.5k, 2k, 3k]
    usd_per_image: 0.019
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 1.5k, 2k, 3k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      rates: {1k: 0.019, 1.5k: 0.019, 2k: 0.03325, 3k: 0.07505}
      text: {id: bytedance/seedream-v5.5}
      refs: {refs_field: images, usd_per_ref: 0.0076}
---

# Seedream 5.5

Раскадровки с устойчивой стилизацией, мягким освещением и последовательными правками. По тексту используется путь без суффикса.
