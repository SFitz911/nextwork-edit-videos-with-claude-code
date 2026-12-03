#!/usr/bin/env python3
"""Build a vertical (1080x1920, 9:16) short from raw/meir.mp4.

Usage:
  python3 tools/edit.py meir-short

Inputs (never modified):
  raw/meir.mp4              source talking-head clip
  words/meir.json           word-level timings (already produced; not re-transcribed here)
  profile/creator-profile.json   style targets (pause, loudness, pace, fps)
  taste/rules.json          taste rules (my judgement); every rule in it is applied

Outputs, written to edits/<name>/:
  render.mp4   the short
  edl.json     every kept range (source + output times) and every cut (source times + reason),
               plus "taste_rules": what each rule did
  report.md    before/after duration, pauses removed, measured loudness, caption count,
               and a "Taste rules" section saying what each rule did
  captions.ass burned-in captions (ASS), timed in the output timeline

Standard library only; shells out to ffmpeg and ffprobe.

Method:
  1. Keep only the chosen passages (time windows in EDITS below, matched to word timings).
     A leading passage with role "interviewer" is dropped by rule open_on_answer.
  2. Drop filler words (um, uh, ...) found inside the passages.
  3. Between kept words: a silence over the profile's pause trigger (0.8 s) is shortened to
     the profile's pause target (average median real pause, ~0.742 s). Passage boundaries
     are cut so exactly the pause target of silence remains. Cuts only fall in silence
     (never inside a word); boundaries are snapped to the frame grid. Silence after a
     sentence-ending word is never left under the floor of rule pause_floor_after_sentence.
  4. Breathing room: 3 frames (0.2 s at 15 fps) before the first and after the last kept word.
  5. Vertical crop: centred 304x540 slice of the 960x540 frame, scaled to 1080x1920.
  6. Captions: 2-4 words per chunk (at most the rule's max_words on screen), split at pauses and
     sentence ends; each caption stays on screen at least 0.9 s and at least N / 2.20 s (profile
     caption pace); bottom third of the frame. Rule caption_key_word_colour colours one number
     or key word per caption.
  7. Loudness: two-pass ffmpeg loudnorm to the profile's median integrated loudness and
     loudness range, after a gentle compressor to bring the wide raw range down.
  8. Taste rules: taste/rules.json is read at run time. Each rule id must be implemented here
     and every implemented rule must be present, or the run stops. Rule end_on_full_stop extends
     the last passage to the next full stop (max_extra_s) if the last kept word has none.
"""

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

WORK = Path(__file__).resolve().parent.parent
PROFILE = WORK / "profile" / "creator-profile.json"
RULES_PATH = WORK / "taste" / "rules.json"

OUT_W, OUT_H = 1080, 1920
BREATH_S = 3 / 15            # three frames at 15 fps
CAPTION_MIN_WORDS = 2        # a caption chunk has 2-4 words (fewer only at a pause or sentence end)
CAPTION_MIN_DISPLAY_S = 0.9  # readability floor: a caption stays up at least this long
CAPTION_BREAK_GAP_S = 0.4    # profile's first pause threshold: a gap this long starts a new caption
REAL_PAUSE_MIN_S = 0.1       # profile.py's "real pause" threshold: gaps below this are not pauses
FILLERS = {"um", "uh", "umm", "uhh", "erm", "hmm"}
SENTENCE_END = re.compile(r"[.?!]$")

# Every rule id in taste/rules.json must be one of these, and every one of these must be in the file.
IMPLEMENTED_RULES = ("open_on_answer", "pause_floor_after_sentence", "caption_max_words_on_screen",
                     "caption_key_word_colour", "end_on_full_stop")

NUMBER_WORDS = {
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
    "hundred", "thousand", "million", "billion", "dozen",
}
# Words that are never the "key noun" of a caption (function words, pronouns, common verbs and adverbs).
KEY_WORD_STOP = {
    "a", "an", "the", "and", "or", "but", "so", "if", "then", "than", "that", "this", "these", "those",
    "it", "its", "i", "im", "you", "youre", "we", "they", "he", "she", "me", "my", "your", "our", "their",
    "him", "her", "us", "them", "is", "are", "was", "were", "be", "been", "being", "am", "do", "does",
    "did", "done", "have", "has", "had", "can", "could", "would", "should", "will", "shall", "may",
    "might", "must", "of", "to", "in", "on", "at", "by", "for", "with", "from", "about", "into", "over",
    "up", "down", "out", "off", "as", "there", "here", "what", "which", "who", "when", "where", "why",
    "how", "all", "any", "some", "many", "much", "more", "most", "each", "every", "no", "not", "yes",
    "okay", "ok", "well", "just", "also", "very", "really", "even", "still", "only", "again", "too",
    "such", "own", "same", "other", "first", "last", "next", "kind", "sort", "something", "someone",
    "everybody", "everyone", "everything", "anything", "anyone", "nothing", "nobody", "get", "got",
    "make", "made", "say", "said", "tell", "told", "know", "think", "want", "need", "going", "go",
    # Contractions, with the apostrophe removed as norm_token() does.
    "cant", "dont", "wont", "isnt", "arent", "wasnt", "didnt", "doesnt", "thats", "theyre", "weve",
    "youve", "ive", "ill", "id", "lets",
}

