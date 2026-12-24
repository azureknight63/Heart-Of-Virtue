"""DSP building blocks of the SFX renderer (docs/audio/sfx-pipeline.md). numpy + standard library only.

Ported from the Metal Clash pipeline (same developer). Everything here is a pure function of its arguments: the same
inputs on the same machine give the same samples, bit for bit. Signals are float64 numpy arrays in -1..1 at RATE Hz.

Rates. Metal Clash renders at 32 kHz (the SNES rate); Heart of Virtue's sound effects are 44.1 kHz, so RATE is 44100
here and everything that was a sample count at 32 kHz is now derived from a time: the echo's 16 ms delay step
(ECHO_STEP samples), and the crackle layer's hit lengths. The optional SNES pass still does its BRR round trip at its
own storage rate ("src_rate", default SNES_RATE = 32000) and resamples back to RATE.

Layer schema (one entry of a cue's "layers"; times in s, pitches in Hz, gains in dB):
  type      "tone" | "noise" | "partials" | "crackle" | "sample" | "moss" (a stored clip, like "sample")
  start     s from the cue's start (default 0)          dur   s (a sample layer defaults to the clip length)
  gain_db   dB (default 0)
  tone:     wave "sine"|"square"|"saw"|"tri", duty 0..1 (square), f0, f1 Hz, curve (sweep shaping exponent, 1 = log
            linear), vib [rate_hz, depth_semi, depth_semi_end], steps [[time_s, semitones], ...] (pitch stairs, each
            step reached with a 5 ms glide), gate [on_s, off_s] (repeats the tone on/off), seq [[f_hz, dur_s], ...]
            (a repeating note pattern, f 0 = a rest; overrides f0/f1: the red class's two-tone repeat is one)
  noise:    noise "white" | "lfsr", lfsr_rate Hz
  partials: f0, ratios [..], decays [..] s (inharmonic struck-metal modes)
  crackle:  density hits per second
  sample, moss: ref (record id in data/sfx/sources.json), trim [start_s, end_s], pitch (speed ratio, 1 = unchanged)
  any:      filter {type lp|bp|hp, f0, f1, q, track (follow the pitch scale)}, am [rate_hz, depth, phase_rad (optional)],
            drive (tanh),
            crush bits, env {a, d, s, r} (ADSR) or {decay, a} (exponential)
"""
import math

import numpy as np

RATE = 44100  # data/sfx/config.json "format.rate" must say the same (the renderer checks)
SNES_RATE = 32000  # default storage rate of the SNES pass
ECHO_STEP_MS = 16.0  # the S-DSP echo delay moves in 16 ms steps (512 samples at 32 kHz)
ECHO_STEP = int(round(ECHO_STEP_MS / 1000.0 * RATE))
GLIDE_S = 0.005  # pitch-step glide


def db(x):
    return 10.0 ** (x / 20.0)


# ---------- envelopes, oscillators, noise ----------

def env_curve(n, env):
    t = np.arange(n) / RATE
    if "decay" in env:
        a = env.get("a", 0.002)
        out = np.exp(-np.maximum(t - a, 0.0) / env["decay"])
        return out * np.minimum(t / max(a, 1e-4), 1.0)
    a, d, s, r = env.get("a", 0.005), env.get("d", 0.05), env.get("s", 0.7), env.get("r", 0.1)
    dur = n / RATE
    out = np.full(n, float(s))
    rel_start = max(dur - r, a + d)
    m = t < a
    out[m] = t[m] / max(a, 1e-4)
    m = (t >= a) & (t < a + d)
    out[m] = 1.0 - (1.0 - s) * (t[m] - a) / max(d, 1e-4)
    m = t >= rel_start
    out[m] = s * np.maximum(0.0, 1.0 - (t[m] - rel_start) / max(r, 1e-4))
    return out


def sweep(n, f0, f1, curve=1.0):
    """Frequency per sample, interpolated in log-frequency with a shaping exponent."""
    x = np.linspace(0.0, 1.0, n) ** curve
    return np.exp(np.log(f0) + (np.log(f1) - np.log(f0)) * x)


