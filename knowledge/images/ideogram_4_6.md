---
id: ideogram_4_6
display_name: Ideogram 4.6
type: image
family: ideogram
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "4:3", "3:4", "3:2", "2:3", "16:9", "9:16"]
cost_tier: high
providers:
  wavespeed:
    id: ideogram-ai/ideogram-v4.6/edit
    supports_refs: true
    max_refs: 5
    resolutions: [480p, 720p, 1080p, 1k, 2k, 4k]
    usd_per_image: 0.1
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 2k, 4k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      max_prompt_length: 10000
      quality: {field: quality, default: high, values: [very_low, low, medium, high]}
      text:
        id: ideogram-ai/ideogram-v4.6
        rates:
          1k: {very_low: 0.008, low: 0.03, medium: 0.06, high: 0.1}
          2k: {very_low: 0.008, low: 0.03, medium: 0.06, high: 0.1}
          4k: {low: 0.06, medium: 0.12, high: 0.2}
      refs:
        primary_ref_field: image
        refs_field: reference_images
        rates:
          1k: {very_low: 0.008, low: 0.03, medium: 0.06, high: 0.22}
          2k: {very_low: 0.008, low: 0.03, medium: 0.06, high: 0.22}
          4k: {low: 0.06, medium: 0.2, high: 0.6}
---

# Ideogram 4.6

Титры в кадре, вывески и крупный читаемый текст. При редактировании первый референс служит основой, остальные задают детали. Качество `very_low` доступно до 2K.
