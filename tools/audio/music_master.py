"""Heart of Virtue music mastering: an optional band cut, the loudness target and the true-peak check.
One gain for the whole file; no limiter, no compressor. Ported from Metal Clash (tools/audio/music_master.py).

  python tools/audio/music_master.py measure FILE [FILE ...]
        integrated loudness (ITU-R BS.1770-4 / EBU R128, gated) and true peak (4x oversampled) of each file
  python tools/audio/music_master.py master IN --out OUT.wav
        apply the band cut when data/music/targets.json has one, then set the level to `loudness_lufs`;
        refuses a result whose true peak is above `true_peak_dbtp` (there is no limiter: fix the render or the
        edit, or the developer changes the target). Writes OUT.wav and OUT.wav.master.json (the steps, the
        numbers before and after, both hashes).

Only numpy and the standard library (ffmpeg decodes anything that is not a 16-bit 48 kHz WAV). Every number comes
from data/music/targets.json. Same input, same bytes. How-to: docs/audio/music-pipeline.md.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import music_edit as me  # noqa: E402

RATE = me.RATE
ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
# ITU-R BS.1770-4, K-weighting at 48 kHz: a high shelf, then a high-pass (b, a)
K_SHELF = ([1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585])
K_HIGHPASS = ([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621])


class MasterError(Exception):
    pass


def targets(root=None):
    """-> {"loudness", "tolerance", "true_peak", "band", "band_cut"} from data/music/targets.json.
    `band` is None when the file has no band cut (Heart of Virtue's default): the cut step is then skipped."""
    path = os.path.join(root or ROOT, "data", "music", "targets.json")
    try:
        with open(path, encoding="utf-8") as f:
            t = json.load(f)
        tv = {"loudness": float(t["loudness_lufs"]), "tolerance": float(t["loudness_tolerance_lu"]),
              "true_peak": float(t["true_peak_dbtp"]), "band": None, "band_cut": 0.0}
        cut = t.get("band_cut")
        if cut:
            tv["band"] = (float(cut["lo_hz"]), float(cut["hi_hz"]))
            tv["band_cut"] = float(cut["cut_db"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise MasterError("cannot read the targets in %s: %s: %s" % (path, type(e).__name__, e))
    if tv["band"] and not (0 < tv["band"][0] < tv["band"][1] and tv["band_cut"] > 0):
        raise MasterError("band_cut in %s needs 0 < lo_hz < hi_hz and cut_db > 0" % path)
    return tv


def _response(b, a, freqs):
    z = np.exp(-2j * np.pi * freqs / RATE)
    return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)


def _filtered(x, gain_of):
    """x through a zero-latency linear filter given by its frequency response (whole-file FFT, zero padded)."""
    n = len(x)
    size = 1 << int(np.ceil(np.log2(n + RATE)))
    freqs = np.fft.rfftfreq(size, 1.0 / RATE)
    h = gain_of(freqs)
    return np.stack([np.fft.irfft(np.fft.rfft(x[:, c], size) * h, size)[:n] for c in range(x.shape[1])], axis=1)


def k_weighted(x):
    return _filtered(x, lambda f: _response(*K_SHELF, f) * _response(*K_HIGHPASS, f))


def integrated_lufs(x):
    """Gated integrated loudness of a stereo file (BS.1770-4: 400 ms blocks, 75 % overlap, gates at -70 LUFS and
    -10 LU)."""
    y = k_weighted(x)
    block, hop = int(0.4 * RATE), int(0.1 * RATE)
    if len(y) < block:
        raise MasterError("shorter than one 400 ms block")
    csum = np.concatenate([[0.0], np.cumsum((y ** 2).sum(axis=1))])
    starts = np.arange(0, len(y) - block + 1, hop)
    z = (csum[starts + block] - csum[starts]) / block
    lk = -0.691 + 10 * np.log10(z + 1e-12)
    z = z[lk > -70.0]
    if len(z) == 0:
        return -70.0
    rel = -0.691 + 10 * np.log10(z.mean()) - 10.0
    z = z[-0.691 + 10 * np.log10(z) > rel]
    return float(-0.691 + 10 * np.log10(z.mean()))


def true_peak_db(x, factor=4, chunk=1 << 16, pad=1 << 10):
    """Highest level between the samples too: the peak of the file oversampled `factor` times (dBTP)."""
    peak = float(np.abs(x).max())
    for c in range(x.shape[1]):
        col = np.concatenate([np.zeros(pad), x[:, c], np.zeros(pad)])
        for a in range(0, len(x), chunk):
            seg = col[a:a + chunk + 2 * pad]
            n = len(seg)
            spec = np.fft.rfft(seg)  # rectangular; the padding absorbs the edges
            up = np.fft.irfft(spec, n * factor) * factor
            peak = max(peak, float(np.abs(up[pad * factor:(n - pad) * factor]).max()))
    return 20 * np.log10(peak + 1e-12)


def band_cut(x, lo, hi, cut_db, edge_octaves=1.0 / 3.0):
    """`cut_db` less across lo..hi Hz; the cut fades in and out over a third of an octave outside the band."""
    def gain(f):
        pos = np.log2(np.maximum(f, 1.0))
        a, b = np.log2(lo), np.log2(hi)
        rise = np.clip((pos - (a - edge_octaves)) / edge_octaves, 0.0, 1.0)
        fall = np.clip(((b + edge_octaves) - pos) / edge_octaves, 0.0, 1.0)
        depth = 0.5 - 0.5 * np.cos(np.pi * np.minimum(rise, fall))
        return 10.0 ** (-cut_db * depth / 20.0)
    return _filtered(x, gain)


def band_level_db(x, lo, hi):
    spec = np.abs(np.fft.rfft(x.mean(axis=1))) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / RATE)
    return float(10 * np.log10(spec[(f >= lo) & (f < hi)].sum() + 1e-12))


def master(x, tv):
    """-> (mastered float array, report). Raises MasterError when the target level would break the true-peak cap."""
    x_lufs = integrated_lufs(x)
    before = {"lufs": round(x_lufs, 2), "true_peak_dbtp": round(true_peak_db(x), 2)}
    steps, y = [], x
    if tv.get("band"):
        y = band_cut(x, tv["band"][0], tv["band"][1], tv["band_cut"])
        steps.append("band cut: %g dB across %g to %g Hz (edges a third of an octave)" % (
            tv["band_cut"], tv["band"][0], tv["band"][1]))
    cut_lufs = integrated_lufs(y) if tv.get("band") else x_lufs
    gain_db = tv["loudness"] - cut_lufs
    y = y * 10.0 ** (gain_db / 20.0)
    y = np.round(y * 32767.0) / 32767.0  # what the 16-bit file will hold
    after = {"lufs": round(integrated_lufs(y), 2), "true_peak_dbtp": round(true_peak_db(y), 2)}
    if after["true_peak_dbtp"] > tv["true_peak"]:
        raise MasterError("true peak %.2f dBTP at %.1f LUFS is above the cap %.1f dBTP (no limiter is built)" % (
            after["true_peak_dbtp"], after["lufs"], tv["true_peak"]))
    if abs(after["lufs"] - tv["loudness"]) > tv["tolerance"]:
        raise MasterError("loudness %.2f LUFS misses the target %.1f" % (after["lufs"], tv["loudness"]))
    steps.append("gain %+.2f dB to %g LUFS integrated (one gain, no limiter)" % (gain_db, tv["loudness"]))
    used = {"lufs": tv["loudness"], "tolerance_lu": tv["tolerance"], "true_peak_dbtp": tv["true_peak"],
            "band_cut": None}
    if tv.get("band"):
        used["band_cut"] = {"lo_hz": tv["band"][0], "hi_hz": tv["band"][1], "cut_db": tv["band_cut"]}
    return y, {"before": before, "after": after, "gain_db": round(gain_db, 3), "steps": steps, "targets": used}


def measure(path):
    """-> {"lufs", "true_peak_dbtp", "length_s"} of any audio file ffmpeg can read."""
    x = me.load_audio(path)
    return {"lufs": round(integrated_lufs(x), 2), "true_peak_dbtp": round(true_peak_db(x), 2),
            "length_s": round(len(x) / RATE, 1)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("measure")
    m.add_argument("files", nargs="+")
    r = sub.add_parser("master")
    r.add_argument("file")
    r.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "measure":
            for path in args.files:
                got = measure(path)
                print("%s: %.2f LUFS integrated, true peak %.2f dBTP, %.1f s" % (
                    path, got["lufs"], got["true_peak_dbtp"], got["length_s"]))
            return 0
        if os.path.abspath(args.out) == os.path.abspath(args.file):
            raise MasterError("--out is the input file: a master never overwrites its source")
        y, rep = master(me.load_audio(args.file), targets())
        data = me.wav_bytes(y)
        with open(args.out, "wb") as f:
            f.write(data)
        rep["source"] = {"file": os.path.basename(args.file), "sha256": me.sha256_file(args.file)}
        rep["sha256"] = hashlib.sha256(data).hexdigest()
        with open(args.out + ".master.json", "w", encoding="utf-8", newline="\n") as f:
            json.dump(rep, f, indent=1)
        print("%s: %.2f -> %.2f LUFS, true peak %.2f -> %.2f dBTP, gain %+.2f dB" % (
            args.out, rep["before"]["lufs"], rep["after"]["lufs"], rep["before"]["true_peak_dbtp"],
            rep["after"]["true_peak_dbtp"], rep["gain_db"]))
        return 0
    except (MasterError, me.EditError, OSError, wave.Error, subprocess.CalledProcessError) as e:
        print("music_master: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
