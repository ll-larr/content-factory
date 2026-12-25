---
id: muse_image_2
display_name: Muse Image 2
type: image
family: muse
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16", "21:9", "9:21", "4:1", "1:4"]
cost_tier: low
providers:
  wavespeed:
    id: meta/muse-image-2/edit
    supports_refs: true
    max_refs: 10
    resolutions: [480p, 720p, 1080p, 1k, 2k]
    usd_per_image: 0.01
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 2k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      fixed: {output_format: png}
      rates: {1k: 0.01, 2k: 0.01}
      text: {id: meta/muse-image-2/text-to-image}
      refs: {refs_field: images}
---

# Muse Image 2

Доступные кадры раскадровки, бэкграунды и быстрые варианты предметных композиций. В редакторе можно обращаться к изображениям как `@Image1`, `@Image2` по порядку.