def osc(freq, wave_kind, duty=0.5):
    ph = np.cumsum(freq / RATE) % 1.0
    if wave_kind == "sine":
        return np.sin(2 * np.pi * ph)
    if wave_kind == "square":
        return np.where(ph < duty, 1.0, -1.0)
    if wave_kind == "saw":
        return 2.0 * ph - 1.0
    if wave_kind == "tri":
        return 1.0 - 4.0 * np.abs(ph - 0.5)
    raise ValueError("unknown wave %r" % wave_kind)


def lfsr_noise(n, rng, rate_hz=8000):
    """15-bit LFSR noise held at rate_hz (the S-DSP noise is an LFSR clocked at a set rate)."""
    if not rate_hz > 0:
        raise ValueError("lfsr_rate must be above 0 Hz, got %r" % (rate_hz,))
    reg = int(rng.integers(1, 0x7FFF))
    # the step each sample belongs to: a whole-sample hold would clock 8000 Hz at 8820 Hz (44100 / 5)
    step_of = np.floor(np.arange(n) * (min(float(rate_hz), RATE) / RATE)).astype(np.int64)
    steps = int(step_of[-1]) + 1 if n else 0
    vals = np.empty(steps)
    for i in range(steps):
        bit = (reg ^ (reg >> 1)) & 1
        reg = (reg >> 1) | (bit << 14)
        vals[i] = 1.0 if reg & 1 else -1.0
    return vals[step_of]


def svf(x, kind, f0, f1, q):
    """TPT state-variable filter with a log sweep of the cutoff (coefficients updated every 16 samples)."""
    n = len(x)
    fc = np.clip(sweep(n, f0, f1 if f1 else f0), 20.0, RATE * 0.45)
    k = 1.0 / max(q, 0.05)
    out = [0.0] * n
    ic1 = ic2 = 0.0
    a1 = a2 = a3 = 0.0
    fcl = fc.tolist()
    xs = x.tolist()
    mode = {"lp": 0, "bp": 1, "hp": 2}[kind]
    for i in range(n):
        if i % 16 == 0:
            g = math.tan(math.pi * fcl[i] / RATE)
            a1 = 1.0 / (1.0 + g * (g + k))
            a2 = g * a1
            a3 = g * a2
        v3 = xs[i] - ic2
        v1 = a1 * ic1 + a2 * v3
        v2 = ic2 + a2 * ic1 + a3 * v3
        ic1 = 2.0 * v1 - ic1
        ic2 = 2.0 * v2 - ic2
        out[i] = v2 if mode == 0 else (v1 if mode == 1 else xs[i] - k * v1 - v2)
    return np.array(out)


def one_pole_lp(x, fc):
    """Gentle 12 dB/oct low-pass (two one-pole stages), used for the derived _far versions."""
    a = math.exp(-2.0 * math.pi * fc / RATE)
    y = x
    for _ in range(2):
        out = [0.0] * len(y)
        s = 0.0
        for i, v in enumerate(y.tolist()):
            s = (1.0 - a) * v + a * s
            out[i] = s
        y = np.array(out)
    return y


# ---------- layers ----------

def _seq(L, n, pitch):
    """A repeating note pattern -> (frequency per sample, on/off mask)."""
    cycle = sum(d for _f, d in L["seq"])
    t = (np.arange(n) / RATE) % cycle
    f = np.full(n, 1.0)
    on = np.zeros(n)
    at = 0.0
    for fr, d in L["seq"]:
        m = (t >= at) & (t < at + d)
        if fr > 0:
            f[m] = fr * pitch
            on[m] = 1.0
        at += d
    return f, on


def _tone_freq(L, n, pitch):
    f = sweep(n, L["f0"] * pitch, L.get("f1", L["f0"]) * pitch, L.get("curve", 1.0))
    if "steps" in L:
        t = np.arange(n) / RATE
        semis = np.zeros(n)
        prev = 0.0
        for at, semi in L["steps"]:
            ramp = np.clip((t - at) / GLIDE_S, 0.0, 1.0)
            semis += (semi - prev) * ramp
            prev = semi
        f = f * 2.0 ** (semis / 12.0)
    if "vib" in L:
        rate_hz, d0 = L["vib"][0], L["vib"][1]
        d1 = L["vib"][2] if len(L["vib"]) > 2 else d0
        depth = np.linspace(d0, d1, n)
        f = f * 2.0 ** (depth * np.sin(2 * np.pi * rate_hz * np.arange(n) / RATE) / 12.0)
    return f


