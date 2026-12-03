#!/usr/bin/env python3
"""Measure the editing style of the reference videos.

Standard library only; shells out to ffmpeg and ffprobe.

For each refs/refN.mp4 (with words/refN.json word timings) it measures:
  - speaking pace (words per minute, over the first-word..last-word span,
    and over the whole clip)
  - inter-word pauses: counts over 0.4 / 0.8 / 1.5 s, and the median of
    "real" pauses (gaps of at least 0.1 s)
  - integrated loudness (LUFS) and loudness range (LU) via ffmpeg ebur128
  - visual cuts per minute via ffmpeg scene detection, at several thresholds
  - frame size and frame rate via ffprobe

Then it averages and medians every numeric value across the references,
flags outliers, and writes:
  profile/creator-profile.json   all numbers
  profile/PROFILE.md             table + outliers + "What this means for my edit"

Usage:
  python3 tools/profile.py
"""

import argparse
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
WORK_DIR = TOOLS_DIR.parent

PAUSE_THRESHOLDS = (0.4, 0.8, 1.5)   # seconds; counts are "strictly over"
SCENE_THRESHOLDS = (0.1, 0.2, 0.3)   # ffmpeg scene score; higher = fewer cuts
SCENE_PRIMARY = 0.3                  # threshold used in the table's main row
NOISE_GAP_S = 0.1                    # gaps >= this are "real pauses"

# Outlier rules: "rel" = fraction of the median across references,
# "abs" = absolute distance from the median. Flagged references are kept.
OUTLIER_RULES = {
    "wpm_speech_span": ("rel", 0.25),
    "cuts_per_min": ("rel", 0.25),
    "pauses_over_0_8s_per_min": ("rel", 0.5),
    "lufs_integrated": ("abs", 1.5),
    "lra_lu": ("abs", 2.0),
}


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{proc.stderr[-2000:]}")
    return proc


def frac_to_float(s):
    num, den = s.split("/")
    if float(den) == 0:
        return None
    return float(num) / float(den)


def probe(path):
    proc = run([
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    info = json.loads(proc.stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    fps_avg = frac_to_float(video["avg_frame_rate"])
    fps_r = frac_to_float(video["r_frame_rate"])
    return {
        "width": int(video["width"]),
        "height": int(video["height"]),
        "fps": round(fps_avg if fps_avg else fps_r, 3),
        "duration_s": round(float(info["format"]["duration"]), 3),
        "has_audio": audio is not None,
    }


def load_words(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    raw = [w for seg in data["segments"] for w in seg.get("words", [])]
    kept, dropped = [], 0
    for w in raw:
        text = w["w"]
        # Drop punctuation-only tokens such as "." or stray symbols.
        if not re.search(r"[A-Za-z0-9]", text):
            dropped += 1
            continue
        kept.append((float(w["start"]), float(w["end"]), text))
    kept.sort(key=lambda t: t[0])
    return kept, len(raw), dropped


def pace_and_pauses(words, clip_duration_s):
    n = len(words)
    span = words[-1][1] - words[0][0]
    gaps, overlaps = [], 0
    for prev, nxt in zip(words, words[1:]):
        g = nxt[0] - prev[1]
        if g < 0:
            overlaps += 1
            g = 0.0
        gaps.append(g)

    real_pauses = [g for g in gaps if g >= NOISE_GAP_S]
    sorted_gaps = sorted(gaps)
    p90 = sorted_gaps[min(len(sorted_gaps) - 1, int(round(0.9 * (len(sorted_gaps) - 1))))]

    return {
        "word_count": n,
        "speech_span_s": round(span, 3),
        "wpm_speech_span": round(n / (span / 60), 2),
        "wpm_clip": round(n / (clip_duration_s / 60), 2),
        "gap_count": len(gaps),
        "gaps_exactly_zero": sum(1 for g in gaps if g == 0.0),
        "overlapping_word_pairs": overlaps,
        "pause_count": {f"over_{t:g}s": sum(1 for g in gaps if g > t) for t in PAUSE_THRESHOLDS},
        "pauses_per_min": {
            f"over_{t:g}s_per_min": round(sum(1 for g in gaps if g > t) / (span / 60), 3)
            for t in PAUSE_THRESHOLDS
        },
        "real_pause_count": len(real_pauses),
        "median_real_pause_s": round(statistics.median(real_pauses), 3) if real_pauses else None,
        "median_gap_s_all": round(statistics.median(gaps), 3),
        "p90_gap_s_all": round(p90, 3),
    }


def loudness(path):
    proc = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
        "-map", "0:a:0", "-af", "ebur128", "-f", "null", "-",
    ])
    text = proc.stderr
    i_vals = re.findall(r"I:\s+(-?\d+(?:\.\d+)?)\s+LUFS", text)
    lra_vals = re.findall(r"LRA:\s+(\d+(?:\.\d+)?)\s+LU", text)
    if not i_vals or not lra_vals:
        raise RuntimeError(f"could not parse ebur128 summary for {path}")
    return {"lufs_integrated": float(i_vals[-1]), "lra_lu": float(lra_vals[-1])}


def scene_cuts(path, threshold):
    proc = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
        "-vf", f"select='gt(scene,{threshold})',showinfo",
        "-f", "null", "-",
    ])
    times = [float(t) for t in re.findall(r"pts_time:(-?\d+(?:\.\d+)?)", proc.stderr)]
    return [t for t in times if t > 0.0]  # frame 0 is not a cut


