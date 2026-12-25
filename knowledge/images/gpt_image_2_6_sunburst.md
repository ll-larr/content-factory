---
id: gpt_image_2_6_sunburst
display_name: GPT Image 2.6 Sunburst
type: image
family: gpt-image
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "1:2", "2:1", "1:3", "3:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "9:21", "21:9"]
cost_tier: high
providers:
  wavespeed:
    id: openai/gpt-image-2.6-sunburst/edit
    supports_refs: true
    max_refs: 16
    resolutions: [480p, 720p, 1080p, 1k, 2k, 4k]
    usd_per_image: 0.225
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 2k, 4k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      quality: {field: quality, default: max, values: [low, medium, high, xhigh, max]}
      rates:
        1k: {low: 0.027, medium: 0.045, high: 0.054, xhigh: 0.099, max: 0.225}
        2k: {low: 0.054, medium: 0.09, high: 0.108, xhigh: 0.189, max: 0.423}
        4k: {low: 0.09, medium: 0.162, high: 0.189, xhigh: 0.342, max: 0.765}
      text: {id: openai/gpt-image-2.6-sunburst/text-to-image}
      refs: {refs_field: images, usd_per_ref: 0.0135}
---

# GPT Image 2.6 Sunburst

Детализированные кадры со сложной композицией или точечными правками. По умолчанию используется качество `max`, указанное в подборке.
