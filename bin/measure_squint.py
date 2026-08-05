#!/usr/bin/env python3
"""Measure how far Nigel's eyelid actually travels, from a zoomed face video.

Usage:
    measure_squint.py CLIP.MOV squint_manifest.json [--json OUT] [--verbose]

Answers one question: is a short squint VISIBLE, or is it a firmware state with
no outward sign? `eye:squint:25` is partial every time according to the switch,
but that only says the cam didn't complete a cycle — it says nothing about
whether a person can see it.

The design is shaped by four trackers that failed on this project:

* Silhouette centroid couldn't separate turn from lean.
* A teal wing mask traded pixels with the body as lighting shifted.
* A dark-pixel head mask measured the window blinds and returned an identical
  centroid for all twelve positions.
* Frame differencing failed on the beak clips because handheld shake dominated.

Every one of those picked the region to measure IN ADVANCE, by colour or by
guess, and every one ended up measuring something that wasn't the target. So
this picks the region FROM THE DATA: on a locked-off tripod shot of a face
doing nothing but blink, the highest-variance pixels ARE the eyelid. Nothing
else in frame moves.

Two independent checks decide whether the result is trustworthy, and they run
BEFORE any number is reported:

1. HEADER CHECK. Segment k opens with exactly k blinks. If the signal doesn't
   resolve k excursions for every segment, the metric isn't tracking the lid
   and the script says so instead of printing plausible-looking numbers.

2. REST CHECK. The firmware independently classifies each trial: `rest` means
   the lids completed the cycle and returned to open, `squint` means they
   stopped partway. A real lid metric MUST read ~0 displacement on `rest`
   trials and non-zero on `squint` trials. If the two groups look alike, the
   signal is noise, no matter how clean it looks.

Frames are STREAMED, never seeked — `ffmpeg -ss` is not frame-exact, so seeking
would make every timing here untrustworthy.
"""

import argparse
import json
import subprocess
import sys

try:
    import numpy as np
except ImportError:
    sys.exit("numpy required: .venv-dev/bin/python3 -m pip install numpy")

WORK_W = 192          # analysis width; the lid is many pixels across at this size
ROI_FRACTION = 0.04   # top 4% most-variable pixels become the ROI


def probe(clip):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=r_frame_rate,avg_frame_rate,width,height",
         "-show_entries", "format=duration", "-of", "json", clip],
        capture_output=True, text=True, check=True).stdout
    d = json.loads(out)
    s = d["streams"][0]
    # avg_frame_rate over r_frame_rate: r_frame_rate is the nominal timebase
    # rate and can disagree with what the file actually contains.
    rate = s.get("avg_frame_rate") or s["r_frame_rate"]
    num, den = rate.split("/")
    fps = float(num) / float(den) if float(den) else 30.0
    return fps, float(d["format"]["duration"]), s["width"], s["height"]


def frame_bytes(clip):
    """Size of ONE decoded frame, measured by decoding one.

    Not computed from the stream's width and height. Phone clips carry a
    rotation matrix that ffmpeg applies on decode, so a 1920x1080 stream
    decodes to 1080x1920 and any height derived from the stream dimensions is
    wrong. That mistake sliced a 192x342 byte stream into 192x108 chunks and
    produced 11529 garbage bands from a 3641-frame clip — every one a
    horizontal strip of a real frame, which of course looked like the whole
    picture was moving. The abort gate caught it, but only after the diagnosis
    had gone off chasing lighting and colour.
    """
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", clip, "-vf", f"scale={WORK_W}:-2,format=gray",
         "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        capture_output=True, check=True).stdout
    if not out or len(out) % WORK_W:
        sys.exit(f"could not determine frame size (got {len(out)} bytes)")
    return len(out)


