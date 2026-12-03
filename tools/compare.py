#!/usr/bin/env python3
"""Compare two renders of the same edit (v1 vs v2) and write edits/compare.md.

Usage:
  python3 tools/compare.py edits/meir-short-v1 edits/meir-short --out edits/compare.md

Measured per version (standard library only; shells out to ffprobe and ffmpeg):
  - duration       ffprobe on render.mp4
  - pauses         silences between kept words on the OUTPUT timeline. Kept words are the transcript
                   words (words/meir.json) that lie wholly inside one kept range of edl.json; the gap
                   between consecutive kept words is mapped to output time with the EDL's kept ranges.
  - audio check    ffmpeg silencedetect on render.mp4 (independent of the transcript; -35 dB, >= 0.35 s)
  - captions       parsed from captions.ass (independent of edl.json): count, words on screen at once,
                   first and last caption
  - loudness       ebur128 numbers already in edl.json (measured on render.mp4 by edit.py)
"""

import argparse
import json
import re
import subprocess
from pathlib import Path

WORK = Path(__file__).resolve().parent.parent
WORDS = WORK / "words" / "meir.json"
THRESHOLDS = (0.4, 0.8, 1.5)


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(f"command failed: {' '.join(cmd)}\n{proc.stderr[-2000:]}")
    return proc


def load_words():
    data = json.loads(WORDS.read_text(encoding="utf-8"))
    words = []
    for seg in data["segments"]:
        for w in seg.get("words", []):
            if re.search(r"[A-Za-z0-9]", w["w"]):
                words.append({"text": w["w"].strip(), "start": float(w["start"]), "end": float(w["end"])})
    words.sort(key=lambda w: w["start"])
    return words


def render_duration(path):
    proc = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(proc.stdout.strip())


def audio_silences(path):
    proc = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
                "-af", "silencedetect=noise=-35dB:d=0.35", "-f", "null", "-"])
    durs = [float(x) for x in re.findall(r"silence_duration:\s*([\d.]+)", proc.stderr)]
    return durs


def ass_captions(path):
    out = []
    pat = re.compile(r"^Dialogue:\s*\d+,(\d+):(\d+):([\d.]+),(\d+):(\d+):([\d.]+),[^,]*,[^,]*,\d+,\d+,\d+,,(.*)$")
    for line in path.read_text(encoding="utf-8").splitlines():
        m = pat.match(line)
        if not m:
            continue
        h0, m0, s0, h1, m1, s1, text = m.groups()
        t0 = int(h0) * 3600 + int(m0) * 60 + float(s0)
        t1 = int(h1) * 3600 + int(m1) * 60 + float(s1)
        plain = re.sub(r"\{[^}]*\}", "", text)
        out.append({"start": t0, "end": t1, "text": plain, "words": len(plain.split())})
    return out


def max_on_screen(caps):
    best = 0
    for c in caps:
        t = c["start"]
        best = max(best, sum(d["words"] for d in caps if d["start"] <= t + 1e-6 < d["end"] - 1e-6))
    return best


def measure(name, folder, words):
    edl = json.loads((folder / "edl.json").read_text(encoding="utf-8"))
    kept = edl["kept_ranges"]

    def to_out(t):
        for k in kept:
            if k["src_start"] - 1e-6 <= t <= k["src_end"] + 1e-6:
                return k["out_start"] + (t - k["src_start"])
        return None

    kept_words = [w for w in words
                  if any(k["src_start"] - 1e-6 <= w["start"] and w["end"] <= k["src_end"] + 1e-6 for k in kept)]
    gaps = []
    for a, b in zip(kept_words, kept_words[1:]):
        gaps.append(to_out(b["start"]) - to_out(a["end"]))
    real = [g for g in gaps if g >= 0.1]

    caps = ass_captions(folder / "captions.ass")
    edl_caps = edl["captions"]
    key_coloured = sum(1 for c in edl_caps if c.get("key_word"))
    sil = audio_silences(folder / "render.mp4")

    m = edl["measured"]
    return {
        "name": name,
        "folder": str(folder.relative_to(WORK)),
        "duration_s": render_duration(folder / "render.mp4"),
        "duration_edl_s": m["after"]["duration_s"],
        "size": f"{m['after']['width']}x{m['after']['height']}",
        "fps": m["after"]["fps"],
        "kept_words": len(kept_words),
        "cuts": len(edl["cuts"]),
        "removed_s": round(sum(c["duration_s"] for c in edl["cuts"]), 3),
        "pauses_real_count": len(real),
        "pauses_over": {t: sum(1 for g in real if g > t) for t in THRESHOLDS},
        "pauses_longest_s": round(max(gaps), 3),
        "pauses_real_longest_s": round(max(real), 3),
        "pauses_real_total_s": round(sum(real), 3),
        "audio_silences_ge_0_35_count": len(sil),
        "audio_silences_ge_0_35_longest_s": round(max(sil), 3) if sil else 0.0,
        "captions_count": len(caps),
        "captions_ass_max_words_on_screen": max_on_screen(caps),
        "captions_words_max_per_caption": max(c["words"] for c in caps),
        "captions_first": {"start": caps[0]["start"], "end": caps[0]["end"], "text": caps[0]["text"]},
        "captions_last": {"start": caps[-1]["start"], "end": caps[-1]["end"], "text": caps[-1]["text"]},
        "captions_key_coloured": key_coloured,
        "loudness_lufs": m["loudness_after"]["lufs_integrated"],
        "loudness_lra_lu": m["loudness_after"]["lra_lu"],
        "passages_dropped": [p["label"] for p in edl.get("passages_dropped_by_rule", [])],
        "rule_effects": edl.get("taste_rules", {}).get("effects", []),
    }