def render_layer(L, rng, pitch, tscale, sample_audio=None):
    """One layer -> (start sample, signal). sample_audio: the decoded clip for a "sample" layer (already gated)."""
    kind = L["type"]
    if kind in ("sample", "moss"):
        clip = sample_audio
        trim0 = int(L.get("trim", [0.0, None])[0] * RATE)
        trim1 = L.get("trim", [0.0, None])[1]
        clip = clip[trim0: (int(trim1 * RATE) if trim1 else None)]
        if L.get("pitch", 1.0) * pitch != 1.0:  # varispeed by linear interpolation
            ratio = L.get("pitch", 1.0) * pitch
            pos = np.arange(0, len(clip) - 1, ratio)
            clip = np.interp(pos, np.arange(len(clip)), clip)
        if "dur" in L:
            clip = clip[: int(L["dur"] * tscale * RATE)]
        sig = np.array(clip, dtype=float)
        n = len(sig)
    else:
        n = max(1, int(L["dur"] * tscale * RATE))
        if kind == "tone" and "seq" in L:
            f, on = _seq(L, n, pitch)
            ramp = max(1, int(0.002 * RATE))  # 2 ms edges so the note pattern does not click
            on = np.convolve(on, np.ones(ramp) / ramp, mode="full")[:n]
            sig = osc(f, L.get("wave", "sine"), L.get("duty", 0.5)) * on
        elif kind == "tone":
            sig = osc(_tone_freq(L, n, pitch), L.get("wave", "sine"), L.get("duty", 0.5))
            if "gate" in L:
                on_s, off_s = L["gate"]
                ph = (np.arange(n) / RATE) % (on_s + off_s)
                sig = sig * (ph < on_s)
        elif kind == "noise":
            if L.get("noise") == "lfsr":
                sig = lfsr_noise(n, rng, L.get("lfsr_rate", 8000))
            else:
                sig = rng.uniform(-1.0, 1.0, n)
        elif kind == "partials":
            t = np.arange(n) / RATE
            sig = np.zeros(n)
            f0 = L["f0"] * pitch
            for r, dk in zip(L["ratios"], L["decays"]):
                jitter = 1.0 + rng.uniform(-0.01, 0.01)
                sig += np.sin(2 * np.pi * f0 * r * jitter * t + rng.uniform(0, 6.28)) * np.exp(-t / (dk * tscale))
            sig /= len(L["ratios"])
        elif kind == "crackle":
            sig = np.zeros(n)
            hits = rng.poisson(L["density"] * n / RATE)
            for p in rng.integers(0, n, hits):
                ln = max(2, int(int(rng.integers(20, 120)) * RATE / 32000))  # 0.6 to 3.7 ms at any rate
                seg = rng.uniform(-1.0, 1.0, ln) * np.exp(-np.arange(ln) / (ln / 4))
                sig[p:p + ln] += seg[: n - p] * rng.uniform(0.4, 1.0)
        else:
            raise ValueError("unknown layer type %r" % kind)
    if "filter" in L:
        F = L["filter"]
        tr = pitch if F.get("track") else 1.0
        sig = svf(sig, F["type"], F["f0"] * tr, F.get("f1", F["f0"]) * tr, F.get("q", 0.7))
    if "am" in L:
        rate_hz, depth = L["am"][0], L["am"][1]
        phase = L["am"][2] if len(L["am"]) > 2 else 0.0
        sig = sig * (1.0 - depth * (0.5 + 0.5 * np.sin(2 * np.pi * rate_hz * np.arange(n) / RATE + phase)))
    if "drive" in L:
        sig = np.tanh(sig * L["drive"]) / math.tanh(L["drive"])
    if "crush" in L:
        steps = 2 ** (L["crush"] - 1)
        sig = np.round(sig * steps) / steps
    if kind not in ("sample", "moss") or "env" in L:
        env = L.get("env", {"decay": L.get("dur", n / RATE) / 3})
        if "decay" in env:
            env = dict(env, decay=env["decay"] * tscale)
        sig = sig * env_curve(n, env)
    return int(round(L.get("start", 0.0) * tscale * RATE)), sig * db(L.get("gain_db", 0.0))


def mix_layers(parts):
    n = max(s + len(x) for s, x in parts)
    out = np.zeros(n)
    for s, x in parts:
        out[s:s + len(x)] += x
    return out


