---
id: krea_3
display_name: Krea V3
type: image
family: krea
status: catalog
supports_refs: true
aspect_ratios: ["16:9", "9:16", "1:1"]
cost_tier: medium
providers:
  wavespeed:
    id: krea/v3/edit
    supports_refs: true
    max_refs: 8
    resolutions: [480p, 720p, 1080p]
    usd_per_image: 0.026368
    contract:
      default_resolution: 720p
      native_resolutions: [480p, 720p, 1080p]
      resolution_field: size
      send_aspect: false
      sizes:
        480p: {"16:9": "854*480", "9:16": "480*854", "1:1": "1024*1024"}
        720p: {"16:9": "1280*720", "9:16": "720*1280", "1:1": "1024*1024"}
        1080p: {"16:9": "1920*1080", "9:16": "1080*1920", "1:1": "2048*2048"}
      quality: {field: model, default: berry, values: [berry, jam]}
      usd_per_mebipixel: 0.03
      text: {id: krea/v3/text-to-image}
      refs: {refs_field: images}
---

# Krea V3

Художественные вариации и экспериментальные композиции. `berry` ориентирован на детализацию, `jam` — на скорость. При редактировании референсы упоминаются как `<image-1>`, `<image-2>` по порядку.
