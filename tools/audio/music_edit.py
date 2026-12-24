"""Heart of Virtue music editor: cuts one of the developer's own renders into a full-length track on its bar lines.
Ported from Metal Clash (tools/audio/music_edit.py). Renders of a valid edit are the same; this copy also refuses a
timeline with no bars, a network path in the edit file and an unreadable WAV header instead of crashing, and a
later item that starts at the very beginning of the source now plays instead of rendering silent.

  python tools/audio/music_edit.py analyze SOURCE [--bpm-range 140 175] [--beats 4]
        tempo, first downbeat, where the audio really ends, and a table of bars (level, nearest other bars).
        The default tempo range is Metal Clash's; give the range the prompt asked for (for example 70 110).
  python tools/audio/music_edit.py render EDIT.json --out OUT.wav [--source SOURCE]
        render the edit; writes OUT.wav and OUT.wav.edit.json (source hash, grid, bar map, seams, output hash)

EDIT.json (kept in data/music/edits/)
  {"name": "...", "source": {"file": "path or name", "sha256": "...", "bpm": 172.0, "beats_per_bar": 4,
                             "first_downbeat_s": 1.2195},
   "splice": {"lead_ms": 10, "crossfade_ms": 16},      cut this long before each bar line, equal-power crossfade
   "peak_dbfs": -1.0,                                   one gain for the whole file (no limiter)
   "timeline": [
     {"bars": [-1, 3]},                                 source bars [a, b); bar -1 is the pickup before bar 0
     {"bars": [35, 39], "fade_out": true, "lowpass_hz": [9000, 500]},   linear fade and a closing filter
     {"ending": {"hit_s": [80.745, 81.25], "tail_s": 4.0, "echo": {"beats": 0.75, "feedback": 0.45, "mix": 0.5}}}
   ]}
The ending is one hit taken from the source (seconds), placed on the next bar line and rung out with a
decaying reverb tail (and optional tempo echoes), so the track stops on a downbeat instead of mid-phrase.

Only numpy and the standard library; ffmpeg decodes anything that is not a 16-bit 48 kHz WAV. Same edit and source,
same bytes. It never plays audio. How-to: docs/audio/music-pipeline.md.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import wave

import numpy as np

RATE = 48000


class EditError(Exception):
    pass


# ---------------------------------------------------------------- audio in and out
def load_audio(path):
    """-> float64 array (n, 2) at RATE."""
    if not os.path.exists(path):
        raise EditError("no source file %s" % path)
    if path.lower().endswith(".wav"):
        try:
            with wave.open(path, "rb") as w:
                if w.getsampwidth() == 2 and w.getframerate() == RATE:
                    x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float64) / 32768.0
                    x = x.reshape(-1, w.getnchannels())
                    return np.repeat(x, 2, axis=1) if x.shape[1] == 1 else x[:, :2]
        except wave.Error:
            pass  # float or extensible WAV: the wave module cannot read it, ffmpeg can
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(RATE), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, "<f4").reshape(-1, 2).astype(np.float64)


def wav_bytes(x):
    pcm = np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2").tobytes()
    head = b"RIFF" + (36 + len(pcm)).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little")
    head += (1).to_bytes(2, "little") + (2).to_bytes(2, "little") + RATE.to_bytes(4, "little")
    head += (RATE * 4).to_bytes(4, "little") + (4).to_bytes(2, "little") + (16).to_bytes(2, "little")
    return head + b"data" + len(pcm).to_bytes(4, "little") + pcm


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- the bar grid
class Grid:
    def __init__(self, bpm, beats_per_bar, first_downbeat_s):
        self.bpm, self.beats = float(bpm), int(beats_per_bar)
        self.first = float(first_downbeat_s)
        self.bar_s = 60.0 * self.beats / self.bpm

    def src(self, bar):
        """Source sample of a bar line."""
        return int(round((self.first + bar * self.bar_s) * RATE))

    def out(self, bar):
        """Output sample of the edit's bar line number `bar` (the edit starts on a bar line)."""
        return int(round(bar * self.bar_s * RATE))


