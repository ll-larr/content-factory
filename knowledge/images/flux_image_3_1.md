---
id: flux_image_3_1
display_name: FLUX 3.1 Image
type: image
family: flux
status: catalog
supports_refs: true
aspect_ratios: ["21:9", "2:1", "16:9", "3:2", "7:5", "4:3", "5:4", "1:1", "4:5", "3:4", "5:7", "2:3", "9:16", "1:2"]
cost_tier: medium
providers:
  wavespeed:
    id: black-forest-labs/flux-3.1-image/edit
    supports_refs: true
    max_refs: 10
    resolutions: [480p, 720p, 1080p, 1k, 2k, 4k]
    usd_per_image: 0.03
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 2k, 4k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      quality: {field: mode, default: quality, values: [quality, fast]}
      fixed: {output_format: png}
      rates:
        1k: {quality: 0.03, fast: 0.015}
        2k: {quality: 0.06, fast: 0.04}
        4k: {quality: 0.28, fast: 0.11}
      text: {id: black-forest-labs/flux-3.1-image/text-to-image}
      refs: {refs_field: images}
---

# FLUX 3.1 Image

Композиция и типографика для графики и продуктовых кадров. Режим `fast` доступен для быстрых черновиков.