# Named edits. Passage windows are seconds in raw/meir.mp4; each must start and end on
# word boundaries in words/meir.json (checked at run time).
# role: "interviewer" (a question from the interviewer), "answer", or "closing".
EDITS = {
    "meir-short": {
        "source": "raw/meir.mp4",
        "words": "words/meir.json",
        "passages": [
            # Interviewer's setup and question. Dropped by rule open_on_answer because it leads the clip.
            {"label": "interviewer setup and question", "role": "interviewer", "start": 87.04, "end": 99.98},
            # Her best answer: a message for Maine's children.
            {"label": "best answer: message for Maine's children", "role": "answer",
             "start": 101.56, "end": 132.56},
            # Short closing line.
            {"label": "closing line", "role": "closing", "start": 144.11, "end": 146.75},
        ],
        # Lowered from 45-60 s: the interviewer question (about 13 s) is dropped by taste rule open_on_answer.
        "target_duration_s": (30.0, 60.0),
    },
}


def run(cmd, cwd=None):
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if proc.returncode != 0:
        raise SystemExit(f"command failed ({proc.returncode}): {' '.join(map(str, cmd))}\n"
                         f"{proc.stderr[-3000:]}")
    return proc


def load_targets(path):
    prof = json.loads(path.read_text(encoding="utf-8"))
    return {
        "fps": float(prof["average"]["fps"]),
        "pause_trigger_s": float(prof["settings"]["pause_thresholds_s"][1]),   # 0.8 s
        "pause_target_s": float(prof["average"]["median_real_pause_s"]),       # ~0.742 s
        "words_per_s": float(prof["average"]["wpm_speech_span"]) / 60.0,       # ~2.20
        "lufs": float(prof["median"]["lufs_integrated"]),                      # -24.3
        "lra": float(prof["median"]["lra_lu"]),                                # 3.5
        "source_file": str(path.relative_to(WORK)),
    }


def load_rules(path):
    """Read taste/rules.json. Unknown or missing rule ids stop the run: no rule is silently skipped."""
    data = json.loads(path.read_text(encoding="utf-8"))
    rules = {}
    for r in data["rules"]:
        rid = r.get("id")
        if rid not in IMPLEMENTED_RULES:
            raise SystemExit(f"taste/rules.json: rule '{rid}' is not implemented in tools/edit.py")
        if rid in rules:
            raise SystemExit(f"taste/rules.json: rule '{rid}' appears twice")
        if not r.get("rule") or not isinstance(r.get("params"), dict):
            raise SystemExit(f"taste/rules.json: rule '{rid}' needs a plain-English 'rule' line and 'params'")
        rules[rid] = r
    missing = [rid for rid in IMPLEMENTED_RULES if rid not in rules]
    if missing:
        raise SystemExit(f"taste/rules.json is missing rule(s): {', '.join(missing)}")
    return rules


