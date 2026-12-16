# Model sources and licenses

Plan2Photo (Calhoun & Co Contractor Ops rendering) is sold commercially. Every image model used must allow commercial use of the OUTPUTS and of a HOSTED PAID SERVICE that runs it. This file is the record; add a row before any new model goes live.

## In use

1. Qwen-Image-Edit-2511 (Alibaba Qwen team)
   - Used for: Photo mode (virtual staging, room remodel, house exterior update, edit by typing)
   - Source / weights: https://huggingface.co/Qwen/Qwen-Image-Edit-2511
   - License: Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0) - commercial use of outputs and of a hosted service allowed
   - Runs on: RunPod Model API public endpoint "qwen-image-edit-2511" (https://docs.runpod.io/public-endpoints/models/qwen-image-edit-2511) on the existing Calhoun & Co RunPod account; no new service signed up
   - Price (Dec 2026): $0.02 per image; RunPod returns the exact cost with each job and the app stores it per picture

2. Blender / Cycles 3D render engine (arch-render-plugin) - not an AI model; see that repo's THIRD_PARTY_LICENSES.md for its assets.

## Considered, not used

- FLUX.1-dev and FLUX.1 Kontext [dev] (Black Forest Labs) - https://huggingface.co/black-forest-labs/FLUX.1-Kontext-dev - FLUX.1 [dev] Non-Commercial License. NOT allowed for Plan2Photo.
- FLUX.1 Kontext [pro]/[max] (BFL API) - commercial, but a new paid API; not signed up (Mark's rule).
- Stable Diffusion XL + ControlNet depth/canny inpainting - https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0 - CreativeML Open RAIL++-M (commercial use allowed, with use restrictions). Fallback plan if the Qwen endpoint goes away; would need our own RunPod worker image. Check each ControlNet checkpoint's own license before using it.

## Test photos

CC0 / public-domain only (Openverse license filter cc0,pdm); sources listed in docs/PHOTO_MODE_SAMPLES.md.
