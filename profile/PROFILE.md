# Creator style profile

Measured by `tools/profile.py` on 5 reference clips (`refs/`, word timings in `words/`). Pause thresholds 0.4 s, 0.8 s, 1.5 s. Average = mean of the per-reference values; median = median of the per-reference values.

| Metric | ref1 | ref2 | ref3 | ref4 | ref5 | **Average** | Median |
|---|---:|---:|---:|---:|---:|---:|---:|
| Frame size | 960x540 | 960x540 | 960x540 | 960x540 | 960x540 | - | - |
| Frame rate (fps) | 15.000 | 15.000 | 15.000 | 15.000 | 15.000 | 15.000 | 15.000 |
| Duration (s) | 90.0 | 90.0 | 90.0 | 90.0 | 90.0 | 90.0 | 90.0 |
| Words (punctuation tokens dropped) | 230 | 183 | 172 | 193 | 106 | - | - |
| Speaking pace, speech span (WPM) | 181.6 | 122.3 | 114.7 | 148.8 | 93.4 | 132.2 | 122.3 |
| Speaking pace, whole clip (WPM) | 153.3 | 122.0 | 114.7 | 128.7 | 70.7 | 117.9 | 122.0 |
| Pauses over 0.4 s (count) | 8 | 9 | 12 | 7 | 5 | 8.2 | 8 |
| Pauses over 0.8 s (count) | 4 | 5 | 6 | 5 | 4 | 4.8 | 5 |
| Pauses over 1.5 s (count) | 0 | 2 | 3 | 1 | 3 | 1.8 | 2 |
| Real pauses, gap >= 0.1 s (count) | 12 | 15 | 15 | 9 | 7 | 11.6 | 12 |
| Median real pause (s) | 0.590 | 0.640 | 0.680 | 0.960 | 0.840 | 0.742 | 0.680 |
| Integrated loudness (LUFS) | -24.5 | -24.3 | -22.3 | -27.2 | -16.9 | -23.04 | -24.30 |
| Loudness range (LU) | 3.5 | 3.3 | 3.3 | 4.3 | 10.3 | 4.94 | 3.50 |
| Cuts per minute, threshold 0.1 | 0.67 | 0.00 | 0.00 | 0.67 | 1.33 | 0.53 | 0.67 |
| Cuts per minute, threshold 0.2 | 0.67 | 0.00 | 0.00 | 0.67 | 1.33 | 0.53 | 0.67 |
| Cuts per minute, threshold 0.3 | 0.67 | 0.00 | 0.00 | 0.67 | 1.33 | 0.53 | 0.67 |

## Outliers

- `wpm_speech_span`: ref1 = 181.58 vs median 122.29 (rule: rel 0.25).
- `cuts_per_min`: ref2 = 0.0 vs median 0.667 (rule: rel 0.25).
- `cuts_per_min`: ref3 = 0.0 vs median 0.667 (rule: rel 0.25).
- `cuts_per_min`: ref5 = 1.333 vs median 0.667 (rule: rel 0.25).
- `lufs_integrated`: ref3 = -22.3 vs median -24.3 (rule: abs 1.5).
- `lufs_integrated`: ref4 = -27.2 vs median -24.3 (rule: abs 1.5).
- `lufs_integrated`: ref5 = -16.9 vs median -24.3 (rule: abs 1.5).
- `lra_lu`: ref5 = 10.3 vs median 3.5 (rule: abs 2.0).

Outlier rules are in `tools/profile.py` (`OUTLIER_RULES`). Flagged references are **kept** in the averages and rules; nothing is dropped. The median is shown next to the average so one outlier is easy to spot.

## What this means for my edit

1. **Pause target.** Average of the per-reference median real pause (gaps of at least 0.1 s) is 0.74 s. Rule: trim any pause over 0.8 s to 0.74 s; always trim pauses over 1.5 s (references average 1.8 of those per clip, and 4.8 over 0.8 s). Pauses between 0.4 s and 0.8 s average 3.4 per clip; keep them when they land on a beat. Note: most word gaps are exactly 0 s (median over all gaps is 0.000 s), so do not use the all-gap median as a target.
2. **Loudness target.** Median integrated loudness is -24.3 LUFS and the average is -23.04 LUFS; loudness range median 3.5 LU, average 4.94 LU. Outliers on loudness: ref3, ref4, ref5; on loudness range: ref5 (kept). Rule: normalize the vertical edit to -24.3 LUFS integrated (median, so the outliers do not move the target), and compress the raw clip first if its loudness range is much wider than 3.5 LU.
3. **Cut pacing.** Scene cuts per minute, average: 0.53 at threshold 0.1, 0.53 at 0.2, 0.53 at 0.3 (one cut every 112.6 s, 112.6 s, 112.6 s). The three thresholds give identical averages, so the detector sees no intermediate changes. Rule: the references hold nearly one continuous shot, so do not exceed 0.53 visual cuts per minute of edit from scene changes. Cuts at removed pauses (rule 1) are a separate, jump-cut choice; this measurement does not cover them.
4. **Caption pacing.** Average speaking pace over the speech span is 132.2 words per minute, i.e. 2.20 words per second (whole-clip average 117.9 WPM). Rule: time caption chunks to this rate: a chunk of N words stays on screen about N / 2.20 s; for example 3 words is 1.36 s.
5. **Frame.** All 5 references are 960x540 at 15.000 fps. Rule: export the vertical edit at 15.00 fps (average of the references) and keep the source's frame rate if it differs from that.

## Caveats

- Word timings come from the provided `words/*.json` transcripts (local faster-whisper base.en, per CREDITS.md). Their accuracy was not checked here, so pause and pace numbers inherit any transcript error.
- Most word gaps are exactly 0 s, so the pause rules use only gaps of at least 0.1 s.
- Scene-cut counts only see score changes above each threshold; jump cuts between similar framings can be missed.
- Loudness is ffmpeg ebur128 on the first audio stream.
