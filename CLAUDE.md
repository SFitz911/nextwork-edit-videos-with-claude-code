# Working rules (edit-videos project)
- Work only inside this folder. Local tools only: python3 (standard library), ffmpeg, ffprobe.
- `raw/meir.mp4` is the raw talking-head clip. `refs/ref1..ref5.mp4` are the five reference videos for the style I want. `words/*.json` are word-level speech-to-text for each (already done; do not try to run speech-to-text yourself).
- Every edit is written to `edits/<name>/` with `render.mp4`, `edl.json` (what was cut and why) and `report.md`. Never modify files in raw/, refs/ or words/.
- Put reusable code in `tools/`. Say plainly in your reply what you ran and what you measured; do not claim anything you did not run.
- Footage is NASA public-domain media; see CREDITS.md.

## Taste rules
- Future edits must read `taste/rules.json`. It holds my taste, one entry per rule (id, plain-English line, params). `tools/edit.py` applies every rule in it and stops if a rule is unknown or missing.
- Do not hard-code a taste preference in `tools/edit.py`. Change or add an entry in `taste/rules.json`, and implement any new rule id in `tools/edit.py`.
- Each edit's `report.md` has a "Taste rules" section saying what each rule did; `edl.json` has the same under `taste_rules`.
- `edits/meir-short-v1/` is the render from before the rules; `edits/compare.md` compares it with the current `edits/meir-short/` (measured by `tools/compare.py`).