# ---------- SNES pass ----------

def gauss_resample(x, ratio):
    """Resample by ratio (out/in) with 4-point interpolation using gaussian-shaped weights. The S-DSP uses a 512-entry
    gaussian table; at an integer position its weights are about [0.18, 0.64, 0.18], which this smooth kernel
    (sigma 0.63 samples) matches. An approximation, not a hardware copy."""
    n_out = int(len(x) * ratio)
    pos = np.arange(n_out) / ratio
    i = np.floor(pos).astype(np.int64)
    fr = pos - i
    xp = np.concatenate([np.zeros(2), x, np.zeros(3)])
    acc = np.zeros(n_out)
    wsum = np.zeros(n_out)
    for k in (-1, 0, 1, 2):
        w = np.exp(-((k - fr) ** 2) / (2 * 0.63 ** 2))
        acc += w * xp[i + k + 2]
        wsum += w
    return acc / wsum


BRR_FILTERS = [(0.0, 0.0), (15 / 16, 0.0), (61 / 32, -15 / 16), (115 / 64, -13 / 16)]


def brr_roundtrip(x):
    """Encode to BRR (9-byte blocks of 16 four-bit samples, shift 0-12, filters 0-3) and decode: the best (filter,
    shift) per block by brute force on 15-bit integer samples. Simplified: no clamp quirks."""
    s = np.clip(np.round(x * 16383), -16384, 16383).astype(np.int64)
    s = np.concatenate([s, np.zeros((-len(s)) % 16, dtype=np.int64)])
    out = np.zeros(len(s))
    c1 = np.repeat([f[0] for f in BRR_FILTERS], 13)
    c2 = np.repeat([f[1] for f in BRR_FILTERS], 13)
    step = np.tile(2.0 ** np.arange(13), 4)
    p1 = p2 = 0.0
    for b in range(0, len(s), 16):
        blk = s[b:b + 16].astype(float)
        q1 = np.full(52, p1)
        q2 = np.full(52, p2)
        err = np.zeros(52)
        dec = np.zeros((16, 52))
        for j, v in enumerate(blk):
            pred = c1 * q1 + c2 * q2
            nib = np.clip(np.round((v - pred) / step), -8, 7)
            y = np.clip(pred + nib * step, -16384, 16383)
            err += (y - v) ** 2
            dec[j] = y
            q2, q1 = q1, y
        if b == 0:
            err[13:] = np.inf  # the first block must use filter 0
        k = int(np.argmin(err))
        out[b:b + 16] = dec[:, k]
        p1, p2 = dec[15, k], dec[14, k]
    return out[: len(x)] / 16383.0


ECHO_FIR = (0.5, 0.25, 0.125, 0.0625, 0.0, 0.0, 0.0, 0.0)  # a gentle low-pass on the echo, like a typical S-DSP setup


def sdsp_echo(x, delay_steps=3, feedback=0.35, mix=0.25, fir=ECHO_FIR, tail_steps=4):
    """Echo like the S-DSP: delay in 16 ms steps (ECHO_STEP samples), an 8-tap FIR on the delayed signal, feedback
    into the buffer. Adds tail_steps x the delay of tail for the repeats to ring out. The FIR taps are per sample, so
    at 44.1 kHz its low-pass corner sits higher than on the 32 kHz hardware."""
    d = max(1, int(delay_steps)) * ECHO_STEP
    y = np.concatenate([x, np.zeros(d * tail_steps)])
    buf = np.zeros(len(y) + d + 8)  # offset 8 so the FIR can look 7 samples back
    out = np.copy(y)
    for c in range(0, len(y), d):  # chunks of d samples: everything a chunk reads was written by earlier chunks
        m = min(d, len(y) - c)
        e = np.zeros(m)
        for k, tap in enumerate(fir):
            if tap:
                e += tap * buf[8 + c - k: 8 + c - k + m]
        buf[8 + c + d: 8 + c + d + m] = y[c:c + m] + e * feedback
        out[c:c + m] = y[c:c + m] + e * mix
    return out