def measure_reference(name, refs_dir, words_dir):
    video_path = refs_dir / f"{name}.mp4"
    words_path = words_dir / f"{name}.json"
    meta = probe(video_path)
    words, raw_count, dropped = load_words(words_path)
    pace = pace_and_pauses(words, meta["duration_s"])
    loud = loudness(video_path) if meta["has_audio"] else {"lufs_integrated": None, "lra_lu": None}

    cuts_by_thr = {}
    for thr in SCENE_THRESHOLDS:
        times = scene_cuts(video_path, thr)
        cuts_by_thr[thr] = {
            "cut_count": len(times),
            "cuts_per_min": round(len(times) / (meta["duration_s"] / 60), 3),
            "cut_times_s": [round(t, 2) for t in times],
        }
    primary = cuts_by_thr[SCENE_PRIMARY]["cuts_per_min"]

    return {
        "frame": {"width": meta["width"], "height": meta["height"], "fps": meta["fps"]},
        "duration_s": meta["duration_s"],
        "speaking": {
            **pace,
            "raw_tokens": raw_count,
            "punctuation_tokens_dropped": dropped,
        },
        "loudness": loud,
        "cuts": {
            "primary_scene_threshold": SCENE_PRIMARY,
            "by_threshold": {f"{t:g}": v for t, v in cuts_by_thr.items()},
        },
        # Flat values used for averages, medians and outlier checks.
        "_flat": {
            "wpm_speech_span": pace["wpm_speech_span"],
            "wpm_clip": pace["wpm_clip"],
            "median_real_pause_s": pace["median_real_pause_s"],
            "median_gap_s_all": pace["median_gap_s_all"],
            "real_pause_count": pace["real_pause_count"],
            "pauses_over_0_4s": pace["pause_count"]["over_0.4s"],
            "pauses_over_0_8s": pace["pause_count"]["over_0.8s"],
            "pauses_over_1_5s": pace["pause_count"]["over_1.5s"],
            "pauses_over_0_4s_per_min": pace["pauses_per_min"]["over_0.4s_per_min"],
            "pauses_over_0_8s_per_min": pace["pauses_per_min"]["over_0.8s_per_min"],
            "pauses_over_1_5s_per_min": pace["pauses_per_min"]["over_1.5s_per_min"],
            "lufs_integrated": loud["lufs_integrated"],
            "lra_lu": loud["lra_lu"],
            "cuts_per_min": primary,
            **{f"cuts_per_min_at_{t:g}": v["cuts_per_min"] for t, v in cuts_by_thr.items()},
            "duration_s": meta["duration_s"],
            "fps": meta["fps"],
        },
    }


def mean_or_none(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.fmean(vals), 3) if vals else None


