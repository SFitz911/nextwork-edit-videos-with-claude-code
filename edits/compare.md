# Compare: meir-short v1 vs v2 (taste rules)

- **v1** = `edits/meir-short-v1/`: the render made before the taste rules existed (the copy of the original `edits/meir-short/`, byte-identical; made by the earlier `tools/edit.py`).
- **v2** = `edits/meir-short/`: rendered by `tools/edit.py meir-short` with `taste/rules.json` applied.
- Measured by `tools/compare.py` on the two render.mp4 files and their edl.json / captions.ass files. Nothing here is estimated by hand.

## Measured differences

| Measure | v1 | v2 |
|---|---|---|
| Duration, render.mp4 (ffprobe) | 48.40 s | 34.80 s |
| Kept words (transcript words inside kept ranges) | 164 | 128 |
| Cuts in edl.json | 4 | 4 |
| Source removed (cuts total) | 101.60 s | 115.20 s |
| Real pauses, gap >= 0.1 s, between kept words (count) | 7 | 5 |
| Pauses over 0.4 s (count) | 4 | 2 |
| Pauses over 0.8 s (count) | 0 | 0 |
| Pauses over 1.5 s (count) | 0 | 0 |
| Longest real pause, output (s) | 0.750 | 0.750 |
| Total real pause time, output (s) | 3.64 | 2.23 |
| Audio silences >= 0.35 s, silencedetect -35 dB (count; independent check) | 3 | 1 |
| Audio silence, longest (s; independent check) | 0.748 | 0.794 |
| Captions (count, from captions.ass) | 47 | 36 |
| Most words in one caption (captions.ass) | 4 | 4 |
| Most words on screen at once (captions.ass) | 4 | 4 |
| Captions with a coloured key word (edl.json) | 0 | 27 |
| First caption | 0.17 s: "Many people across the" | 0.23 s: "Well, first of all," |
| Last caption | 47.98-48.40 s: "space." | 34.38-34.80 s: "space." |
| Integrated loudness, render (LUFS) | -24.3 | -24.2 |
| Loudness range, render (LU) | 3.2 | 1.8 |
| Frame size / fps | 1080x1920 / 15.0 | 1080x1920 / 15.0 |

## Rule by rule: did it visibly change the result?

- **open_on_answer**: **Yes, the largest change.** The clip now opens on "Well, first of all," instead of the interviewer's question. It removes 14.29 s from the front (cut `rule_open_on_answer`). This also removes v1's only pause trim: the 1.58 s silence between the question ("watching?") and the answer ("Well,"), shortened to 0.742 s in v1, no longer exists because the question is gone.
  - What the run recorded: dropped 1 leading interviewer passage(s) 87.04-99.98 s, so the clip opens on the answer at 101.56 s with the word "Well,".
- **pause_floor_after_sentence**: **No visible change.** The floor did not bind. The profile target (0.742 s) is already above the 0.35 s floor, so the one sentence silence the tool trims (the 11.55 s gap between "that." and "Okay,") lands at 0.75 s. The shortest silence after a sentence in v2 is 0.22 s after "everybody.", which is untouched speech and was never a trim candidate. The rule is enforced in code and checked, but it changed nothing in this clip.
  - What the run recorded: 5 real silence(s) follow a sentence end in the output; 1 of them were trimmed, and the shortest trimmed one is 0.750 s (floor 0.35 s); shortest silence after a sentence overall: 0.220 s; the floor did not bind, because the profile target 0.742 s is above it, so every trim kept the target.
- **caption_max_words_on_screen**: **No visible change, enforced.** v1 already never showed more than 4 words (its chunker used 4), so v2 is identical in this respect. The check now runs on every render.
  - What the run recorded: max words on screen at once: 4 (limit 4); 36 caption(s), none overlapping.
- **caption_key_word_colour**: **Yes, visible.** 27 of the 36 captions now have one yellow (#FFD400) word. This is a heuristic (numbers first, then the longest content word), so some picks are weak: "set" in "you set" is a verb, and the 9 captions with no content word are plain white.
  - What the run recorded: highlighted one key word in 27 of 36 caption(s) in #FFD400; 9 caption(s) had no content word to highlight.
- **end_on_full_stop**: **No change.** The last kept word "space." already ended on a full stop, so nothing was added.
  - What the run recorded: last kept word "space." already ends on a full stop; nothing added.

## Changes that are not from the rules

- Loudness moved from -24.3 to -24.2 LUFS, and loudness range from 3.2 to 1.8 LU (profile median target 3.5 LU). Both renders use the same loudnorm settings, but the programme is different (shorter, different content), so the linear loudnorm pass lands differently. The v2 range is now below the target, which I did not tune. This is not a rule effect.
- The v1 framing and crop are unchanged (same 304x540 centre crop, 15 fps).

## Honest summary

- Duration 48.4 s to 34.8 s, mostly from dropping the question.
- Two rules changed the picture: open_on_answer (the opening and length) and caption_key_word_colour (one yellow word per caption).
- Two rules were enforced guards that did not bind in this clip: pause_floor_after_sentence and caption_max_words_on_screen. One rule was already true before: end_on_full_stop.
- The independent silencedetect count is a cross-check only: it also counts breaths and room noise, so it will not match the transcript-based pause counts exactly.