# ---------------------------------------------------------------- processing
def lowpass_sweep(seg, f0, f1, steps=12):
    """A low-pass that moves from f0 to f1 (Hz) over the segment: a blend of fixed filters, 12 dB per octave."""
    n = len(seg)
    freqs = np.fft.rfftfreq(n, 1.0 / RATE)
    spec = np.fft.rfft(seg, axis=0)
    cuts = np.geomspace(f0, f1, steps)
    stack = [np.fft.irfft(spec / (1.0 + (freqs / c) ** 2)[:, None], n=n, axis=0) for c in cuts]
    pos = np.linspace(0.0, steps - 1.0, n)
    lo = np.minimum(pos.astype(int), steps - 2)
    w = (pos - lo)[:, None]
    out = np.zeros_like(seg)
    for k in range(steps - 1):
        sel = lo == k
        out[sel] = stack[k][sel] * (1.0 - w[sel]) + stack[k + 1][sel] * w[sel]
    return out


def reverb_tail(hit, tail_s, seed=1):
    """The hit followed by a decaying stereo tail (the hit through exponentially decaying filtered noise)."""
    n = int(round(tail_s * RATE))
    rng = np.random.default_rng(seed)
    t = np.arange(n) / RATE
    ir = rng.standard_normal((n, 2)) * np.exp(-t * 6.908 / (tail_s * 0.8))[:, None]  # -60 dB at 80 % of the tail
    spec = np.fft.rfft(ir, axis=0)
    f = np.fft.rfftfreq(n, 1.0 / RATE)
    ir = np.fft.irfft(spec / (1.0 + (f / 3500.0) ** 2)[:, None] * (f > 60.0)[:, None], n=n, axis=0)
    m = len(hit) + n
    wet = np.stack([np.fft.irfft(np.fft.rfft(hit[:, c], m) * np.fft.rfft(ir[:, c], m), m) for c in (0, 1)], axis=1)
    wet *= 0.5 * np.sqrt((hit ** 2).sum()) / (np.sqrt((wet ** 2).sum()) + 1e-12)
    out = wet
    out[:len(hit)] += hit
    fade = int(0.05 * RATE)
    out[-fade:] *= np.linspace(1.0, 0.0, fade)[:, None]
    return out


def echoes(hit, delay_s, feedback, mix, count=6):
    d = int(round(delay_s * RATE))
    out = np.zeros((len(hit) + d * count, 2))
    out[:len(hit)] = hit
    for k in range(1, count + 1):
        out[d * k:d * k + len(hit)] += hit * mix * feedback ** (k - 1)
    return out


def _fades(n):
    ph = (np.arange(n) + 0.5) / n * np.pi / 2
    return np.sin(ph)[:, None], np.cos(ph)[:, None]


# ---------------------------------------------------------------- the edit
def check_edit(edit, src_len):
    """-> (grid, timeline) or raise EditError."""
    s = edit.get("source", {})
    for key in ("bpm", "beats_per_bar", "first_downbeat_s"):
        if key not in s:
            raise EditError("source.%s is missing" % key)
    grid = Grid(s["bpm"], s["beats_per_bar"], s["first_downbeat_s"])
    tl = edit.get("timeline", [])
    if not tl:
        raise EditError("empty timeline")
    if not any("bars" in item for item in tl):
        raise EditError("the timeline needs at least one bars item (an ending alone has nothing to end)")
    for i, item in enumerate(tl):
        if "ending" in item:
            if i != len(tl) - 1:
                raise EditError("timeline[%d]: the ending must be the last item" % i)
            a, b = item["ending"]["hit_s"]
            if not (0 <= a < b <= src_len / RATE):
                raise EditError("timeline[%d]: ending hit %s is outside the source" % (i, [a, b]))
            continue
        a, b = item.get("bars", [0, 0])
        if int(a) != a or int(b) != b or b <= a:
            raise EditError("timeline[%d]: bars %s must be whole numbers [a, b) with b > a" % (i, [a, b]))
        if grid.src(a) < 0 and not (i == 0 and grid.src(a + 1) > 0):
            raise EditError("timeline[%d]: bar %d starts before the source" % (i, a))
        if grid.src(b) > src_len:
            raise EditError("timeline[%d]: bar %d ends after the source" % (i, b))
    return grid, tl


def _merged(body):
    """Join neighbours that follow each other in the source and carry no effect: no seam is needed there."""
    out = []
    for it in body:
        plain = set(it) == {"bars"}
        if out and plain and set(out[-1]) == {"bars"} and out[-1]["bars"][1] == it["bars"][0]:
            out[-1] = {"bars": [out[-1]["bars"][0], it["bars"][1]]}
        else:
            out.append(dict(it))
    return out


