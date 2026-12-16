# Paint brand colors (v8.67.0)

backend/assets/paint_colors.json is a static copy of paint color lists used by the paint color search and by plain-language
render requests such as "SW 7029", "Sherwin-Williams Agreeable Gray", "BM HC-172" or "Behr N520-1". The app never calls a
paint company's website when searching or rendering.

Format: {"brands": {"<brand>": {"short": "SW", "colors": [[code, name, "#HEX"], ...]}}}

| Brand | Colors | Source | License |
|---|---|---|---|
| Sherwin-Williams | 1,526 | colornerd, json/sherwin-williams.json - https://github.com/jpederson/colornerd/blob/master/json/sherwin-williams.json | MIT (declared in colornerd's package.json) |
| Benjamin Moore | 3,907 | colornerd, json/benjamin-moore.json - https://github.com/jpederson/colornerd/blob/master/json/benjamin-moore.json | MIT (declared in colornerd's package.json) |
| Behr | 4,658 | colornerd, json/behr.json - https://github.com/jpederson/colornerd/blob/master/json/behr.json | MIT (declared in colornerd's package.json) |

Notes:
- colornerd's package.json declares "license": "MIT". The repository has no separate LICENSE file. Its readme says:
  "All the colorbooks and color names in this library are the property of their respective owners. This is not an official
  project for any book vendor". Color names and codes are trademarks of the paint companies; they are shown only to identify
  the color a user asked for. Screen colors are close but not exact; always check a real paint chip.
- The Benjamin Moore list gives HC-172 as "Revere" (commonly called Revere Pewter). "Revere Pewter" and "Edgecomb Gray"
  are mapped to HC-172 and HC-173 as aliases in backend/services/paint_colors.py.
- Duplicate rows (same code and name) were removed. Where Behr lists the same code twice with slightly different hex
  values, both rows are kept and a code lookup uses the first.
