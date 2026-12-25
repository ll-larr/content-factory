---
id: gpt_image_2_5_sunburst
display_name: GPT Image 2.5 Sunburst
type: image
family: gpt-image
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "1:2", "2:1", "1:3", "3:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "9:21", "21:9"]
cost_tier: high
providers:
  wavespeed:
    id: openai/gpt-image-2.5-sunburst/edit
    supports_refs: true
    max_refs: 16
    resolutions: [480p, 720p, 1080p, 1k, 2k, 4k]
    usd_per_image: 0.36
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 2k, 4k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      quality: {field: quality, default: max, values: [low, medium, high, xhigh, max]}
      rates:
        1k: {low: 0.01, medium: 0.024, high: 0.09, xhigh: 0.16, max: 0.36}
        2k: {low: 0.02, medium: 0.04, high: 0.15, xhigh: 0.27, max: 0.6}
        4k: {low: 0.03, medium: 0.07, high: 0.27, xhigh: 0.48, max: 1.0}
      text: {id: openai/gpt-image-2.5-sunburst/text-to-image}
      refs: {refs_field: images, usd_per_ref: 0.015}
---

# GPT Image 2.5 Sunburst

Кадры с мелкими деталями и контролируемыми изменениями по референсам. По умолчанию используется качество `max`, указанное в подборке.