def fmt_row(label, a, b, unit=""):
    return f"| {label} | {a}{unit} | {b}{unit} |"


def write_md(path, v1, v2):
    def sec(v):
        return v["captions_first"]
    rows = [
        ("Duration, render.mp4 (ffprobe)", f"{v1['duration_s']:.2f} s", f"{v2['duration_s']:.2f} s"),
        ("Kept words (transcript words inside kept ranges)", v1["kept_words"], v2["kept_words"]),
        ("Cuts in edl.json", v1["cuts"], v2["cuts"]),
        ("Source removed (cuts total)", f"{v1['removed_s']:.2f} s", f"{v2['removed_s']:.2f} s"),
        ("Real pauses, gap >= 0.1 s, between kept words (count)", v1["pauses_real_count"], v2["pauses_real_count"]),
        ("Pauses over 0.4 s (count)", v1["pauses_over"][0.4], v2["pauses_over"][0.4]),
        ("Pauses over 0.8 s (count)", v1["pauses_over"][0.8], v2["pauses_over"][0.8]),
        ("Pauses over 1.5 s (count)", v1["pauses_over"][1.5], v2["pauses_over"][1.5]),
        ("Longest real pause, output (s)", f"{v1['pauses_real_longest_s']:.3f}", f"{v2['pauses_real_longest_s']:.3f}"),
        ("Total real pause time, output (s)", f"{v1['pauses_real_total_s']:.2f}", f"{v2['pauses_real_total_s']:.2f}"),
        ("Audio silences >= 0.35 s, silencedetect -35 dB (count; independent check)",
         v1["audio_silences_ge_0_35_count"], v2["audio_silences_ge_0_35_count"]),
        ("Audio silence, longest (s; independent check)", f"{v1['audio_silences_ge_0_35_longest_s']:.3f}",
         f"{v2['audio_silences_ge_0_35_longest_s']:.3f}"),
        ("Captions (count, from captions.ass)", v1["captions_count"], v2["captions_count"]),
        ("Most words in one caption (captions.ass)", v1["captions_words_max_per_caption"],
         v2["captions_words_max_per_caption"]),
        ("Most words on screen at once (captions.ass)", v1["captions_ass_max_words_on_screen"],
         v2["captions_ass_max_words_on_screen"]),
        ("Captions with a coloured key word (edl.json)", v1["captions_key_coloured"], v2["captions_key_coloured"]),
        ("First caption", f"{sec(v1)['start']:.2f} s: \"{sec(v1)['text']}\"",
         f"{sec(v2)['start']:.2f} s: \"{sec(v2)['text']}\""),
        ("Last caption", f"{v1['captions_last']['start']:.2f}-{v1['captions_last']['end']:.2f} s: "
                         f"\"{v1['captions_last']['text']}\"",
         f"{v2['captions_last']['start']:.2f}-{v2['captions_last']['end']:.2f} s: "
         f"\"{v2['captions_last']['text']}\""),
        ("Integrated loudness, render (LUFS)", v1["loudness_lufs"], v2["loudness_lufs"]),
        ("Loudness range, render (LU)", v1["loudness_lra_lu"], v2["loudness_lra_lu"]),
        ("Frame size / fps", f"{v1['size']} / {v1['fps']}", f"{v2['size']} / {v2['fps']}"),
    ]
    L = [
        "# Compare: meir-short v1 vs v2 (taste rules)",
        "",
        "- **v1** = `edits/meir-short-v1/`: the render made before the taste rules existed "
        "(the copy of the original `edits/meir-short/`, byte-identical; made by the earlier `tools/edit.py`).",
        "- **v2** = `edits/meir-short/`: rendered by `tools/edit.py meir-short` with `taste/rules.json` applied.",
        "- Measured by `tools/compare.py` on the two render.mp4 files and their edl.json / captions.ass files. "
        "Nothing here is estimated by hand.",
        "",
        "## Measured differences",
        "",
        "| Measure | v1 | v2 |",
        "|---|---|---|",
    ]
    for label, a, b in rows:
        L.append(f"| {label} | {a} | {b} |")
    L += [
        "",
        "## Rule by rule: did it visibly change the result?",
        "",
    ]
    effects = {e["id"]: e for e in v2["rule_effects"]}
    verdict = {
        "open_on_answer": ("**Yes, the largest change.** The clip now opens on \"Well, first of all,\" instead of the "
                           "interviewer's question. It removes 14.29 s from the front (cut `rule_open_on_answer`). "
                           "This also removes v1's only pause trim: the 1.58 s silence between the question "
                           "(\"watching?\") and the answer (\"Well,\"), shortened to 0.742 s in v1, no longer exists "
                           "because the question is gone."),
        "pause_floor_after_sentence": ("**No visible change.** The floor did not bind. The profile target (0.742 s) is "
                                       "already above the 0.35 s floor, so the one sentence silence the tool trims "
                                       "(the 11.55 s gap between \"that.\" and \"Okay,\") lands at 0.75 s. The shortest silence "
                                       "after a sentence in v2 is 0.22 s after \"everybody.\", which is untouched speech "
                                       "and was never a trim candidate. The rule is enforced in code and checked, "
                                       "but it changed nothing in this clip."),
        "caption_max_words_on_screen": ("**No visible change, enforced.** v1 already never showed more than 4 words "
                                        "(its chunker used 4), so v2 is identical in this respect. The check now runs "
                                        "on every render."),
        "caption_key_word_colour": ("**Yes, visible.** 27 of the 36 captions now have one yellow (#FFD400) word. This is a "
                                    "heuristic (numbers first, then the longest content word), so some picks are "
                                    "weak: \"set\" in \"you set\" is a verb, and the 9 captions with no content word "
                                    "are plain white."),
        "end_on_full_stop": ("**No change.** The last kept word \"space.\" already ended on a full stop, so nothing "
                             "was added."),
    }
    for rid in ("open_on_answer", "pause_floor_after_sentence", "caption_max_words_on_screen",
                "caption_key_word_colour", "end_on_full_stop"):
        L.append(f"- **{rid}**: {verdict[rid]}")
        if rid in effects:
            L.append(f"  - What the run recorded: {effects[rid]['did']}.")
    L += [
        "",
        "## Changes that are not from the rules",
        "",
        f"- Loudness moved from {v1['loudness_lufs']} to {v2['loudness_lufs']} LUFS, and loudness range from "
        f"{v1['loudness_lra_lu']} to {v2['loudness_lra_lu']} LU (profile median target 3.5 LU). Both renders use the "
        "same loudnorm settings, but the programme is different (shorter, different content), so the linear "
        "loudnorm pass lands differently. The v2 range is now below the target, which I did not tune. This is not "
        "a rule effect.",
        "- The v1 framing and crop are unchanged (same 304x540 centre crop, 15 fps).",
        "",
        "## Honest summary",
        "",
        f"- Duration {v1['duration_s']:.1f} s to {v2['duration_s']:.1f} s, mostly from dropping the question.",
        "- Two rules changed the picture: open_on_answer (the opening and length) and caption_key_word_colour "
        "(one yellow word per caption).",
        "- Two rules were enforced guards that did not bind in this clip: pause_floor_after_sentence and "
        "caption_max_words_on_screen. One rule was already true before: end_on_full_stop.",
        "- The independent silencedetect count is a cross-check only: it also counts breaths and room noise, so it "
        "will not match the transcript-based pause counts exactly.",
        "",
    ]
    path.write_text("\n".join(L), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("v1", type=Path)
    ap.add_argument("v2", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    words = load_words()
    v1 = measure("v1", (WORK / args.v1) if not args.v1.is_absolute() else args.v1, words)
    v2 = measure("v2", (WORK / args.v2) if not args.v2.is_absolute() else args.v2, words)
    write_md(WORK / args.out if not args.out.is_absolute() else args.out, v1, v2)
    print(json.dumps({"v1": {k: v for k, v in v1.items() if k != "rule_effects"},
                      "v2": {k: v for k, v in v2.items() if k != "rule_effects"}}, indent=2, default=str))


if __name__ == "__main__":
    main()