def render(edit, src):
    """-> (float array (n, 2), record dict). Edit bar line k sits at output sample base + round(k * bar)."""
    grid, tl = check_edit(edit, len(src))
    sp = edit.get("splice", {})
    lead = int(round(float(sp.get("lead_ms", 10)) * RATE / 1000))
    xf = int(round(float(sp.get("crossfade_ms", 16)) * RATE / 1000))
    if lead < 0 or xf < 1:
        raise EditError("bad splice %s" % sp)
    body = _merged([it for it in tl if "bars" in it])
    total_bars = sum(it["bars"][1] - it["bars"][0] for it in body)
    ending = tl[-1].get("ending")
    base = min(0, grid.src(body[0]["bars"][0]))  # a pickup bar that starts before the source: start at source 0
    fin, fout = _fades(xf)
    pieces, bar_map, seams, at = [], [], [], 0
    for i, it in enumerate(body):
        a, b = it["bars"]
        first, last = i == 0, i == len(body) - 1
        o0 = max(0, base + grid.out(at)) if first else base + grid.out(at) - lead
        cut = not last or bool(ending)  # something follows: stop `lead` early and overlap by the crossfade
        o1 = base + grid.out(at + b - a) + (xf - lead if cut else 0)
        s0 = max(0, grid.src(a)) if first else grid.src(a) - lead
        seg = np.zeros((o1 - o0, 2))
        pad = max(0, -s0)  # a later item whose bar starts less than `lead` into the source: silence, then the source
        take = src[max(0, s0):max(0, s0 + len(seg))]
        seg[pad:pad + len(take)] = take
        if "lowpass_hz" in it:
            seg = lowpass_sweep(seg, float(it["lowpass_hz"][0]), float(it["lowpass_hz"][1]))
        if it.get("gain_db"):
            seg *= 10.0 ** (float(it["gain_db"]) / 20.0)
        if it.get("fade_out"):
            seg *= np.linspace(1.0, 0.0, len(seg))[:, None]
        if not first:
            seg[:xf] *= fin
            prev = body[i - 1]["bars"][1]
            seams.append({"at_bar": at, "at_s": round((base + grid.out(at)) / RATE, 3), "from_bar": prev - 1,
                          "to_bar": a, "as_composed": prev == a})
        if cut:
            seg[-xf:] *= fout
        pieces.append((o0, seg))
        bar_map.extend(range(a, b))
        at += b - a
    if ending:
        h0, h1 = (int(round(v * RATE)) for v in ending["hit_s"])
        hit = src[max(0, h0 - lead):h1].copy()
        fo = max(1, min(len(hit) // 4, int(0.02 * RATE)))
        hit[-fo:] *= np.linspace(1.0, 0.0, fo)[:, None]
        if "echo" in ending:
            e = ending["echo"]
            hit = echoes(hit, float(e["beats"]) * 60.0 / grid.bpm, float(e["feedback"]), float(e["mix"]))
        tail = reverb_tail(hit, float(ending["tail_s"]))
        tail[:xf] *= fin
        pieces.append((base + grid.out(total_bars) - lead, tail))
    out = np.zeros((max(o + len(seg) for o, seg in pieces), 2))
    for o, seg in pieces:
        out[o:o + len(seg)] += seg
    peak = float(np.abs(out).max())
    gain = 10.0 ** (float(edit.get("peak_dbfs", -1.0)) / 20.0) / peak if peak > 0 else 1.0
    out *= gain
    if ending:  # drop the inaudible end of the tail
        loud = np.nonzero(np.abs(out).max(axis=1) > 10 ** (-66 / 20))[0]
        out = out[:min(len(out), loud[-1] + int(0.1 * RATE))]
        fo = int(0.05 * RATE)
        out[-fo:] *= np.linspace(1.0, 0.0, fo)[:, None]
    first_line = 0 if base + grid.out(0) >= 0 else 1
    rec = {"name": edit.get("name", ""), "bpm": grid.bpm, "beats_per_bar": grid.beats, "bar_s": round(grid.bar_s, 6),
           "first_bar_line": {"edit_bar": first_line, "at_s": round((base + grid.out(first_line)) / RATE, 6)},
           "bars": total_bars, "body_s": round((base + grid.out(total_bars)) / RATE, 3),
           "length_s": round(len(out) / RATE, 3), "gain_db": round(20 * np.log10(gain), 3),
           "splice": {"lead_ms": lead * 1000.0 / RATE, "crossfade_ms": xf * 1000.0 / RATE},
           "source_bars": bar_map, "seams": seams, "timeline": tl}
    return out, rec


# ---------------------------------------------------------------- analysis
def _stft(mono, n=2048, hop=480):
    nf = 1 + (len(mono) - n) // hop
    idx = np.arange(n)[None, :] + hop * np.arange(nf)[:, None]
    spec = np.abs(np.fft.rfft(mono[idx] * np.hanning(n), axis=1))
    return spec, (np.arange(nf) * hop + n / 2) / RATE, np.fft.rfftfreq(n, 1.0 / RATE)


def _flux(spec, freqs, lo, hi):
    lg = np.log1p(100 * spec[:, (freqs >= lo) & (freqs < hi)])
    return np.concatenate([[0.0], np.maximum(np.diff(lg, axis=0), 0).sum(axis=1)])


def find_tempo(spec, t, freqs, lo_bpm, hi_bpm):
    """-> (bpm, beat phase in s): the beat comb that collects the most onset strength."""
    e = _flux(spec, freqs, 30, 16000)
    e = e / e.mean()
    best = (-1.0, 0.0, 0.0)
    for step, span in ((0.1, None), (0.005, 0.15)):
        cands = np.arange(lo_bpm, hi_bpm + 1e-9, step) if span is None else np.arange(
            best[1] - span, best[1] + span, step)
        for bpm in cands:
            per = 60.0 / bpm
            for ph in np.arange(0.0, per, 0.004 if span is None else 0.001):
                sc = np.interp(np.arange(ph, t[-1], per), t, e).mean()
                if sc > best[0]:
                    best = (sc, float(bpm), float(ph))
    return best[1], best[2]


def find_downbeat(spec, t, freqs, bpm, phase, beats):
    """-> beat offset (0..beats-1) of the bar line: where section changes line up, kick strength breaking ties."""
    per = 60.0 / bpm
    nb = int((t[-1] - phase) / per)
    power = spec ** 2
    edges = np.geomspace(30, 16000, 10)
    feat = np.array([[10 * np.log10(power[(t >= phase + b * per) & (t < phase + (b + 1) * per)][
        :, (freqs >= lo) & (freqs < hi)].sum(axis=1).mean() + 1e-6) for lo, hi in zip(edges, edges[1:])]
        for b in range(nb)])
    w = 2 * beats
    score = np.zeros(beats)
    for b in range(w, nb - w):
        score[b % beats] += np.abs(feat[b:b + w].mean(0) - feat[b - w:b].mean(0)).sum() ** 2
    kick = _flux(spec, freqs, 40, 110)
    kb = np.interp(phase + np.arange(nb) * per, t, kick / kick.mean())
    score = score / score.max() + 0.25 * np.array([kb[k::beats].mean() for k in range(beats)]) / kb.mean()
    return int(np.argmax(score))


def bar_similarity(spec, t, freqs, grid, nbar):
    """-> (nbar, nbar) matrix, 1.0 = the same bar: the rhythm and spectrum of each bar in 16 steps of 12 bands."""
    power = spec ** 2
    edges = np.geomspace(40, 12000, 13)
    rows = []
    for k in range(nbar):
        sl = []
        for step in range(16):
            a = grid.first + (k + step / 16.0) * grid.bar_s
            sel = (t >= a) & (t < a + grid.bar_s / 16)
            sl.append([np.log10(power[sel][:, (freqs >= lo) & (freqs < hi)].sum(axis=1).mean() + 1e-3)
                       for lo, hi in zip(edges, edges[1:])])
        rows.append(np.array(sl).ravel())
    b = np.array(rows)
    b = b - b.mean(axis=1, keepdims=True)
    b /= np.linalg.norm(b, axis=1, keepdims=True) + 1e-9
    return b @ b.T


def seam_evidence(sim, x, y):
    """How well the source backs the jump from bar x to bar y, 0 to 1: the best bar j that sounds like x and whose
    own next bar sounds like y (1.0 when y follows x in the source). -> (score, j)"""
    n = len(sim)
    if not (0 <= x < n and 0 <= y < n):
        return 0.0, -1
    best = max(((min(sim[x, j], sim[y, j + 1]), j) for j in range(n - 1)), key=lambda v: v[0])
    return float(best[0]), int(best[1])


def source_similarity(x, grid):
    mono = x.mean(axis=1)
    spec, t, freqs = _stft(mono)
    env = np.sqrt(np.convolve(mono ** 2, np.ones(240) / 240, "same"))
    end_s = np.nonzero(env > env.max() * 10 ** (-45 / 20))[0][-1] / RATE
    return bar_similarity(spec, t, freqs, grid, int((end_s - grid.first) / grid.bar_s))


def analyze(path, lo_bpm, hi_bpm, beats=4):
    x = load_audio(path)
    mono = x.mean(axis=1)
    spec, t, freqs = _stft(mono)
    bpm, phase = find_tempo(spec, t, freqs, lo_bpm, hi_bpm)
    off = find_downbeat(spec, t, freqs, bpm, phase, beats)
    grid = Grid(bpm, beats, phase + off * 60.0 / bpm)
    env = np.sqrt(np.convolve(mono ** 2, np.ones(240) / 240, "same"))
    loud = np.nonzero(env > env.max() * 10 ** (-45 / 20))[0]
    end_s = loud[-1] / RATE
    nbar = int((end_s - grid.first) / grid.bar_s)
    sim = bar_similarity(spec, t, freqs, grid, nbar)
    levels = [20 * np.log10(np.sqrt((mono[grid.src(k):grid.src(k + 1)] ** 2).mean()) + 1e-9)
              for k in range(nbar)]
    return {"file": path, "sha256": sha256_file(path), "length_s": round(len(mono) / RATE, 3),
            "audio_ends_s": round(end_s, 3), "bpm": round(bpm, 3), "beats_per_bar": beats,
            "first_downbeat_s": round(grid.first, 4), "bar_s": round(grid.bar_s, 5), "whole_bars": nbar,
            "bars": [{"bar": k, "at_s": round(grid.first + k * grid.bar_s, 2), "level_db": round(levels[k], 1),
                      "nearest": [[int(j), round(float(sim[k, j]), 2)] for j in np.argsort(-sim[k]) if j != k][:3]}
                     for k in range(nbar)]}


# ---------------------------------------------------------------- command line
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze")
    a.add_argument("source")
    a.add_argument("--bpm-range", nargs=2, type=float, default=[140.0, 175.0])
    a.add_argument("--beats", type=int, default=4)
    r = sub.add_parser("render")
    r.add_argument("edit")
    r.add_argument("--out", required=True)
    r.add_argument("--source", help="the source audio, when the edit's source.file is not a path that exists")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "analyze":
            res = analyze(args.source, args.bpm_range[0], args.bpm_range[1], args.beats)
            bars = res.pop("bars")
            print(json.dumps(res, indent=1))
            for row in bars:
                print("bar %3d  %7.2f s  %6.1f dB  nearest %s" % (
                    row["bar"], row["at_s"], row["level_db"], " ".join("%d:%.2f" % (j, s) for j, s in row["nearest"])))
            return 0
        with open(args.edit, encoding="utf-8") as f:
            edit = json.load(f)
        path = args.source or edit["source"]["file"]
        if not args.source and str(path).startswith(("\\\\", "//")):
            raise EditError("the edit names a network or device path as its source; pass the file with --source")
        digest = sha256_file(path) if os.path.exists(path) else None
        if edit["source"].get("sha256") and digest != edit["source"]["sha256"]:
            raise EditError("source %s does not match the edit's sha256" % path)
        src = load_audio(path)
        out, rec = render(edit, src)
        sim = source_similarity(src, Grid(rec["bpm"], rec["beats_per_bar"], edit["source"]["first_downbeat_s"]))
        for seam in rec["seams"]:
            score, j = seam_evidence(sim, seam["from_bar"], seam["to_bar"])
            seam["evidence"], seam["like_bar"] = round(score, 2), j
        data = wav_bytes(out)
        with open(args.out, "wb") as f:
            f.write(data)
        rec["source"] = {"file": os.path.basename(path), "sha256": digest}
        rec["sha256"] = hashlib.sha256(data).hexdigest()
        with open(args.out + ".edit.json", "w", encoding="utf-8", newline="\n") as f:
            json.dump(rec, f, indent=1)
        made = [s for s in rec["seams"] if not s["as_composed"]]
        print("%s: %d bars, %.1f s, %d seams (%d not as composed), gain %.2f dB" % (
            args.out, rec["bars"], rec["length_s"], len(rec["seams"]), len(made), rec["gain_db"]))
        for s in made:
            print("  %7.2f s  bar %d -> %d  evidence %.2f (like %d -> %d)" % (
                s["at_s"], s["from_bar"], s["to_bar"], s["evidence"], s["like_bar"], s["like_bar"] + 1))
        return 0
    except (EditError, KeyError, ValueError, OSError, subprocess.CalledProcessError) as e:
        print("music_edit: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