def stream_gray(clip):
    """Every frame as a small greyscale array, stacked. uint8 keeps a
    three-minute take comfortably in memory."""
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", clip,
         "-vf", f"scale={WORK_W}:-2,format=gray",
         "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE)
    assert proc.stdout is not None
    size = frame_bytes(clip)
    h = size // WORK_W
    frames = []
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        frames.append(np.frombuffer(buf, dtype=np.uint8).reshape(h, WORK_W))
    proc.stdout.close()
    proc.wait()
    return np.array(frames)


def build_signal(frames):
    """Signal = how much of the moving region is covered by the lid, per frame.

    Returns (signal, roi_box, variance_ratio). The ratio is how much more
    variable the chosen pixels are than the frame as a whole — a locked-off
    shot with a real moving lid gives a large number; a shaky or empty shot
    gives something near 1, which is the tell that this won't work.

    COVERED AREA, not mean brightness of the high-variance pixels. That was the
    first attempt and it compressed exactly the measurements this script exists
    to make. Variance is highest for pixels the lid reaches only SOMETIMES —
    the deep ones a full blink sweeps through — while pixels near the top edge
    are covered by almost any movement and so barely vary at all. Selecting on
    variance therefore biases the region towards the part of the travel only a
    blink reaches, and partial squints all read alike. On synthetic video with
    travel known to be proportional to duration, it returned 8.7, 15.9, 17.0,
    8.6, 8.6 — not even monotonic.

    So variance is used only to LOCATE the moving region (a bounding box), and
    the measurement inside that box is a threshold count. Area is linear in lid
    position, which is the property the whole question needs.
    """
    f = frames.astype(np.float32)
    var = f.var(axis=0)
    flat = var.ravel()
    n_roi = max(16, int(flat.size * ROI_FRACTION))
    idx = np.argpartition(flat, -n_roi)[-n_roi:]
    mask = np.zeros(flat.size, dtype=bool)
    mask[idx] = True
    mask = mask.reshape(var.shape)

    # Bounding box of the moving region, padded so the top of the lid's travel
    # — the low-variance part that selection would otherwise discard — is
    # inside the measured area.
    rows, cols = np.where(mask)
    r0, r1 = rows.min(), rows.max() + 1
    c0, c1 = cols.min(), cols.max() + 1
    # Pad by the full detected height, not half. Half clipped the deep end of
    # the travel on the synthetic clip, so a full blink ran off the bottom of
    # the box and every long squint saturated at "100% of a blink".
    pad_r = max(2, r1 - r0)
    r0 = max(0, r0 - pad_r)
    r1 = min(f.shape[1], r1 + pad_r)
    box = f[:, r0:r1, c0:c1]

    # Threshold midway between the dark and bright ends of the box's own
    # distribution over the whole take, so lighting and gain don't need to be
    # known in advance.
    lo, hi = np.percentile(box, 5), np.percentile(box, 95)
    thr = (lo + hi) / 2.0
    sig = (box < thr).reshape(len(f), -1).mean(axis=1) * 100.0   # % covered
    ratio = float(var[mask].mean() / max(var.mean(), 1e-6))
    return sig, (r0, r1, c0, c1), ratio