def median_or_none(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), 3) if vals else None


def aggregate(per_ref, fn):
    keys = per_ref[0]["_flat"].keys()
    return {k: fn([r["_flat"][k] for r in per_ref]) for k in keys}


def find_outliers(names, per_ref):
    out = {}
    for metric, (kind, limit) in OUTLIER_RULES.items():
        vals = {n: r["_flat"][metric] for n, r in zip(names, per_ref)}
        med = statistics.median(vals.values())
        flagged = []
        for n, v in vals.items():
            if kind == "rel":
                dev = abs(v - med) / med if med else float("inf")
                if dev > limit:
                    flagged.append({"ref": n, "value": v, "median": med,
                                    "relative_dev": round(dev, 3)})
            else:
                dev = abs(v - med)
                if dev > limit:
                    flagged.append({"ref": n, "value": v, "median": med,
                                    "abs_dev": round(dev, 3)})
        out[metric] = {"rule": f"{kind} {limit}", "flagged": flagged}
    return out


def fmt(v, digits=2):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def build_rules(names, per_ref, avg, med, outliers):
    """Turn the numbers into editing rules. Every number in the text is read
    from the computed `avg` / `med` dicts (or from per_ref), never typed in."""
    frame_set = sorted({(r["frame"]["width"], r["frame"]["height"], r["frame"]["fps"]) for r in per_ref})
    if len(frame_set) == 1:
        w, h, f = frame_set[0]
        frame_text = f"All {len(names)} references are {w}x{h} at {fmt(f, 3)} fps"
    else:
        frame_text = "references differ: " + ", ".join(f"{w}x{h} @ {fmt(f, 3)} fps" for w, h, f in frame_set)

    wps = avg["wpm_speech_span"] / 60.0
    cpm = {t: avg[f"cuts_per_min_at_{t:g}"] for t in SCENE_THRESHOLDS}
    sec_per_cut = {t: (60.0 / v if v else None) for t, v in cpm.items()}

    rules = []
    rules.append(
        f"1. **Pause target.** Average of the per-reference median real pause (gaps of at least "
        f"{NOISE_GAP_S} s) is {fmt(avg['median_real_pause_s'])} s. Rule: trim any pause over "
        f"{PAUSE_THRESHOLDS[1]} s to {fmt(avg['median_real_pause_s'])} s; always trim pauses over "
        f"{PAUSE_THRESHOLDS[2]} s (references average {fmt(avg['pauses_over_1_5s'], 1)} of those per clip, "
        f"and {fmt(avg['pauses_over_0_8s'], 1)} over {PAUSE_THRESHOLDS[1]} s). Pauses between "
        f"{PAUSE_THRESHOLDS[0]} s and {PAUSE_THRESHOLDS[1]} s average "
        f"{fmt(avg['pauses_over_0_4s'] - avg['pauses_over_0_8s'], 1)} per clip; keep them when they "
        f"land on a beat. Note: most word gaps are exactly 0 s (median over all gaps is "
        f"{fmt(med['median_gap_s_all'], 3)} s), so do not use the all-gap median as a target."
    )
    lufs_flags = ", ".join(f["ref"] for f in outliers["lufs_integrated"]["flagged"]) or "none"
    lra_flags = ", ".join(f["ref"] for f in outliers["lra_lu"]["flagged"]) or "none"
    rules.append(
        f"2. **Loudness target.** Median integrated loudness is {fmt(med['lufs_integrated'], 1)} LUFS and "
        f"the average is {fmt(avg['lufs_integrated'], 2)} LUFS; loudness range median "
        f"{fmt(med['lra_lu'], 1)} LU, average {fmt(avg['lra_lu'], 2)} LU. Outliers on loudness: "
        f"{lufs_flags}; on loudness range: {lra_flags} (kept). Rule: normalize the vertical edit to "
        f"{fmt(med['lufs_integrated'], 1)} LUFS integrated (median, so the outliers do not move the target), "
        f"and compress the raw clip first if its loudness range is much wider than "
        f"{fmt(med['lra_lu'], 1)} LU."
    )
    same = len({cpm[t] for t in SCENE_THRESHOLDS}) == 1
    rules.append(
        f"3. **Cut pacing.** Scene cuts per minute, average: "
        f"{fmt(cpm[0.1], 2)} at threshold 0.1, {fmt(cpm[0.2], 2)} at 0.2, {fmt(cpm[0.3], 2)} at 0.3 "
        f"(one cut every {fmt(sec_per_cut[0.1], 1)} s, {fmt(sec_per_cut[0.2], 1)} s, "
        f"{fmt(sec_per_cut[0.3], 1)} s). "
        + ("The three thresholds give identical averages, so the detector sees no intermediate changes. "
           if same else "")
        + f"Rule: the references hold nearly one continuous shot, so do not exceed "
        f"{fmt(cpm[0.1], 2)} visual cuts per minute of edit from scene changes. Cuts at removed pauses "
        f"(rule 1) are a separate, jump-cut choice; this measurement does not cover them."
    )
    rules.append(
        f"4. **Caption pacing.** Average speaking pace over the speech span is "
        f"{fmt(avg['wpm_speech_span'], 1)} words per minute, i.e. {fmt(wps, 2)} words per second "
        f"(whole-clip average {fmt(avg['wpm_clip'], 1)} WPM). Rule: time caption chunks to this rate: "
        f"a chunk of N words stays on screen about N / {fmt(wps, 2)} s; for example 3 words is "
        f"{fmt(3 / wps, 2)} s."
    )
    rules.append(
        f"5. **Frame.** {frame_text}. Rule: export the vertical edit at {fmt(avg['fps'], 2)} fps "
        f"(average of the references) and keep the source's frame rate if it differs from that."
    )
    return rules


