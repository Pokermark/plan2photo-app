# Rendering edits in plain words (v8.29.1)

## Changing a draft rendering in plain words [tab:rendering]
Screen: Rendering. Under a finished draft, type in "Changes to make" (or ask Ask AI) in English or Spanish, then tap
Preview changes. Several changes in one note are fine: "move the umbrella onto the deck, turn the chairs to the pool, remove
the string lights". The card lists every change in plain words plus Mark's standing render rules. Tap Confirm to make a NEW
draft revision (1280x720); Cancel changes nothing. Quick preview picture makes a fast low-quality 640x360 look first (about a
minute on the render service; not saved). Every step is in Assistant activity (ai_action_log): the preview, the Confirm or
Cancel, and the new draft. A marked-up photo can still be attached; that path reads the photo with Grok.

## Going back to an earlier draft (undo) [tab:rendering]
Every revision is a new draft; the one it came from stays in the Gallery. Tap an older draft in the Gallery, then
"Go back to this draft" and Confirm: it becomes the current draft again (a new draft row with the same picture and scene).
Nothing is deleted and nothing re-renders. Ask AI can do the same ("go back to draft 12").

## What can be changed in a draft
Everything the render service offers, read from the service at run time (GET /v1/edit/manifest on arch-render-plugin
v0.15.0+; a bundled snapshot is used only when the service can't be reached):
- Objects in a staged scene (Asset stage scenes and the Gulf pool / lagoon / strip mall / tenant interior layouts): move
  (onto the deck, next to the pool or another object, N ft left / right / back / forward), turn (to face the pool, around,
  N degrees), remove, add from the catalog (457 parametric generators and 194 curated models: chaises, umbrellas, palms,
  muhly, banana, waterfalls, grottos, fire pits, tables...), resize, swap one object for another.
- Plants: plant deeper ("bury the muhly two thirds", "8 inches"), bigger / smaller, add or remove.
- Materials and finishes: any generator color or material (pool deck travertine / flagstone / pavers, umbrella navy,
  cushion color, pool water finish), matte or glossy (roughness / reflection), colors as words or #RRGGBB.
- Lighting: time of day (morning, midday, late afternoon, golden hour, dusk, night), sky (clear, partly cloudy, overcast,
  misty), soft or dramatic light, brighter / darker exposure.
- Camera / view: from above, front, three-quarter; closer / wider lens; eye level / higher.
- Scene options for every scene type: roof style (gable / hip, "dos aguas" / "cuatro aguas"), roof material and color,
  palettes ("use the rosemary sea glass palette"), layouts, pool shape / finish / tile / coping / deck, rock features,
  landscaping, lights, sizes with their field words ("pool length 40").
- Resolution: drafts are 1280x720; say "full resolution" for a 1920x1080 draft (or "4K").

## Mark's standing render rules
Applied to every revision unless the note says otherwise (the card lists the ones that changed something):
- Pink muhly grass is planted with about 2/3 of the stems buried.
- Umbrellas and furniture sit on the deck or patio, never on the lawn ("put the umbrella on the lawn" turns this off).
- Pool deck edges and coping are matte, with no reflection ("glossy coping" turns this off).
- No string lights ("add string lights" turns this off).
- Chaise lounges face the pool (turning them another way turns this off).
- Drafts render at 1280x720; full resolution only when asked.

## What a draft edit can't do (Chief of Staff)
Changes that need a new 3D model or a generator rebuild can't be made as a draft edit, for example "make the banana stalks
thinner", "the waterfall shape looks fake", "make the grotto more realistic", "the leaves look plastic". The card says so
plainly: Chief of Staff handles those. The rest of the note is still applied.

## Finals stay with a person
The assistant only makes drafts. A person looks at a draft and taps Approve & make Final on the Rendering tab; the final uses
that draft's exact scene at 1920x1080. Finals are never edited.