def count_excursions(seg, baseline, noise):
    """Count how many times the signal departs from rest and comes back.

    Threshold is 4 sigma of the take's own quiet periods, not a fixed number —
    every clip has different lighting and gain.
    """
    thr = 4.0 * noise
    hot = np.abs(seg - baseline) > thr
    runs, prev = 0, False
    for v in hot:
        if v and not prev:
            runs += 1
        prev = v
    return runs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("clip")
    ap.add_argument("manifest")
    ap.add_argument("--json")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    man = json.load(open(args.manifest))
    ev = man["events"]
    fps, dur, W, H = probe(args.clip)
    print(f"clip: {W}x{H} @ {fps:.2f}fps, {dur:.1f}s   "
          f"manifest: {man['total_s']}s, {len(ev)} events")
    if dur < man["total_s"]:
        print(f"  ! clip is SHORTER than the sequence ({dur:.1f}s < "
              f"{man['total_s']}s) — the take is incomplete")

    frames = stream_gray(args.clip)
    sig, box, ratio = build_signal(frames)
    r0, r1, c0, c1 = box
    print(f"frames: {len(frames)}   moving region: rows {r0}-{r1}, "
          f"cols {c0}-{c1}   variance ratio: {ratio:.1f}x")
    if ratio < 3.0:
        print("\n  ABORT: the chosen pixels are barely more variable than the "
              "frame\n  as a whole. That means nothing is moving, or the whole "
              "frame is\n  (camera shake). Either way this signal is not the "
              "eyelid.")
        return 2

    # ── align: find the take's start by locating the first header burst ─────
    # The manifest's t=0 is when the script began, not when recording began, so
    # the offset between them is unknown and must be recovered from the video.
    baseline = float(np.median(sig))
    # Noise from frame-to-frame change, not from spread about the median. The
    # signal is a coverage percentage that sits at one of a few flat levels, so
    # its deviation about the median is near zero and a sigma derived from it
    # blows up — the first version reported displacements of 3,125,000 sigma.
    # Consecutive-frame differences measure actual sensor noise, and the floor
    # stops a perfectly clean synthetic clip from dividing by ~0.
    noise = max(float(np.median(np.abs(np.diff(sig)))) * 1.4826 / 1.414, 0.02)

    # Search the whole clip for the offset that best explains the k-blink
    # headers. Brute force over a coarse grid, then refine — cheaper to write
    # correctly than a cross-correlation, and this runs once.
    def score(offset):
        total = 0
        for e in ev:
            if e["kind"] != "header_start":
                continue
            end = next(x for x in ev if x["kind"] == "header_end"
                       and x["segment"] == e["segment"])
            a = int((e["t"] + offset) * fps)
            b = int((end["t"] + offset) * fps)
            if a < 0 or b >= len(sig) or b <= a:
                return -999
            if count_excursions(sig[a:b], baseline, noise) == e["blinks"]:
                total += 1
        return total

    best, best_off = -999, 0.0
    grid = np.arange(-2.0, max(2.0, dur - man["total_s"] + 2.0), 0.10)
    for off in grid:
        s = score(float(off))
        if s > best:
            best, best_off = s, float(off)

    n_headers = sum(1 for e in ev if e["kind"] == "header_start")
    print(f"alignment: offset {best_off:+.2f}s   "
          f"headers resolved {best}/{n_headers}")
    if best < n_headers:
        print("\n  ABORT: could not read every k-blink header out of the "
              "signal.\n  Alignment is the one thing that must not be guessed "
              "— an off-by-one\n  here silently mislabels every measurement "
              "below. Re-shoot with\n  brighter, steadier light on the eye.")
        return 2

    # ── calibrate: a full blink IS full lid travel ──────────────────────────
    # Reporting travel as a fraction of a blink makes the number independent of
    # zoom, framing and lighting, which is what makes it comparable between
    # takes — and directly answers "can a person see this", since a blink is
    # the largest movement the lids can make.
    peaks = []
    for e in ev:
        if e["kind"] != "header_start":
            continue
        end = next(x for x in ev if x["kind"] == "header_end"
                   and x["segment"] == e["segment"])
        a = int((e["t"] + best_off) * fps)
        b = int((end["t"] + best_off) * fps)
        if 0 <= a < b < len(sig):
            peaks.append(float(np.max(np.abs(sig[a:b] - baseline))))
    full_travel = float(np.median(peaks)) if peaks else 0.0
    if full_travel <= 4 * noise:
        print("\n  ABORT: a full blink barely moves this signal, so there is "
              "no scale\n  to measure a partial squint against.")
        return 2
    print(f"full-blink travel: {full_travel:.1f}% of the moving region "
          f"({len(peaks)} headers, noise {noise:.2f}%)")

    # ── measure: displacement during each held squint ───────────────────────
    rows = []
    for e in ev:
        if e["kind"] != "squint_end":
            continue
        # The hold begins right after the squint returns and runs HOLD_S. Skip
        # the first 0.3s so motor settling isn't averaged into a static pose.
        a = int((e["t"] + best_off + 0.3) * fps)
        b = int((e["t"] + best_off + 1.9) * fps)
        if b >= len(sig):
            continue
        d = abs(float(np.mean(sig[a:b])) - baseline)
        rows.append({
            "duration_ms": e["duration_ms"],
            "firmware": e["result"],
            "displacement": d / noise,              # confidence vs sensor noise
            "pct_of_blink": 100.0 * d / full_travel,  # the interpretable number
        })



    # CHECK 2 — the cross-validation that decides whether any of this is real.
    rest = [r["pct_of_blink"] for r in rows if r["firmware"] == "rest"]
    part = [r["pct_of_blink"] for r in rows if r["firmware"] == "squint"]
    verdict_ok = True
    if rest and part:
        mr, mp = float(np.mean(rest)), float(np.mean(part))
        print(f"CROSS-CHECK vs firmware ({len(rest)} rest, {len(part)} squint):")
        print(f"  trials the switch says returned to REST:  {mr:6.1f}% of a blink")
        print(f"  trials the switch says stopped PARTWAY:   {mp:6.1f}% of a blink")
        if mp < mr * 1.5:
            verdict_ok = False
            print("\n  FAILED. Trials the firmware says ended in different "
                  "positions\n  look the same to this metric, so it is not "
                  "measuring the lid.\n  Every number below is meaningless.")
        else:
            print("  PASSED — the metric separates the two known states.\n")
    else:
        print("CROSS-CHECK skipped: needs both `rest` and `squint` trials "
              "in the take.\n  (all trials came back the same; "
              "treat the numbers below as unverified)\n")
        verdict_ok = False

    # Only `squint` trials carry a lid displacement. A `rest` trial completed
    # the cycle and ended with the lids open, so averaging it in here would
    # report a smaller movement for durations that merely FAIL more often —
    # which is a different fact, already covered by the partial-rate column.
    print(f"{'dur':>6} {'n':>3} {'lid travel':>12} {'vs noise':>10} "
          f"{'stayed partial':>15}  {'visible?':>9}")
    summary = []
    for ms in man["durations_ms"]:
        all_t = [r for r in rows if r["duration_ms"] == ms]
        got = [r["pct_of_blink"] for r in all_t if r["firmware"] == "squint"]
        sig_n = [r["displacement"] for r in all_t if r["firmware"] == "squint"]
        if not all_t:
            continue
        rate = f"{len(got)}/{len(all_t)}"
        if not got:
            print(f"{ms:5d}m {0:3d} {'—':>12} {'—':>10} {rate:>15}  {'n/a':>9}")
            summary.append({"duration_ms": ms, "n": 0, "partial_rate": rate})
            continue
        m = float(np.mean(got))
        sn = float(np.mean(sig_n))
        # A movement under ~10% of a blink is unlikely to read as expression on
        # camera even when the sensor can resolve it — those are separate
        # questions and the two columns keep them apart.
        vis = "yes" if m > 20 else ("marginal" if m > 10 else "NO")
        if sn < 4:
            vis = "below noise"
        sn_txt = f"{sn:.0f}x" if sn < 1000 else ">1000x"
        print(f"{ms:5d}m {len(got):3d} {m:11.1f}% {sn_txt:>10} {rate:>15}  {vis:>9}")
        summary.append({"duration_ms": ms, "n": len(got), "partial_rate": rate,
                        "pct_of_blink": round(m, 1), "sigma": round(sn, 1),
                        "visible": vis})

    if args.json:
        json.dump({"clip": args.clip, "fps": fps, "offset_s": best_off,
                   "variance_ratio": ratio, "cross_check_passed": verdict_ok,
                   "per_duration": summary, "trials": rows},
                  open(args.json, "w"), indent=2)
        print(f"\nwrote {args.json}")
    return 0 if verdict_ok else 1


if __name__ == "__main__":
    sys.exit(main())
