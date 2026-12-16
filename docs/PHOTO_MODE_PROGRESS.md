# Photo mode - progress (v8.31.0, Dec 15-16, 2026)

## Done
- Photo mode in the Rendering tab: a "3D render | Photo mode" switch. Upload or take a photo, pick a mode (stage / remodel / exterior) and a room, type instructions, list things that must stay, pick colors, and use the optional "Virtually staged" label.
- Model: Qwen-Image-Edit-2511 (Apache-2.0), run through the RunPod Model API on the existing account at $0.02/image. See docs/MODEL_SOURCES.md.
- Drafts are 1280 px on the long side in the photo's own shape (16:9 comes out at exactly 1280x720). Full resolution is 1536 px, the endpoint's maximum.
- Edit by typing: each change makes a new draft from the finished picture. Users can also save to Job Photos, download, and remove.
- An automatic structure check compares brightness in the top half of before and after. Below 0.55, it retries with a new seed, up to 3 tries, and keeps the best.
- Isolation: a tester sees only their own photo edits, and company logins never see a tester's. /v1/photo-mode is on the tester allow-list and counts toward the tester cap (kind "photo").
- RUNPOD_API_KEY is set on contractor-ops-app (Railway, from the same account).
- Tests are in tests/test_phase41_photo_mode.py.

## Left / known issues
- Full test suite: not re-run end to end after the final rebase onto v8.30.0, because the runs timed out on the box. These pass: photo mode, v830 tester, v8292 job box, v828, chat, job photos.
- tests/test_render_edit.py::test_snapshot_is_fresh_against_the_plugin already fails on upstream main (the render manifest snapshot is behind the plugin). This change didn't cause it.
- Quality: staging can zoom out or cover fixtures unless the room type and fixtures are named. The structure check catches most of these cases.
- Quality: landscaping looks a bit artificial (round boxwoods, heavy mulch).
- Full resolution regenerates the picture, so small details can differ from the draft.
- Possible next step: have Grok vision list the fixed elements in the photo automatically, so the "must stay" field fills itself.

## Round 2 (Dec 15, 2026, evening)
Done: Grok reads the photo to pre-fill "must stay", room type and the window/door list (/v1/photo-mode/analyze; the page calls it when a photo is picked). Staging prompts have hints per room type and "don't cover or remove" the must-stay items. The openings check (Grok reads the result) flags windows/doors that vanished, changed kind or appeared, and triggers a retry. The exterior color check (cluster distance plus color presence) retries with a stronger paint prompt. Mark's landscaping rules are added when landscaping is mentioned. Full resolution is now a Real-ESRGAN x4v3 (BSD-3) upscale of the approved draft, up to 2048 px, $0.
Left: the Grok reader and openings check could not be tested live from the box (no XAI key there); test them on the deployed app. Landscaping still tends to round shrubs. The greige colonial paint stays subtle.

## Round 3 (Dec 16, 2026, night) - v8.35.0
Done: the window/door check now asks Grok to compare the photo and the result directly (missing / changed / added). The round-2 box matching, which missed real changes, is kept only as a fallback. Landscaping: when landscaping is asked for, Grok outlines the planting beds, a second Qwen pass redraws only the landscaping (Gulf Coast mix: muhly grass, palmetto, loropetalum, native grasses, dark bark), and only the bed areas are put back into the approved draft (+$0.02). Near-neutral siding colors (greige, light gray, off-white): the siding is measured in Lab against the picked swatch on a siding mask (Grok siding polygons refined by color); if it is off by more than 6, the mask is moved onto the swatch. The edit JSON now shows landscape_pass and neutral_paint.
Left: live end-to-end check of v8.35.0 on the deployed app; some round shrubs can remain where the bed mask misses them; the direct openings comparison can report a false "missing" door (red colonial left-side opening).