def load_words(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    words = []
    for seg in data["segments"]:
        for w in seg.get("words", []):
            text = w["w"].strip()
            if not re.search(r"[A-Za-z0-9]", text):
                continue
            words.append({"text": text, "start": float(w["start"]), "end": float(w["end"])})
    words.sort(key=lambda w: w["start"])
    return words


def norm(text):
    return re.sub(r"[^a-z]", "", text.lower())


def norm_token(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def snap(t, fps):
    return round(t * fps) / fps


def snap_up(t, fps):
    return math.ceil(t * fps - 1e-9) / fps


def snap_down(t, fps):
    return math.floor(t * fps + 1e-9) / fps


def excerpt(text, limit=140):
    return text if len(text) <= limit else text[: limit - 1] + "..."


def removed_text(words, c0, c1):
    return " ".join(w["text"] for w in words if w["start"] >= c0 - 1e-6 and w["end"] <= c1 + 1e-6)


def make_cut(words, c0, c1, kind, reason):
    return {
        "src_start": round(c0, 3),
        "src_end": round(c1, 3),
        "duration_s": round(c1 - c0, 3),
        "kind": kind,
        "reason": reason,
        "removed_words": excerpt(removed_text(words, c0, c1)),
    }


def key_word_index(texts):
    """Index of the number or key noun in one caption.

    A number is taken first. Otherwise the longest content word (not a stopword, not an -ly adverb)
    is taken. The standard library has no part-of-speech tagger, so this is an approximation; the
    chosen word is written to edl.json for every caption so it can be checked.
    """
    toks = [norm_token(t) for t in texts]
    for i, t in enumerate(toks):
        if t and (t.isdigit() or t in NUMBER_WORDS):
            return i
    cands = [i for i, t in enumerate(toks)
             if t and t not in KEY_WORD_STOP and not (len(t) > 4 and t.endswith("ly"))]
    if not cands:
        return None
    return max(cands, key=lambda i: (len(toks[i]), -i))


def build_plan(words, duration, cfg, tg, rules):
    fps = tg["fps"]
    p_open = rules["open_on_answer"]["params"]
    floor_s = float(rules["pause_floor_after_sentence"]["params"]["min_silence_after_sentence_s"])
    max_words = int(rules["caption_max_words_on_screen"]["params"]["max_words"])
    full_stop_max_extra = float(rules["end_on_full_stop"]["params"]["max_extra_s"])
    hl_hex = rules["caption_key_word_colour"]["params"]["highlight_colour_hex"]
    effects = []
    target = tg["pause_target_s"]
    if max_words < CAPTION_MIN_WORDS:
        raise SystemExit(f"caption_max_words_on_screen max_words must be >= {CAPTION_MIN_WORDS}")

    # 1. Passages -> word indices. Leading passages with a dropped role are removed (open_on_answer).
    drop_roles = set(p_open["drop_leading_roles"])
    selected, passages, dropped = [], [], []
    leading = True
    for p in cfg["passages"]:
        idx = [i for i, w in enumerate(words)
               if w["start"] >= p["start"] - 0.05 and w["end"] <= p["end"] + 0.05]
        if not idx:
            raise SystemExit(f"no words found for passage {p['label']}")
        if abs(words[idx[0]]["start"] - p["start"]) > 0.05 or abs(words[idx[-1]]["end"] - p["end"]) > 0.05:
            raise SystemExit(f"passage '{p['label']}' does not line up with word boundaries")
        if idx != list(range(idx[0], idx[-1] + 1)):
            raise SystemExit(f"passage '{p['label']}' is not contiguous in the transcript")
        rec = {
            "label": p["label"],
            "role": p["role"],
            "start": round(words[idx[0]]["start"], 3),
            "end": round(words[idx[-1]]["end"], 3),
            "text": " ".join(words[i]["text"] for i in idx),
        }
        if leading and p["role"] in drop_roles:
            if p_open["require_question_mark"] and "?" not in rec["text"]:
                raise SystemExit(f"open_on_answer: '{p['label']}' is marked {p['role']} but has no question mark")
            dropped.append(rec)
            continue
        leading = False
        selected += idx
        passages.append(rec)
    if not passages:
        raise SystemExit("every passage was dropped; nothing left to edit")
    if dropped:
        effects.append({
            "id": "open_on_answer",
            "did": (f"dropped {len(dropped)} leading interviewer passage(s) "
                    + "; ".join(f"{d['start']:.2f}-{d['end']:.2f} s" for d in dropped)
                    + f", so the clip opens on the answer at {passages[0]['start']:.2f} s "
                    f"with the word \"{passages[0]['text'].split()[0]}\""),
        })
    else:
        effects.append({"id": "open_on_answer", "did": "no leading interviewer passage; nothing dropped"})

    # 2. Filler words inside the passages.
    filler_idx = {i for i in selected if norm(words[i]["text"]) in FILLERS}
    all_filler_hits = [
        {"word": words[i]["text"], "start": round(words[i]["start"], 3)}
        for i, w in enumerate(words) if norm(w["text"]) in FILLERS
    ]
    kept_idx = [i for i in selected if i not in filler_idx]

    # 2b. end_on_full_stop: if the last kept word has no full stop, extend to the next one.
    last = kept_idx[-1]
    ext = []
    if not SENTENCE_END.search(words[last]["text"]):
        j = last + 1
        while j < len(words) and words[j]["end"] <= words[last]["end"] + full_stop_max_extra:
            if norm(words[j]["text"]) not in FILLERS:
                ext.append(j)
                if SENTENCE_END.search(words[j]["text"]):
                    break
            j += 1
        if not ext or not SENTENCE_END.search(words[ext[-1]]["text"]):
            raise SystemExit(f"end_on_full_stop: no full stop within {full_stop_max_extra} s after "
                             f"\"{words[last]['text']}\" at {words[last]['end']:.2f} s")
        kept_idx = kept_idx + ext
        effects_end = (f"last kept word \"{words[last]['text']}\" had no full stop; extended by {len(ext)} "
                       f"word(s) ({words[ext[0]]['start']:.2f}-{words[ext[-1]]['end']:.2f} s): "
                       f"\"{' '.join(words[i]['text'] for i in ext)}\"")
    else:
        effects_end = f"last kept word \"{words[last]['text']}\" already ends on a full stop; nothing added"

    # 3-4. Keep ranges and cuts, in source time.
    fps_snap = lambda t: snap(t, fps)
    t_first = words[kept_idx[0]]["start"]
    t_last = words[kept_idx[-1]]["end"]
    clip_start = fps_snap(max(0.0, t_first - BREATH_S))
    clip_end = fps_snap(min(duration, t_last + BREATH_S))

    keep, cuts = [], []
    if dropped:
        d0 = dropped[0]["start"]
        if d0 > 0:
            cuts.append(make_cut(words, 0.0, d0, "outside_before",
                                 "before the chosen passages (not part of the chosen answer)"))
        cuts.append(make_cut(words, d0, clip_start, "rule_open_on_answer",
                             "interviewer question dropped so the clip opens on the answer "
                             "(taste rule open_on_answer); the silence before the answer is in this cut"))
    elif clip_start > 0:
        cuts.append(make_cut(words, 0.0, clip_start, "outside_before",
                             "before the chosen passages (not part of the chosen answer)"))
    cur = clip_start
    pause_trims = []
    cut_joins = []   # kept-word joins after a sentence end where the tool cut silence
    for a, b in zip(kept_idx, kept_idx[1:]):
        E, S = words[a]["end"], words[b]["start"]
        gap = S - E
        after_sentence = bool(SENTENCE_END.search(words[a]["text"]))
        # Silence to leave at this join. After a sentence it never goes under the floor.
        keep_s = max(target, floor_s) if after_sentence else target
        if b == a + 1:
            # Same run of speech: only silences over the trigger are shortened.
            if gap <= tg["pause_trigger_s"]:
                continue
            c0, c1 = fps_snap(E + keep_s / 2), fps_snap(S - keep_s / 2)
            kind = "pause_trim"
            reason = (f"silence of {gap:.2f} s between \"{words[a]['text']}\" and \"{words[b]['text']}\" "
                      f"shortened to {keep_s:.3f} s (profile pause target"
                      f"{', raised to the sentence floor' if keep_s > target else ''})")
            pause_trims.append({"after": words[a]["text"], "before": words[b]["text"],
                                "gap_s": round(gap, 3), "removed_s": round(gap - keep_s, 3)})
        else:
            removed = range(a + 1, b)
            if all(i in filler_idx for i in removed):
                kind = "filler"
                shown = ", ".join(sorted({words[i]["text"] for i in removed}))
                reason = f"filler word(s) \"{shown}\" removed"
                if gap >= keep_s:
                    c0, c1 = fps_snap(E + keep_s / 2), fps_snap(S - keep_s / 2)
                else:
                    c0, c1 = snap_up(E, fps), snap_down(S, fps)
            else:
                kind = "passage_break"
                if gap <= keep_s:
                    # Already at or under the silence to keep: nothing to trim, the two ranges join.
                    continue
                reason = ("outside the chosen passages (interviewer remarks or other answers); "
                          f"{keep_s:.3f} s of silence kept at the join")
                c0, c1 = fps_snap(E + keep_s / 2), fps_snap(S - keep_s / 2)
        if not c1 > c0:
            raise SystemExit(f"degenerate cut {c0}..{c1} between words {a} and {b}")
        remaining = gap - (c1 - c0)
        if after_sentence:
            if remaining < floor_s - 1e-6:
                raise SystemExit(f"pause_floor_after_sentence: cut after \"{words[a]['text']}\" would leave "
                                 f"{remaining:.3f} s of silence (< {floor_s} s)")
            cut_joins.append((a, b))
        keep.append((cur, c0))
        cuts.append(make_cut(words, c0, c1, kind, reason))
        cur = c1
    keep.append((cur, clip_end))
    if clip_end < duration:
        cuts.append(make_cut(words, clip_end, duration, "outside_after",
                             "after the chosen passages (not part of the chosen answer)"))

    # Coverage check: keep + cuts tile [0, duration] exactly.
    segs = sorted([(s, e) for s, e in keep] + [(c["src_start"], c["src_end"]) for c in cuts])
    pos = 0.0
    for s, e in segs:
        if abs(s - pos) > 1e-3:
            raise SystemExit(f"EDL gap or overlap at {pos:.3f}..{s:.3f}")
        pos = e
    if abs(pos - duration) > 1e-3:
        raise SystemExit(f"EDL does not reach the end of the source ({pos:.3f} vs {duration:.3f})")

    keep_list = []
    out_acc = 0.0
    for s, e in keep:
        if e - s < 0.05:
            raise SystemExit(f"kept range too short: {s:.3f}..{e:.3f}")
        keep_list.append({"src_start": round(s, 3), "src_end": round(e, 3),
                          "out_start": round(out_acc, 3), "out_end": round(out_acc + e - s, 3),
                          "duration_s": round(e - s, 3)})
        out_acc += e - s

    def to_out(t):
        for k in keep_list:
            if k["src_start"] - 1e-6 <= t <= k["src_end"] + 1e-6:
                return k["out_start"] + (t - k["src_start"])
        raise SystemExit(f"time {t:.3f} is not inside any kept range")

    # Mid-word check: every kept word lies entirely inside one kept range.
    for i in kept_idx:
        w = words[i]
        ok = any(k["src_start"] - 1e-6 <= w["start"] and w["end"] <= k["src_end"] + 1e-6 for k in keep_list)
        if not ok:
            raise SystemExit(f"word '{w['text']}' at {w['start']:.2f} would be cut mid-word")

    # Pause checks on the output timeline, after a sentence end.
    # "Pause" = a real silence (source gap >= REAL_PAUSE_MIN_S, as in profile.py); zero-length joins are not pauses.
    # The floor governs silences the tool trims (cut_joins); untouched speaker pauses are reported only.
    real_sent_pairs = [(a, b) for a, b in zip(kept_idx, kept_idx[1:])
                       if SENTENCE_END.search(words[a]["text"])
                       and words[b]["start"] - words[a]["end"] >= REAL_PAUSE_MIN_S]
    real_sent_gaps = [to_out(words[b]["start"]) - to_out(words[a]["end"]) for a, b in real_sent_pairs]
    cut_gaps = [to_out(words[b]["start"]) - to_out(words[a]["end"]) for a, b in cut_joins]
    if cut_gaps and min(cut_gaps) < floor_s - 1e-6:
        raise SystemExit(f"pause_floor_after_sentence: trimmed output silence {min(cut_gaps):.3f} s is under the floor")
    min_sent_gap = min(real_sent_gaps) if real_sent_gaps else None
    floor_binding = floor_s > target
    effects.append({
        "id": "pause_floor_after_sentence",
        "did": (f"{len(real_sent_pairs)} real silence(s) follow a sentence end in the output; "
                f"{len(cut_joins)} of them were trimmed, and the shortest trimmed one is "
                + (f"{min(cut_gaps):.3f} s" if cut_gaps else "n/a")
                + f" (floor {floor_s} s); shortest silence after a sentence overall: "
                + (f"{min_sent_gap:.3f} s" if min_sent_gap is not None else "n/a")
                + ("; the floor was binding" if floor_binding else
                   f"; the floor did not bind, because the profile target {target:.3f} s is above it, "
                   f"so every trim kept the target")),
        "sentence_silences_checked": len(real_sent_pairs),
        "sentence_silences_trimmed": len(cut_joins),
        "min_trimmed_sentence_silence_s": round(min(cut_gaps), 3) if cut_gaps else None,
        "min_sentence_silence_s": round(min_sent_gap, 3) if min_sent_gap is not None else None,
        "floor_binding": floor_binding,
    })

    # 6. Captions: 2..max_words word chunks, split at pauses and sentence ends. A chunk takes the
    #    fewest words that give at least CAPTION_MIN_DISPLAY_S of speech (and at least the
    #    profile time N / words_per_s), so short captions do not flash by.
    seq = [words[i] for i in kept_idx]

    def is_break(j):
        """True if a caption must end after seq[j]."""
        if SENTENCE_END.search(seq[j]["text"]):
            return True
        return j + 1 < len(seq) and seq[j + 1]["start"] - seq[j]["end"] > CAPTION_BREAK_GAP_S

    chunks, i = [], 0
    while i < len(seq):
        limit = i + 1                                  # exclusive end of the longest allowed chunk
        while limit < len(seq) and limit - i < max_words and not is_break(limit - 1):
            limit += 1
        n_max = limit - i
        n = n_max
        for cand in range(min(CAPTION_MIN_WORDS, n_max), n_max + 1):
            span = seq[i + cand - 1]["end"] - seq[i]["start"]
            if span >= max(CAPTION_MIN_DISPLAY_S, cand / tg["words_per_s"]):
                n = cand
                break
        chunks.append(seq[i:i + n])
        i += n

    captions = []
    for n, ch in enumerate(chunks):
        s = to_out(ch[0]["start"])
        natural_end = to_out(ch[-1]["end"])
        floor_end = s + max(CAPTION_MIN_DISPLAY_S, len(ch) / tg["words_per_s"])
        end = max(natural_end, floor_end)
        if n + 1 < len(chunks):
            end = min(end, to_out(chunks[n + 1][0]["start"]) - 0.02)
        else:
            end = min(end, keep_list[-1]["out_end"])
        texts = [w["text"] for w in ch]
        k = key_word_index(texts)
        captions.append({"index": n + 1, "out_start": round(s, 3), "out_end": round(end, 3),
                         "words": len(ch), "text": " ".join(texts), "word_list": texts,
                         "key_word_index": k, "key_word": texts[k] if k is not None else None})

    # Words on screen: the count only changes when a caption starts, so check at each start.
    max_on_screen = 0
    for c in captions:
        t = c["out_start"]
        on = sum(d["words"] for d in captions if d["out_start"] <= t + 1e-6 < d["out_end"] - 1e-6)
        max_on_screen = max(max_on_screen, on)
    if max_on_screen > max_words:
        raise SystemExit(f"caption_max_words_on_screen: {max_on_screen} words on screen (limit {max_words})")
    n_hl = sum(1 for c in captions if c["key_word"])
    effects.append({
        "id": "caption_max_words_on_screen",
        "did": (f"max words on screen at once: {max_on_screen} (limit {max_words}); "
                f"{len(captions)} caption(s), none overlapping"),
        "max_words_on_screen": max_on_screen,
    })
    effects.append({
        "id": "caption_key_word_colour",
        "did": (f"highlighted one key word in {n_hl} of {len(captions)} caption(s) in {hl_hex}; "
                f"{len(captions) - n_hl} caption(s) had no content word to highlight"),
        "highlighted_captions": n_hl,
    })
    effects.append({"id": "end_on_full_stop", "did": effects_end,
                    "last_word": words[kept_idx[-1]]["text"],
                    "last_word_ends_sentence": bool(SENTENCE_END.search(words[kept_idx[-1]]["text"]))})

    # Output-timeline pauses between kept words (verification of the pause target).
    out_gaps = []
    for a, b in zip(kept_idx, kept_idx[1:]):
        out_gaps.append(to_out(words[b]["start"]) - to_out(words[a]["end"]))
    src_gaps = [words[b]["start"] - words[a]["end"] for a, b in zip(kept_idx, kept_idx[1:])]

    out_duration = sum(k["duration_s"] for k in keep_list)
    lo, hi = cfg["target_duration_s"]
    if not lo <= out_duration <= hi:
        raise SystemExit(f"output is {out_duration:.2f} s, outside the {lo:.0f}-{hi:.0f} s target")

    return {
        "passages": passages,
        "passages_dropped_by_rule": dropped,
        "filler_hits_in_transcript": all_filler_hits,
        "filler_words_removed": [words[i]["text"] for i in sorted(filler_idx)],
        "kept_ranges": keep_list,
        "cuts": cuts,
        "pause_trims": pause_trims,
        "captions": captions,
        "caption_max_words": max_words,
        "highlight_colour_hex": hl_hex,
        "rule_effects": effects,
        "kept_word_count": len(kept_idx),
        "source_gaps_between_kept_words": src_gaps,
        "output_gaps_between_kept_words": out_gaps,
        "output_duration_s": round(out_duration, 3),
        "source_duration_s": round(duration, 3),
        "_keep": keep,
        "_out_gaps": out_gaps,
        "_src_gaps": src_gaps,
    }


def ass_time(t):
    cs = int(round(t * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_colour(hex_rgb):
    """'#RRGGBB' -> ASS '&HAABBGGRR&' (opaque)."""
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}&".upper()


def write_ass(path, captions, highlight_hex):
    hl = ass_colour(highlight_hex)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {OUT_W}
PlayResY: {OUT_H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,62,&H00FFFFFF,&H000000FF,&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,3,10,0,2,70,70,300,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for c in captions:
        parts = []
        for k, w in enumerate(c["word_list"]):
            w = w.replace("{", "(").replace("}", ")")
            if k == c["key_word_index"]:
                parts.append("{\\1c%s}%s{\\1c&HFFFFFF&}" % (hl, w))
            else:
                parts.append(w)
        lines.append(f"Dialogue: 0,{ass_time(c['out_start'])},{ass_time(c['out_end'])},Default,,0,0,0,,"
                     f"{' '.join(parts)}")
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def filter_graph(keep, captions_name):
    parts = []
    for i, (s, e) in enumerate(keep):
        parts.append(f"[0:v]trim=start={s:.6f}:end={e:.6f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim=start={s:.6f}:end={e:.6f},asetpts=PTS-STARTPTS[a{i}]")
    n = len(keep)
    joins = "".join(f"[v{i}][a{i}]" for i in range(n))
    parts.append(f"{joins}concat=n={n}:v=1:a=1[vcat][acat]")
    # Centred 9:16 slice of the 960x540 frame: 540 * 9/16 = 303.75 -> 304 px wide, x = (960-304)/2.
    parts.append(f"[vcat]crop=304:540:328:0,scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1,"
                 f"fps=15,ass={captions_name}[vout]")
    # Gentle compression to bring the raw clip's 8.6 LU range down before loudnorm.
    parts.append("[acat]acompressor=threshold=0.063:ratio=3:attack=10:release=250:makeup=1[aout]")
    return ";".join(parts)


def ebur_summary(path):
    proc = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
                "-af", "ebur128=peak=true", "-f", "null", "-"])
    text = proc.stderr
    return {
        "lufs_integrated": float(re.findall(r"I:\s+(-?\d+(?:\.\d+)?)\s+LUFS", text)[-1]),
        "lra_lu": float(re.findall(r"LRA:\s+(\d+(?:\.\d+)?)\s+LU", text)[-1]),
        "true_peak_dbtp": float(re.findall(r"Peak:\s+(-?\d+(?:\.\d+)?)\s+dBFS", text)[-1]),
    }


def probe(path):
    proc = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    info = json.loads(proc.stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    num, den = v["avg_frame_rate"].split("/")
    return {
        "width": int(v["width"]), "height": int(v["height"]),
        "fps": round(float(num) / float(den), 3),
        "duration_s": round(float(info["format"]["duration"]), 3),
        "audio_codec": a["codec_name"] if a else None,
    }


def loudnorm_json(stderr):
    m = re.search(r"\{\s*\"input_i\".*?\}", stderr, re.S)
    if not m:
        raise SystemExit("could not parse loudnorm measurements")
    return json.loads(m.group(0))


def write_report(path, name, plan, targets, before, after, loud_before, loud_after, loud_norm, caption_count):
    trims = plan["pause_trims"]
    removed_pause_s = sum(t["removed_s"] for t in trims)
    out_gaps = plan["_out_gaps"]
    src_gaps = plan["_src_gaps"]
    cut_total = sum(c["duration_s"] for c in plan["cuts"])
    max_words = plan["caption_max_words"]
    lines = [
        f"# Report: {name}",
        "",
        f"Source: `{targets['source']}` ({before['duration_s']:.2f} s, 960x540 at 15 fps). "
        f"Output: `render.mp4` ({after['width']}x{after['height']}, {after['fps']:.3f} fps, "
        f"{after['duration_s']:.2f} s). Generated by `tools/edit.py {name}` with `taste/rules.json`.",
        "",
        "## Duration",
        "",
        f"- Before: {before['duration_s']:.2f} s (full clip).",
        f"- After: {after['duration_s']:.2f} s (target {plan['target_range']}).",
        f"- Removed: {cut_total:.2f} s in {len(plan['cuts'])} cuts.",
        "",
        "## Taste rules",
        "",
        "Every rule in `taste/rules.json` was applied. What each one did:",
        "",
    ]
    for e in plan["rule_effects"]:
        lines.append(f"- **{e['id']}**: {e['did']}.")
    lines += [
        "",
        "## Passages kept",
        "",
    ]
    for p in plan["passages"]:
        lines.append(f"- {p['start']:.2f}-{p['end']:.2f} s ({p['label']}): \"{excerpt(p['text'], 300)}\"")
    for p in plan["passages_dropped_by_rule"]:
        lines.append(f"- Dropped by rule open_on_answer, {p['start']:.2f}-{p['end']:.2f} s "
                     f"({p['label']}): \"{excerpt(p['text'], 300)}\"")
    lines += [
        "",
        "## Dead air and fillers",
        "",
        f"- Filler words in transcript (um/uh/...): {len(plan['filler_hits_in_transcript'])} found anywhere in "
        f"the clip; {len(plan['filler_words_removed'])} removed from the kept passages.",
        f"- Pauses (silence between kept words) over {targets['pause_trigger_s']} s: {len(trims)} found and shortened "
        f"to {targets['pause_target_s']:.3f} s, removing {removed_pause_s:.2f} s in total.",
        f"- Longest silence between kept words: source {max(src_gaps):.2f} s, output {max(out_gaps):.2f} s.",
        f"- Silences between kept words in output: {sum(1 for g in out_gaps if g > targets['pause_trigger_s'])} over "
        f"{targets['pause_trigger_s']} s; {sum(1 for g in out_gaps if 0.4 < g <= targets['pause_trigger_s'])} "
        f"between 0.4 and {targets['pause_trigger_s']} s (kept).",
        "",
        "## Loudness",
        "",
        f"- Target (profile median): {targets['lufs']} LUFS integrated, {targets['lra']} LU range.",
        f"- Raw clip (ebur128): {loud_before['lufs_integrated']} LUFS, {loud_before['lra_lu']} LU, "
        f"true peak {loud_before['true_peak_dbtp']} dBTP.",
        f"- Loudnorm measured on the cut (before gain): {loud_norm['input_i']} LUFS, {loud_norm['input_lra']} LU, "
        f"true peak {loud_norm['input_tp']} dBTP. Final pass requested `linear=true`; ffmpeg applied "
        f"**{loud_norm['final_pass_normalization_type']}** normalisation "
        f"(target offset {loud_norm['target_offset']} LU).",
        f"- **Render (measured with ebur128 on render.mp4): {loud_after['lufs_integrated']} LUFS integrated, "
        f"{loud_after['lra_lu']} LU range, true peak {loud_after['true_peak_dbtp']} dBTP.**",
        "",
        "## Captions",
        "",
        f"- {caption_count} caption chunks of {CAPTION_MIN_WORDS}-{max_words} words, each on screen at least "
        f"{CAPTION_MIN_DISPLAY_S} s and at least N / {targets['words_per_s']:.2f} s (profile pace), "
        f"bottom third of the frame (`captions.ass`). Key word per caption in `edl.json` (`key_word`).",
        "",
        "## Crop and frame",
        "",
        "- Centred crop: 304x540 at x=328 from the 960x540 frame, scaled to 1080x1920 (about 3.55x upscale; "
        "the source is 540p, so the picture is softer than native 1080p).",
        f"- Frame rate: {targets['fps']:.0f} fps (profile average).",
        "",
        "## Cuts",
        "",
        f"Every removed span is listed with its reason in `edl.json` ({len(plan['cuts'])} cuts).",
        "",
        "## Checks",
        "",
        f"- Mid-word cuts: 0 ({plan['kept_word_count']} kept words each checked to sit inside one kept range).",
        f"- Captions: {caption_count}; render frames checked separately (see frames/).",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", choices=sorted(EDITS), help="edit name, e.g. meir-short")
    args = ap.parse_args()

    cfg = EDITS[args.name]
    targets = load_targets(PROFILE)
    targets["source"] = cfg["source"]
    rules = load_rules(RULES_PATH)
    src = WORK / cfg["source"]
    words = load_words(WORK / cfg["words"])
    before = probe(src)
    if abs(before["fps"] - targets["fps"]) > 0.01:
        print(f"note: source fps {before['fps']} differs from profile fps {targets['fps']}", file=sys.stderr)

    out_dir = WORK / "edits" / args.name
    work = out_dir / "_work"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    plan = build_plan(words, before["duration_s"], cfg, targets, rules)
    plan["target_range"] = f"{cfg['target_duration_s'][0]:.0f}-{cfg['target_duration_s'][1]:.0f} s"
    keep = plan.pop("_keep")
    plan.pop("_out_gaps")
    plan.pop("_src_gaps")
    out_gaps = plan["output_gaps_between_kept_words"]
    src_gaps = plan["source_gaps_between_kept_words"]

    write_ass(work / "captions.ass", plan["captions"], plan["highlight_colour_hex"])
    shutil.copy(work / "captions.ass", out_dir / "captions.ass")

    # Pass 1: cut, crop, caption, compress video; keep audio lossless in an intermediate.
    pre = work / "pre.mkv"
    graph = filter_graph(keep, "captions.ass")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
         "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
         "-c:a", "pcm_s16le", str(pre)], cwd=work)

    # Pass 2: measure, then loudnorm linearly to the profile target.
    measure = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(pre), "-map", "0:a:0",
                   "-af", f"loudnorm=I={targets['lufs']}:TP=-1.5:LRA={targets['lra']}:print_format=json",
                   "-f", "null", "-"])
    loud_norm = loudnorm_json(measure.stderr)
    loud_before = ebur_summary(src)
    loud_norm_af = (f"loudnorm=I={targets['lufs']}:TP=-1.5:LRA={targets['lra']}"
                    f":measured_I={loud_norm['input_i']}:measured_TP={loud_norm['input_tp']}"
                    f":measured_LRA={loud_norm['input_lra']}:measured_thresh={loud_norm['input_thresh']}"
                    f":offset={loud_norm['target_offset']}:linear=true:print_format=summary")
    render = out_dir / "render.mp4"
    pass2 = run(["ffmpeg", "-y", "-hide_banner", "-i", str(pre),
                 "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy",
                 "-af", loud_norm_af, "-ar", "48000", "-ac", "2", "-c:a", "aac", "-b:a", "192k",
                 "-movflags", "+faststart", str(render)])
    mode = re.search(r"Normalization Type:\s+(\w+)", pass2.stderr)
    loud_norm["final_pass_normalization_type"] = mode.group(1) if mode else "unknown"
    loud_after = ebur_summary(render)
    after = probe(render)
    caption_count = len(plan["captions"])

    # Write EDL (kept ranges and every cut with reason, plus what each taste rule did).
    edl = {
        "name": args.name,
        "source": cfg["source"],
        "output": {"width": OUT_W, "height": OUT_H, "fps": targets["fps"],
                   "crop_src": {"x": 328, "y": 0, "w": 304, "h": 540}},
        "targets_from_profile": {k: targets[k] for k in
                                 ("fps", "pause_trigger_s", "pause_target_s", "words_per_s", "lufs", "lra")},
        "taste_rules": {"file": "taste/rules.json", "rules": rules, "effects": plan["rule_effects"]},
        "passages": plan["passages"],
        "passages_dropped_by_rule": plan["passages_dropped_by_rule"],
        "kept_ranges": plan["kept_ranges"],
        "cuts": plan["cuts"],
        "filler_words_removed": plan["filler_words_removed"],
        "filler_hits_in_transcript": plan["filler_hits_in_transcript"],
        "captions": plan["captions"],
        "measured": {"before": before, "after": after, "loudness_before": loud_before,
                     "loudness_after": loud_after, "loudnorm_input": loud_norm},
    }
    (out_dir / "edl.json").write_text(json.dumps(edl, indent=2) + "\n", encoding="utf-8")

    plan_for_report = dict(plan)
    plan_for_report["_out_gaps"] = out_gaps
    plan_for_report["_src_gaps"] = src_gaps
    write_report(out_dir / "report.md", args.name, plan_for_report, {**targets, "source": cfg["source"]},
                 before, after, loud_before, loud_after, loud_norm, caption_count)

    shutil.rmtree(work)
    print(f"wrote {render}")
    print(f"wrote {out_dir / 'edl.json'}")
    print(f"wrote {out_dir / 'report.md'}")
    print(f"output {after['duration_s']:.2f} s, {after['width']}x{after['height']}, {after['fps']} fps, "
          f"{loud_after['lufs_integrated']} LUFS, {caption_count} captions, {len(plan['cuts'])} cuts")


if __name__ == "__main__":
    main()
