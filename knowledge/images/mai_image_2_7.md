---
id: mai_image_2_7
display_name: MAI-Image 2.7
type: image
family: mai-image
status: catalog
supports_refs: true
aspect_ratios: ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "9:21", "4:1", "1:4"]
cost_tier: medium
providers:
  wavespeed:
    id: microsoft/mai-image-2.7/edit
    supports_refs: true
    max_refs: 5
    resolutions: [480p, 720p, 1080p, 1k, 2k]
    usd_per_image: 0.07
    contract:
      default_resolution: 1k
      native_resolutions: [1k, 2k]
      resolution_aliases: {480p: 1k, 720p: 1k, 1080p: 2k}
      max_prompt_length: 20000
      text:
        id: microsoft/mai-image-2.7/text-to-image
        rates: {1k: 0.07, 2k: 0.14}
      refs:
        refs_field: images
        send_aspect: false
        resolution_field: null
        rates: {1k: 0.035, 2k: 0.035}
        usd_per_ref: 0.0082
---

# MAI-Image 2.7

Редактирование предметов, материалов, цветов и надписей по одному или нескольким входным изображениям. В режиме редактирования модель сама выбирает размер и формат результата по входным изображениям. При генерации по тексту формат и разрешение задаются явно.