def snes_pass(x, cfg):
    """Era flavour: store at src_rate (gaussian-interpolated, default SNES_RATE), BRR 4-bit round trip, gaussian
    playback back at RATE, then the optional S-DSP echo. cfg None = no pass."""
    if not cfg:
        return x
    src = int(cfg.get("src_rate", SNES_RATE))
    if src != RATE:
        x = gauss_resample(x, src / RATE)
    if cfg.get("brr", True):
        x = brr_roundtrip(x)
    x = gauss_resample(x, RATE / src)
    if cfg.get("echo"):
        x = sdsp_echo(x, **cfg["echo"])
    return x


# ---------- measurement ----------

def window_rms_db(x, window_s):
    """Highest short-window RMS level in dBFS (the per-tier level measure; EBU R128 needs 400 ms, too long for SFX)."""
    win = max(1, int(window_s * RATE))
    c = np.concatenate([[0.0], np.cumsum(x * x)])
    if len(x) <= win:
        m = c[-1] / win
    else:
        m = float(np.max(c[win:] - c[:-win])) / win
    return 10.0 * math.log10(max(m, 1e-12))


def peak_db(x):
    return 20.0 * math.log10(max(float(np.max(np.abs(x))) if len(x) else 0.0, 1e-9))


def onset_s(x, below_peak_db=30.0):
    """Time of the first sample within below_peak_db of the file's peak (where the sound audibly starts)."""
    if not len(x):
        return 0.0
    thr = float(np.max(np.abs(x))) * db(-below_peak_db)
    idx = np.nonzero(np.abs(x) >= thr)[0]
    return float(idx[0]) / RATE if len(idx) else 0.0


def band_share(x, lo, hi):
    """Share of the signal's energy between lo and hi Hz (FFT of the whole file, DC excluded)."""
    spec = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / RATE)
    total = float(spec[f > 20.0].sum())
    if total <= 0.0:
        return 0.0
    return float(spec[(f >= lo) & (f <= hi)].sum()) / total


def soft_limit(x, ceiling):
    """Soft clip only above 0.8 x ceiling, never past the ceiling."""
    knee = ceiling * 0.8
    room = ceiling - knee
    ax = np.abs(x)
    return np.where(ax > knee, np.sign(x) * (knee + room * np.tanh((ax - knee) / room)), x)


def normalise(x, target_db, peak_max_db, window_s, tolerance_db=1.0, rounds=8):
    """Gain to the short-window level target, soft-limited under the peak ceiling; repeats a few rounds because the
    limiter lowers the level of peaky sounds. Deterministic."""
    ceiling = db(peak_max_db) * 0.999
    y = x
    for _ in range(rounds):
        lvl = window_rms_db(y, window_s)
        if abs(lvl - target_db) < tolerance_db * 0.25:
            break
        y = soft_limit(y * db(target_db - lvl), ceiling)
    return soft_limit(y, ceiling)


def trim_tail(x, floor_db=-60.0, keep_s=0.02, fade_s=0.005):
    nz = np.nonzero(np.abs(x) > db(floor_db))[0]
    if len(nz):
        x = x[: min(len(x), nz[-1] + int(keep_s * RATE))]
    x = np.array(x)
    fade = min(len(x), int(fade_s * RATE))
    if fade:
        x[-fade:] *= np.linspace(1.0, 0.0, fade)
    return x


def fit_length(x, length_s, fade_s=0.01):
    """Exactly length_s long (pad or cut), with a short fade at a cut."""
    n = int(round(length_s * RATE))
    if len(x) >= n:
        y = np.array(x[:n])
        fade = min(n, int(fade_s * RATE))
        y[n - fade:] *= np.linspace(1.0, 0.0, fade)
        return y
    return np.concatenate([x, np.zeros(n - len(x))])


def make_loop(x, loop_s, xfade_s):
    """A seamless loop exactly loop_s long: the audio that follows the loop point is cross-faded (linear) into the
    loop's start, so the last sample runs on into the first. Needs loop_s + xfade_s of audio."""
    n, m = int(round(loop_s * RATE)), int(round(xfade_s * RATE))
    if len(x) < n + m:
        raise ValueError("a %.3f s loop with a %.3f s cross-fade needs %.3f s of audio, got %.3f s" % (
            loop_s, xfade_s, loop_s + xfade_s, len(x) / RATE))
    y = np.array(x[:n], dtype=float)
    ramp = np.linspace(0.0, 1.0, m, endpoint=False)
    y[:m] = x[n:n + m] * (1.0 - ramp) + y[:m] * ramp
    return y


def to_pcm16(x):
    return np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2")