def render_markdown(names, per_ref, avg, med, outliers, rules):
    rows = [
        ("Frame size", lambda r: f"{r['frame']['width']}x{r['frame']['height']}", None, None),
        ("Frame rate (fps)", lambda r: fmt(r["frame"]["fps"], 3), "fps", 3),
        ("Duration (s)", lambda r: fmt(r["duration_s"], 1), "duration_s", 1),
        ("Words (punctuation tokens dropped)", lambda r: str(r["speaking"]["word_count"]), None, None),
        ("Speaking pace, speech span (WPM)", lambda r: fmt(r["speaking"]["wpm_speech_span"], 1), "wpm_speech_span", 1),
        ("Speaking pace, whole clip (WPM)", lambda r: fmt(r["speaking"]["wpm_clip"], 1), "wpm_clip", 1),
        ("Pauses over 0.4 s (count)", lambda r: str(r["speaking"]["pause_count"]["over_0.4s"]), "pauses_over_0_4s", 1),
        ("Pauses over 0.8 s (count)", lambda r: str(r["speaking"]["pause_count"]["over_0.8s"]), "pauses_over_0_8s", 1),
        ("Pauses over 1.5 s (count)", lambda r: str(r["speaking"]["pause_count"]["over_1.5s"]), "pauses_over_1_5s", 1),
        ("Real pauses, gap >= 0.1 s (count)", lambda r: str(r["speaking"]["real_pause_count"]), "real_pause_count", 1),
        ("Median real pause (s)", lambda r: fmt(r["speaking"]["median_real_pause_s"], 3), "median_real_pause_s", 3),
        ("Integrated loudness (LUFS)", lambda r: fmt(r["loudness"]["lufs_integrated"], 1), "lufs_integrated", 2),
        ("Loudness range (LU)", lambda r: fmt(r["loudness"]["lra_lu"], 1), "lra_lu", 2),
        ("Cuts per minute, threshold 0.1", lambda r: fmt(r["cuts"]["by_threshold"]["0.1"]["cuts_per_min"], 2), "cuts_per_min_at_0.1", 2),
        ("Cuts per minute, threshold 0.2", lambda r: fmt(r["cuts"]["by_threshold"]["0.2"]["cuts_per_min"], 2), "cuts_per_min_at_0.2", 2),
        ("Cuts per minute, threshold 0.3", lambda r: fmt(r["cuts"]["by_threshold"]["0.3"]["cuts_per_min"], 2), "cuts_per_min", 2),
    ]
    header = "| Metric | " + " | ".join(names) + " | **Average** | Median |"
    sep = "|---|" + "|".join(["---:"] * (len(names) + 2)) + "|"
    lines = [
        "# Creator style profile",
        "",
        f"Measured by `tools/profile.py` on {len(names)} reference clips (`refs/`, word timings in `words/`). "
        f"Pause thresholds {', '.join(f'{t:g} s' for t in PAUSE_THRESHOLDS)}. "
        f"Average = mean of the per-reference values; median = median of the per-reference values.",
        "",
        header,
        sep,
    ]
    for label, getter, key, digits in rows:
        cells = [getter(r) for r in per_ref]
        if key is None:
            avg_cell = med_cell = "-"
        else:
            avg_cell = fmt(avg[key], digits)
            med_cell = fmt(med[key], digits)
        lines.append(f"| {label} | " + " | ".join(cells) + f" | {avg_cell} | {med_cell} |")

    lines += ["", "## Outliers", ""]
    any_flag = False
    for metric, info in outliers.items():
        for f in info["flagged"]:
            any_flag = True
            lines.append(
                f"- `{metric}`: {f['ref']} = {f['value']} vs median {f['median']} (rule: {info['rule']})."
            )
    if not any_flag:
        lines.append("- No reference crossed an outlier rule.")
    lines += [
        "",
        "Outlier rules are in `tools/profile.py` (`OUTLIER_RULES`). Flagged references are **kept** in "
        "the averages and rules; nothing is dropped. The median is shown next to the average so one "
        "outlier is easy to spot.",
        "",
        "## What this means for my edit",
        "",
    ]
    lines += rules
    lines += ["", "## Caveats", ""]
    lines += [
        "- Word timings come from the provided `words/*.json` transcripts (local faster-whisper base.en, "
        "per CREDITS.md). Their accuracy was not checked here, so pause and pace numbers inherit any "
        "transcript error.",
        "- Most word gaps are exactly 0 s, so the pause rules use only gaps of at least 0.1 s.",
        "- Scene-cut counts only see score changes above each threshold; jump cuts between similar "
        "framings can be missed.",
        "- Loudness is ffmpeg ebur128 on the first audio stream.",
    ]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refs-dir", type=Path, default=WORK_DIR / "refs")
    ap.add_argument("--words-dir", type=Path, default=WORK_DIR / "words")
    ap.add_argument("--out-dir", type=Path, default=WORK_DIR / "profile")
    ap.add_argument("--names", nargs="+", default=[f"ref{i}" for i in range(1, 6)])
    args = ap.parse_args()

    names = args.names
    per_ref = []
    for n in names:
        print(f"measuring {n} ...", file=sys.stderr)
        per_ref.append(measure_reference(n, args.refs_dir, args.words_dir))

    avg = aggregate(per_ref, mean_or_none)
    med = aggregate(per_ref, median_or_none)
    outliers = find_outliers(names, per_ref)
    rules = build_rules(names, per_ref, avg, med, outliers)

    out = {
        "tool": "tools/profile.py",
        "refs": names,
        "settings": {
            "primary_scene_threshold": SCENE_PRIMARY,
            "scene_thresholds": list(SCENE_THRESHOLDS),
            "pause_thresholds_s": list(PAUSE_THRESHOLDS),
            "noise_gap_s": NOISE_GAP_S,
            "outlier_rules": OUTLIER_RULES,
        },
        "per_reference": {n: {k: v for k, v in r.items() if k != "_flat"} for n, r in zip(names, per_ref)},
        "average": {k: v for k, v in avg.items()},
        "median": {k: v for k, v in med.items()},
        "outliers": outliers,
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / "creator-profile.json"
    md_path = args.out_dir / "PROFILE.md"
    json_path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(names, per_ref, avg, med, outliers, rules), encoding="utf-8")
    print(f"wrote {json_path}")
    print(f"wrote {md_path}")


if __name__ == "__main__":
    main()
