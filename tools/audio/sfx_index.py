#!/usr/bin/env python3
"""Local SFX library indexer and searcher (docs/audio/sfx-pipeline.md "Finding candidates").

Indexes a local sound-effects folder (.wav, .ogg, .flac) into a SQLite database with FTS5 full-text
search over file names, folders, UCS CatIDs, embedded metadata (WAV RIFF INFO / bext / iXML, OGG/FLAC
Vorbis comments) and optional tracklist CSVs, plus plain-DSP acoustic features measured with numpy
from mono float PCM decoded by the ffmpeg CLI.

No AI/ML models, no network calls, no extra Python dependencies beyond the standard library and numpy.
Library files are opened read-only and never modified, copied or moved. Search outputs metadata and
numeric descriptors only, never audio.

Usage:
  python tools/audio/sfx_index.py build <library_dir> --db <file.sqlite> [--tracklist <csv>]
  python tools/audio/sfx_index.py search --db <file.sqlite> [--text "klaxon alarm"]
         [--max-dur 1.0] [--min-attack-ms 0] [--centroid-below 1500] [--tonal | --noisy]
         [--like <path or sha> --k 10] [--json]
"""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET

import numpy as np

ANALYSIS_RATE = 48000
AUDIO_EXTS = frozenset({".wav", ".ogg", ".flac"})
SCHEMA_VERSION = "1"

# ITU-R BS.1770-4 K-weighting biquads at 48 kHz (high shelf + high-pass)
K_SHELF = (
    [1.53512485958697, -2.69169618940638, 1.19839281085285],
    [1.0, -1.69065929318241, 0.73248077421585],
)
K_HIGHPASS = (
    [1.0, -2.0, 1.0],
    [1.0, -1.99004745483398, 0.99007225036621],
)

# Default thresholds for --tonal and --noisy over energy-weighted subband spectral flatness (0..1)
TONAL_MAX_FLATNESS = 0.15
NOISY_MIN_FLATNESS = 0.30

# Numeric features used for standardized Euclidean distance in --like queries
LIKE_FEATURES = (
    "duration_s",
    "peak_dbfs",
    "lufs",
    "attack_ms",
    "decay_ms",
    "centroid_hz",
    "band_low",
    "band_mid",
    "band_high",
    "spectral_flatness",
    "loopability",
)

GENERIC_LEAF_FOLDERS = frozenset({
    "audio", "wav", "wavs", "ogg", "flac", "sfx", "sound", "sounds",
    "sample", "samples", "files", "mono", "stereo", "16bit", "24bit",
    "44.1khz", "48khz", "96khz", "192khz",
})

# Standard UCS (Universal Category System) top-level Category prefixes
UCS_CATEGORIES = frozenset({
    "AIR", "ALRM", "AMB", "ANIM", "ARCH", "BELL", "BIRD", "BOAT", "BUL",
    "CART", "CERM", "CLTH", "COMM", "COMP", "CRWD", "DEST", "DIRT", "DOOR",
    "DRAW", "DSGN", "ELEC", "EQUIP", "EXPL", "FART", "FEET", "FIRE", "FLSH",
    "FOLE", "FOOD", "FUTR", "GAME", "GLAS", "GORE", "GUNS", "HORN", "HUMN",
    "ICE", "IMPT", "INSC", "LASR", "LEAT", "LIQD", "MACH", "MAGC", "MECH",
    "METL", "MISC", "MTR", "MUSC", "NATR", "OBJ", "PAPR", "PLAS", "RAIN",
    "ROBO", "ROCK", "RUBR", "SCIFI", "SIRN", "SNOW", "SPRT", "STEL", "STON",
    "SWSH", "TECH", "THND", "TOOL", "TOY", "TRN", "UI", "VEGT", "VEH",
    "VOX", "WATR", "WEAP", "WHSH", "WIND", "WOOD", "WPN", "ZAP",
})

# Matches UCS CatID at start of stem: either CamelCase like ALRMKlax / MECHServ / SCIFIWpn
# or an all-caps base UCS category like ALRM / MECH / EXPL, optionally followed by -UserCategory
_UCS_CAMEL_RE = re.compile(r"^([A-Z]{2,6}[A-Z][a-z]{1,6}(?:[A-Z][a-z]{1,5})?)(?:-[A-Za-z0-9]+)?_")
_UCS_CAPS_RE = re.compile(r"^([A-Z]{2,8})(?:-[A-Za-z0-9]+)?_")

_IXML_INTERESTING_TAGS = frozenset({
    "keywords", "description", "short_description", "long_description",
    "category", "subcategory", "catid", "fxname", "tags",
    "notes", "library", "designer", "user_category", "vendor_category",
    "project", "scene", "take", "name", "title", "comment", "creator",
    "bext_description", "bext_originator",
    "bwf_description", "bwf_originator", "bwf_originator_reference",
})

_TRACKLIST_FILE_HEADERS = (
    "filename", "file name", "file_name", "file", "wav", "audio file",
    "track name", "track_name", "track", "sound name", "name",
)


PROBE_TIMEOUT_S = 60  # ffprobe on one file
DECODE_TIMEOUT_S = 600  # ffmpeg decode of one file; a stuck decode is counted as an error, not a hang


class IndexError_(Exception):
    """Raised on indexing or query configuration errors."""


# ---------------------------------------------------------------- helpers: hashing, paths, text

def norm_path(path):
    return os.path.abspath(path).replace("\\", "/")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tokenize_name(stem):
    """Split a file stem into searchable space-separated lowercase tokens."""
    # Insert spaces at camelCase and letter/digit transitions
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", stem)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    s = re.sub(r"([A-Za-z])([0-9])", r"\1 \2", s)
    s = re.sub(r"([0-9])([A-Za-z])", r"\1 \2", s)
    tokens = re.findall(r"[A-Za-z0-9]+", s)
    seen = []
    for tok in tokens:
        lo = tok.lower()
        if lo not in seen:
            seen.append(lo)
    return " ".join(seen)


def extract_ucs_catid(stem):
    """Return the leading UCS CatID if the filename stem starts with one, else ''."""
    m = _UCS_CAMEL_RE.match(stem)
    if m:
        return m.group(1)
    m = _UCS_CAPS_RE.match(stem)
    if m and m.group(1) in UCS_CATEGORIES:
        return m.group(1)
    return ""


def parse_library_publisher(rel_path, root_dir):
    """Derive (publisher, library, folder_path) from the relative folder hierarchy."""
    rel_norm = rel_path.replace("\\", "/")
    folder_path = os.path.dirname(rel_norm)
    parts = [p for p in folder_path.split("/") if p]

    # Drop generic leaf audio folders when picking the library name
    trimmed = list(parts)
    while len(trimmed) > 1 and trimmed[-1].lower() in GENERIC_LEAF_FOLDERS:
        trimmed.pop()

    # Prefer the deepest folder formatted as "Publisher - Library" (skipping top-level bundle wrapper if deeper exists)
    for idx in range(len(trimmed) - 1, -1, -1):
        part = trimmed[idx]
        if " - " in part:
            if idx == 0 and len(trimmed) > 1 and part.lower().startswith("sonniss"):
                continue
            pub, lib = part.split(" - ", 1)
            return pub.strip(), lib.strip(), folder_path

    if len(trimmed) >= 2:
        return trimmed[-2].strip(), trimmed[-1].strip(), folder_path
    if len(trimmed) == 1:
        return "", trimmed[0].strip(), folder_path
    root_name = os.path.basename(os.path.normpath(root_dir))
    return "", root_name, folder_path


def _decode_bytes(raw):
    raw = raw.split(b"\x00", 1)[0].strip()
    if not raw:
        return ""
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc).strip()
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace").strip()


# ---------------------------------------------------------------- embedded metadata parsers

def _parse_ixml(raw_bytes):
    text = raw_bytes.replace(b"\x00", b"").decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    out = {}
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        # Fallback for slightly malformed XML chunks: strip tags
        plain = re.sub(r"<[^<>]+>", " ", text)  # [^<>]: a run of "<" cannot make the match backtrack
        plain = re.sub(r"\s+", " ", plain).strip()
        return {"ixml_raw": plain} if plain else {}

    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1].lower()
        val = (elem.text or "").strip()
        if not val:
            continue
        if tag in _IXML_INTERESTING_TAGS:
            key = "ixml_" + tag
            if key in out:
                if val not in out[key].split("; "):
                    out[key] = out[key] + "; " + val
            else:
                out[key] = val
    return out


def parse_wav_info(path):
    """Read-only WAV RIFF/RF64 chunk parser for fmt, LIST/INFO, bext, and iXML.

    Returns dict with keys: sample_rate, channels, tags (dict[str, str]).
    """
    info = {"sample_rate": 0, "channels": 0, "tags": {}}
    try:
        file_size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(12)
            if len(head) < 12:
                return info
            riff_id, _riff_size, wave_id = struct.unpack("<4sI4s", head)
            if riff_id not in (b"RIFF", b"RF64") or wave_id != b"WAVE":
                return info

            rf64_data_size = None
            rf64_table = {}

            while f.tell() + 8 <= file_size:
                ch_head = f.read(8)
                if len(ch_head) < 8:
                    break
                ch_id, ch_size = struct.unpack("<4sI", ch_head)
                data_start = f.tell()

                # Handle RF64 64-bit chunk sizes
                real_size = ch_size
                if riff_id == b"RF64" and ch_size == 0xFFFFFFFF:
                    if ch_id == b"data" and rf64_data_size is not None:
                        real_size = rf64_data_size
                    elif ch_id in rf64_table:
                        real_size = rf64_table[ch_id]

                next_pos = data_start + real_size + (real_size & 1)

                if ch_id == b"ds64" and real_size >= 28:
                    ds = f.read(min(real_size, 4096))
                    if len(ds) >= 28:
                        _riff64, data64, _samp64, table_len = struct.unpack("<QQQI", ds[:28])
                        rf64_data_size = data64
                        pos = 28
                        # the count comes from the file: never loop past the entries actually read
                        for _ in range(min(table_len, (len(ds) - 28) // 12)):
                            tid, tsz = struct.unpack("<4sQ", ds[pos:pos + 12])
                            rf64_table[tid] = tsz
                            pos += 12

                elif ch_id == b"fmt " and real_size >= 16:
                    fmt = f.read(16)
                    if len(fmt) == 16:
                        _fmt_tag, channels, sample_rate, _avg, _align, _bits = struct.unpack("<HHIIHH", fmt)
                        info["channels"] = int(channels)
                        info["sample_rate"] = int(sample_rate)

                elif ch_id == b"LIST" and real_size >= 4 and real_size <= (4 << 20):
                    list_type = f.read(4)
                    if list_type == b"INFO":
                        end_list = data_start + real_size
                        while f.tell() + 8 <= end_list:
                            sub_head = f.read(8)
                            if len(sub_head) < 8:
                                break
                            sub_id, sub_size = struct.unpack("<4sI", sub_head)
                            sub_end = f.tell() + sub_size + (sub_size & 1)
                            if sub_size <= 65536:
                                val = _decode_bytes(f.read(sub_size))
                                if val:
                                    key = "info_" + sub_id.decode("ascii", errors="replace").strip().lower()
                                    info["tags"][key] = val
                            f.seek(min(sub_end, end_list))

                elif ch_id == b"bext" and real_size <= (1 << 20):
                    raw = f.read(real_size)
                    if len(raw) >= 256:
                        desc = _decode_bytes(raw[0:256])
                        if desc:
                            info["tags"]["bext_description"] = desc
                    elif raw:
                        desc = _decode_bytes(raw)
                        if desc:
                            info["tags"]["bext_description"] = desc
                    if len(raw) >= 288:
                        orig = _decode_bytes(raw[256:288])
                        if orig:
                            info["tags"]["bext_originator"] = orig
                    if len(raw) >= 320:
                        orig_ref = _decode_bytes(raw[288:320])
                        if orig_ref:
                            info["tags"]["bext_originator_ref"] = orig_ref
                    if len(raw) > 602:
                        hist = _decode_bytes(raw[602:])
                        if hist:
                            info["tags"]["bext_coding_history"] = hist

                elif ch_id.lower() == b"ixml" and real_size <= (4 << 20):
                    raw = f.read(real_size)
                    info["tags"].update(_parse_ixml(raw))

                if next_pos <= data_start:
                    break
                f.seek(min(next_pos, file_size))
    except OSError:
        return info
    return info


def probe_ffprobe(path):
    """Run ffprobe -show_format -show_streams (read-only) for OGG/FLAC tags and format info."""
    cmd = [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path,
    ]
    res = subprocess.run(cmd, capture_output=True, check=True, timeout=PROBE_TIMEOUT_S)
    data = json.loads(res.stdout.decode("utf-8", errors="replace"))
    tags = {}
    fmt = data.get("format") or {}
    for k, v in (fmt.get("tags") or {}).items():
        if v is not None and str(v).strip():
            tags[str(k).strip().lower()] = str(v).strip()

    sr = 0
    ch = 0
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "audio":
            if sr == 0 and stream.get("sample_rate"):
                try:
                    sr = int(stream["sample_rate"])
                except ValueError:
                    pass
            if ch == 0 and stream.get("channels"):
                try:
                    ch = int(stream["channels"])
                except ValueError:
                    pass
            for k, v in (stream.get("tags") or {}).items():
                lk = str(k).strip().lower()
                sv = str(v).strip() if v is not None else ""
                if sv and lk not in tags:
                    tags[lk] = sv
            break
    return {"sample_rate": sr, "channels": ch, "tags": tags}


def read_metadata(path):
    """Extract format info (sample_rate, channels) and embedded text metadata tags."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".wav":
        info = parse_wav_info(path)
        if info["sample_rate"] <= 0 or info["channels"] <= 0:
            try:
                probed = probe_ffprobe(path)
                info["sample_rate"] = info["sample_rate"] or probed["sample_rate"]
                info["channels"] = info["channels"] or probed["channels"]
                for k, v in probed["tags"].items():
                    info["tags"].setdefault(k, v)
            except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
                pass
        return info
    return probe_ffprobe(path)


def decode_mono_float(path, rate=ANALYSIS_RATE):
    """Decode any supported audio file to mono float64 PCM via the ffmpeg CLI."""
    cmd = [
        "ffmpeg", "-v", "error",
        "-i", path,
        "-f", "f32le",
        "-ac", "1",
        "-ar", str(rate),
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, check=True, timeout=DECODE_TIMEOUT_S)
    if not res.stdout:
        return np.zeros(0, dtype=np.float64)
    return np.frombuffer(res.stdout, dtype="<f4").astype(np.float64)


# ---------------------------------------------------------------- tracklist CSV loader

def load_tracklist(csv_paths):
    """Load one or more CSV tracklists into a lookup dict keyed by lowercase filename and stem."""
    lookup = {}
    if not csv_paths:
        return lookup

    for csv_path in csv_paths:
        rows = None
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                with open(csv_path, "r", encoding=enc, newline="") as f:
                    rows = list(csv.reader(f))
                break
            except UnicodeDecodeError:
                continue
        if not rows:
            continue

        # Locate header row (skip optional banner/blank lines above the actual headers)
        header_idx = 0
        file_col = None
        for idx, row in enumerate(rows[:20]):
            norm_cells = [c.strip().lower() for c in row]
            for want in _TRACKLIST_FILE_HEADERS:
                if want in norm_cells:
                    header_idx = idx
                    file_col = norm_cells.index(want)
                    break
            if file_col is not None:
                break

        headers = [c.strip() for c in rows[header_idx]]
        if file_col is None:
            # Fall back to first column that contains 'file' or 'track', else column 0
            for i, h in enumerate(headers):
                lh = h.lower()
                if "file" in lh or "track" in lh:
                    file_col = i
                    break
            if file_col is None:
                file_col = 0

        for row in rows[header_idx + 1:]:
            if file_col >= len(row):
                continue
            raw_name = row[file_col].strip()
            if not raw_name:
                continue
            rec = {}
            for i, val in enumerate(row):
                if i == file_col or i >= len(headers):
                    continue
                h = headers[i].strip()
                v = val.strip()
                if h and v:
                    rec[h] = v
            if not rec:
                continue

            base = os.path.basename(raw_name.replace("\\", "/")).lower()
            stem = os.path.splitext(base)[0]
            for key in (base, stem):
                if not key:
                    continue
                existing = lookup.setdefault(key, {})
                for k, v in rec.items():
                    if k not in existing:
                        existing[k] = v
                    elif v not in existing[k].split("; "):
                        existing[k] = existing[k] + "; " + v
    return lookup


# ---------------------------------------------------------------- plain-DSP audio analysis

def _biquad_response(b, a, freqs, rate):
    z = np.exp(-2j * np.pi * freqs / rate)
    return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)


def _k_weight_mono(x, rate=ANALYSIS_RATE):
    """Apply ITU-R BS.1770-4 K-weighting in bounded-memory overlap-save blocks."""
    n = len(x)
    if n == 0:
        return x
    block = 65536
    pad = 4096
    fft_size = 1 << int(math.ceil(math.log2(min(n, block) + 2 * pad)))
    freqs = np.fft.rfftfreq(fft_size, 1.0 / rate)
    h = _biquad_response(*K_SHELF, freqs, rate) * _biquad_response(*K_HIGHPASS, freqs, rate)
    if n <= block:
        y = np.fft.irfft(np.fft.rfft(x, fft_size) * h, fft_size)
        return y[:n]

    out = np.empty(n, dtype=np.float64)
    for start in range(0, n, block):
        seg_a = max(0, start - pad)
        seg_b = min(n, start + block + pad)
        seg = x[seg_a:seg_b]
        y_seg = np.fft.irfft(np.fft.rfft(seg, fft_size) * h, fft_size)[:len(seg)]
        lead = start - seg_a
        take = min(block, n - start)
        out[start:start + take] = y_seg[lead:lead + take]
    return out


def measure_lufs_approx(x, rate=ANALYSIS_RATE):
    """RMS-gated K-weighted LUFS approximation for mono audio.

    Uses BS.1770-4 K-weighting and 400 ms / 75%-overlap blocks (-70 LUFS absolute gate,
    -10 LU relative gate) when duration >= 400 ms; falls back to 20 ms / 5 ms blocks
    (or full-clip RMS for clips < 20 ms) so short one-shot SFX still get a valid reading.
    """
    n = len(x)
    if n == 0:
        return -120.0
    y = _k_weight_mono(x, rate)
    block = int(0.4 * rate)
    hop = int(0.1 * rate)
    if n < block:
        block = min(n, max(1, int(0.02 * rate)))
        hop = max(1, block // 4)

    csum = np.concatenate(([0.0], np.cumsum(y * y)))
    starts = np.arange(0, n - block + 1, hop)
    z = (csum[starts + block] - csum[starts]) / block
    lk = -0.691 + 10.0 * np.log10(np.maximum(z, 1e-20))
    gated = z[lk > -70.0]
    if len(gated) == 0:
        return -120.0
    rel_thresh = -0.691 + 10.0 * np.log10(float(gated.mean())) - 10.0
    gated2 = gated[(-0.691 + 10.0 * np.log10(np.maximum(gated, 1e-20))) > rel_thresh]
    if len(gated2) == 0:
        gated2 = gated
    return float(-0.691 + 10.0 * np.log10(max(float(gated2.mean()), 1e-20)))


def _interp_crossing_ms(env, idx, thresh, hop_ms):
    """Linearly interpolate the exact time (ms) where `env` crosses `thresh` arriving at `idx`."""
    if idx <= 0:
        return 0.0
    y0, y1 = float(env[idx - 1]), float(env[idx])
    if y1 == y0:
        return idx * hop_ms
    frac = np.clip((thresh - y0) / (y1 - y0), 0.0, 1.0)
    return (idx - 1 + float(frac)) * hop_ms


def measure_envelope_times(x, rate=ANALYSIS_RATE):
    """Return (attack_ms, decay_ms) from a short-window RMS amplitude envelope.

    attack_ms: time from 10% to 90% of peak envelope before the peak.
    decay_ms:  time from peak envelope until the last frame at or above -30 dB below peak.
    """
    n = len(x)
    if n == 0:
        return 0.0, 0.0
    win = int(round(0.005 * rate))  # 5 ms window
    hop = int(round(0.0005 * rate))  # 0.5 ms hop
    if n <= win:
        win = max(1, n // 4)
        hop = max(1, win // 4)
    if win < 1 or n < win:
        return 0.0, 0.0

    csum = np.concatenate(([0.0], np.cumsum(x * x)))
    starts = np.arange(0, n - win + 1, hop)
    env = np.sqrt(np.maximum((csum[starts + win] - csum[starts]) / win, 0.0))
    peak_val = float(env.max())
    if peak_val <= 1e-6:
        return 0.0, 0.0

    hop_ms = 1000.0 * hop / rate
    peak_idx = int(np.argmax(env))

    # Attack: 10% -> 90% of peak envelope
    t10_thresh = 0.10 * peak_val
    t90_thresh = 0.90 * peak_val
    pre = env[:peak_idx + 1]
    idx90_arr = np.flatnonzero(pre >= t90_thresh)
    idx90 = int(idx90_arr[0]) if len(idx90_arr) else peak_idx
    idx10_arr = np.flatnonzero(pre[:idx90 + 1] >= t10_thresh)
    idx10 = int(idx10_arr[0]) if len(idx10_arr) else 0

    t10_ms = _interp_crossing_ms(env, idx10, t10_thresh, hop_ms)
    t90_ms = _interp_crossing_ms(env, idx90, t90_thresh, hop_ms)
    attack_ms = max(0.0, t90_ms - t10_ms)

    # Decay: peak -> -30 dB below peak (last frame still at or above threshold)
    decay_thresh = peak_val * (10.0 ** (-30.0 / 20.0))
    post = env[peak_idx:]
    above = np.flatnonzero(post >= decay_thresh)
    if len(above) == 0:
        decay_ms = 0.0
    else:
        last_above = int(above[-1])
        if last_above + 1 < len(post):
            y0, y1 = float(post[last_above]), float(post[last_above + 1])
            frac = float(np.clip((y0 - decay_thresh) / max(y0 - y1, 1e-12), 0.0, 1.0))
            decay_ms = (last_above + frac) * hop_ms
        else:
            decay_ms = last_above * hop_ms
    return float(attack_ms), float(max(0.0, decay_ms))


def measure_spectral_features(x, rate=ANALYSIS_RATE, orig_sr=None):
    """Return (centroid_hz, band_low, band_mid, band_high, spectral_flatness).

    Uses Hann-windowed STFT (n_fft=2048, hop=512) over active frames (within 60 dB of loudest frame).
    - Band shares: low <250 Hz, mid 250..4000 Hz, high >4000 Hz (excluding DC bin).
    - Spectral flatness: energy-weighted octave-subband power spectral flatness mean (0 = pure tone,
      ~0.55 = noise), computed up to min(16 kHz, 0.45 * orig_sr) so band-limited noises and lower-rate
      files do not collapse toward zero from empty ultrasonic bins.
    """
    n = len(x)
    if n == 0 or float(np.max(np.abs(x))) <= 1e-7:
        return 0.0, 0.0, 0.0, 0.0, 0.0

    # Remove DC offset before spectral measurements
    sig = x - float(np.mean(x))
    n_fft = 2048
    hop = 512
    if len(sig) < n_fft:
        sig = np.pad(sig, (0, n_fft - len(sig)))

    win = np.hanning(n_fft)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / rate)
    pos_mask = freqs > 0.0
    low_mask = (freqs > 0.0) & (freqs < 250.0)
    mid_mask = (freqs >= 250.0) & (freqs <= 4000.0)
    high_mask = freqs > 4000.0

    nyq_cap = 16000.0
    if orig_sr and orig_sr > 0:
        nyq_cap = min(nyq_cap, 0.45 * float(orig_sr))
    nyq_cap = max(nyq_cap, 1000.0)
    edges = [20.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, nyq_cap]
    subbands = []
    for i in range(len(edges) - 1):
        lo, hi = edges[i], min(edges[i + 1], nyq_cap)
        if lo >= hi:
            continue
        m = (freqs >= lo) & (freqs < hi)
        if int(np.sum(m)) >= 2:
            subbands.append(m)

    all_frames = np.lib.stride_tricks.sliding_window_view(sig, n_fft)[::hop]
    n_frames = len(all_frames)
    if n_frames == 0:
        return 0.0, 0.0, 0.0, 0.0, 0.0

    # First pass in chunks to find maximum frame energy for active-frame gating
    chunk_frames = 1024
    frame_energies = np.empty(n_frames, dtype=np.float64)
    for c0 in range(0, n_frames, chunk_frames):
        frames = all_frames[c0:c0 + chunk_frames] * win
        power = np.abs(np.fft.rfft(frames, axis=1)) ** 2
        frame_energies[c0:c0 + len(frames)] = power[:, pos_mask].sum(axis=1)

    max_energy = float(frame_energies.max()) if n_frames else 0.0
    if max_energy <= 1e-18:
        return 0.0, 0.0, 0.0, 0.0, 0.0

    active_idx = np.flatnonzero(frame_energies >= max(1e-18, 1e-6 * max_energy))
    if len(active_idx) == 0:
        return 0.0, 0.0, 0.0, 0.0, 0.0

    centroid_sum = 0.0
    flatness_sum = 0.0
    flatness_count = 0
    low_e = 0.0
    mid_e = 0.0
    high_e = 0.0
    f_pos = freqs[pos_mask]

    for c0 in range(0, len(active_idx), chunk_frames):
        idx = active_idx[c0:c0 + chunk_frames]
        frames = all_frames[idx] * win
        power = np.abs(np.fft.rfft(frames, axis=1)) ** 2

        low_e += float(power[:, low_mask].sum())
        mid_e += float(power[:, mid_mask].sum())
        high_e += float(power[:, high_mask].sum())

        mag = np.sqrt(power[:, pos_mask])
        mag_sum = mag.sum(axis=1)
        valid = mag_sum > 1e-12
        if np.any(valid):
            c_vals = (mag[valid] @ f_pos) / mag_sum[valid]
            centroid_sum += float(c_vals.sum())

        # Energy-weighted subband power spectral flatness per frame
        num = np.zeros(len(idx), dtype=np.float64)
        den = np.zeros(len(idx), dtype=np.float64)
        for bmask in subbands:
            pb = power[:, bmask]
            eb = pb.sum(axis=1)
            nz = eb > 1e-18
            if np.any(nz):
                pbn = pb[nz]
                geo = np.exp(np.mean(np.log(pbn + 1e-20), axis=1))
                ari = np.mean(pbn, axis=1) + 1e-20
                sf = np.clip(geo / ari, 0.0, 1.0)
                num[nz] += eb[nz] * sf
                den[nz] += eb[nz]
        ok = den > 1e-18
        if np.any(ok):
            flatness_sum += float((num[ok] / den[ok]).sum())
            flatness_count += int(np.sum(ok))

    total_e = low_e + mid_e + high_e
    if total_e <= 1e-18:
        return 0.0, 0.0, 0.0, 0.0, 0.0

    centroid_hz = centroid_sum / len(active_idx)
    flatness = (flatness_sum / flatness_count) if flatness_count > 0 else 0.0
    return (
        float(centroid_hz),
        float(low_e / total_e),
        float(mid_e / total_e),
        float(high_e / total_e),
        float(np.clip(flatness, 0.0, 1.0)),
    )


def measure_loopability(x, rate=ANALYSIS_RATE):
    """End-to-start envelope and spectrum match score in [0.0, 1.0].

    High (~0.8-1.0) when start and end segments have similar non-silent RMS level and matching
    magnitude spectra; low (~0.0-0.2) for one-shots with decay to silence, swells, or pitch sweeps.
    """
    n = len(x)
    if n < 32:
        return 0.0
    rms_all = float(np.sqrt(np.mean(x * x)))
    if rms_all <= 1e-6:
        return 0.0

    seg_n = min(int(0.10 * rate), n // 4)
    if seg_n < 16:
        seg_n = max(8, n // 2)
    a = x[:seg_n]
    b = x[-seg_n:]

    rms_a = float(np.sqrt(np.mean(a * a)))
    rms_b = float(np.sqrt(np.mean(b * b)))
    max_ab = max(rms_a, rms_b)
    if max_ab <= 1e-7:
        return 0.0

    level_sim = min(rms_a, rms_b) / (max_ab + 1e-12)
    # Penalize files that start or end in silence/fade-out at the wrap boundary (15 ms outer edge)
    edge_n = min(max(8, int(0.015 * rate)), seg_n)
    rms_edge_a = float(np.sqrt(np.mean(x[:edge_n] ** 2)))
    rms_edge_b = float(np.sqrt(np.mean(x[-edge_n:] ** 2)))
    edge_activity = min(1.0, min(rms_edge_a, rms_edge_b) / (0.25 * rms_all + 1e-12))
    env_match = level_sim * edge_activity

    win = np.hanning(seg_n)
    sa = np.abs(np.fft.rfft((a - float(np.mean(a))) * win))[1:]
    sb = np.abs(np.fft.rfft((b - float(np.mean(b))) * win))[1:]
    na = float(np.linalg.norm(sa))
    nb = float(np.linalg.norm(sb))
    if na <= 1e-12 or nb <= 1e-12:
        spec_match = 0.0
    else:
        spec_match = float(np.clip(np.dot(sa, sb) / (na * nb), 0.0, 1.0))

    return float(np.clip(env_match * spec_match, 0.0, 1.0))


def analyze_samples(x, rate=ANALYSIS_RATE, orig_sr=None, channels=1):
    """Compute all plain-DSP acoustic features on a mono float64 sample array."""
    n = len(x)
    if n and not np.all(np.isfinite(x)):
        raise ValueError("decoded audio holds NaN or infinite samples")
    duration_s = float(n / rate) if rate > 0 else 0.0
    peak = float(np.max(np.abs(x))) if n > 0 else 0.0
    peak_dbfs = float(20.0 * math.log10(peak)) if peak > 1e-6 else -120.0
    lufs = measure_lufs_approx(x, rate)
    attack_ms, decay_ms = measure_envelope_times(x, rate)
    centroid_hz, band_low, band_mid, band_high, flatness = measure_spectral_features(
        x, rate, orig_sr=orig_sr
    )
    loopability = measure_loopability(x, rate)
    return {
        "duration_s": round(duration_s, 4),
        "sample_rate": int(orig_sr or rate),
        "channels": int(channels or 1),
        "peak_dbfs": round(peak_dbfs, 2),
        "lufs": round(lufs, 2),
        "attack_ms": round(attack_ms, 2),
        "decay_ms": round(decay_ms, 2),
        "centroid_hz": round(centroid_hz, 1),
        "band_low": round(band_low, 4),
        "band_mid": round(band_mid, 4),
        "band_high": round(band_high, 4),
        "spectral_flatness": round(flatness, 4),
        "loopability": round(loopability, 4),
    }


# ---------------------------------------------------------------- SQLite + FTS5 storage

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sfx (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    rel_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    ext TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    library TEXT NOT NULL,
    publisher TEXT NOT NULL,
    folder_path TEXT NOT NULL,
    filename_tokens TEXT NOT NULL,
    ucs_catid TEXT NOT NULL,
    meta_text TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    tracklist_text TEXT NOT NULL,
    tracklist_json TEXT NOT NULL,
    duration_s REAL NOT NULL,
    sample_rate INTEGER NOT NULL,
    channels INTEGER NOT NULL,
    peak_dbfs REAL NOT NULL,
    lufs REAL NOT NULL,
    attack_ms REAL NOT NULL,
    decay_ms REAL NOT NULL,
    centroid_hz REAL NOT NULL,
    band_low REAL NOT NULL,
    band_mid REAL NOT NULL,
    band_high REAL NOT NULL,
    spectral_flatness REAL NOT NULL,
    loopability REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sfx_sha256 ON sfx(sha256);
CREATE INDEX IF NOT EXISTS idx_sfx_filename ON sfx(filename);
CREATE INDEX IF NOT EXISTS idx_sfx_duration ON sfx(duration_s);
CREATE INDEX IF NOT EXISTS idx_sfx_centroid ON sfx(centroid_hz);
CREATE INDEX IF NOT EXISTS idx_sfx_flatness ON sfx(spectral_flatness);
CREATE INDEX IF NOT EXISTS idx_sfx_attack ON sfx(attack_ms);

CREATE VIRTUAL TABLE IF NOT EXISTS sfx_fts USING fts5(
    filename,
    filename_tokens,
    ucs_catid,
    library,
    publisher,
    folder_path,
    meta_text,
    tracklist_text,
    content='sfx',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS sfx_ai AFTER INSERT ON sfx BEGIN
    INSERT INTO sfx_fts(rowid, filename, filename_tokens, ucs_catid, library, publisher, folder_path, meta_text, tracklist_text)
    VALUES (new.id, new.filename, new.filename_tokens, new.ucs_catid, new.library, new.publisher, new.folder_path, new.meta_text, new.tracklist_text);
END;

CREATE TRIGGER IF NOT EXISTS sfx_ad AFTER DELETE ON sfx BEGIN
    INSERT INTO sfx_fts(sfx_fts, rowid, filename, filename_tokens, ucs_catid, library, publisher, folder_path, meta_text, tracklist_text)
    VALUES ('delete', old.id, old.filename, old.filename_tokens, old.ucs_catid, old.library, old.publisher, old.folder_path, old.meta_text, old.tracklist_text);
END;

CREATE TRIGGER IF NOT EXISTS sfx_au AFTER UPDATE ON sfx BEGIN
    INSERT INTO sfx_fts(sfx_fts, rowid, filename, filename_tokens, ucs_catid, library, publisher, folder_path, meta_text, tracklist_text)
    VALUES ('delete', old.id, old.filename, old.filename_tokens, old.ucs_catid, old.library, old.publisher, old.folder_path, old.meta_text, old.tracklist_text);
    INSERT INTO sfx_fts(rowid, filename, filename_tokens, ucs_catid, library, publisher, folder_path, meta_text, tracklist_text)
    VALUES (new.id, new.filename, new.filename_tokens, new.ucs_catid, new.library, new.publisher, new.folder_path, new.meta_text, new.tracklist_text);
END;
"""


def open_db(db_path):
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA_SQL)
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('lufs_method', ?)",
        ("k_weighted_rms_gated_approx",),
    )
    conn.commit()
    return conn


# ---------------------------------------------------------------- build subcommand

def _iter_audio_files(library_dir):
    for root, dirs, files in os.walk(library_dir):
        dirs.sort()
        files.sort()
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext in AUDIO_EXTS:
                yield os.path.join(root, name)


def _match_tracklist(tracklist, filename, stem):
    if not tracklist:
        return {}
    return tracklist.get(filename.lower()) or tracklist.get(stem.lower()) or {}


def _tracklist_fields(tl_row):
    if not tl_row:
        return "", "{}"
    tl_text = " ".join(str(v).strip() for v in tl_row.values() if str(v).strip())
    tl_json = json.dumps(tl_row, sort_keys=True, ensure_ascii=False)
    return tl_text, tl_json


def build_index(library_dir, db_path, tracklist_paths=None, quiet=False):
    """Walk library_dir (read-only) and incrementally index .wav/.ogg/.flac into db_path."""
    if not os.path.isdir(library_dir):
        raise IndexError_("library directory does not exist: %s" % library_dir)

    tracklist = load_tracklist(tracklist_paths or [])
    conn = open_db(db_path)
    try:
        # Load existing sha256 -> (id, tracklist_json) for O(1) incremental skip
        existing_by_sha = {}
        for row in conn.execute("SELECT id, sha256, tracklist_json FROM sfx"):
            existing_by_sha[row["sha256"]] = (row["id"], row["tracklist_json"])

        stats = {"indexed": 0, "skipped": 0, "updated_tracklist": 0, "errors": 0}
        pending_commits = 0

        for full_path in _iter_audio_files(library_dir):
            npath = norm_path(full_path)
            rel_path = os.path.relpath(full_path, library_dir).replace("\\", "/")
            filename = os.path.basename(full_path)
            stem, ext = os.path.splitext(filename)
            ext = ext.lower()

            try:
                file_hash = sha256_file(full_path)
            except OSError as exc:
                stats["errors"] += 1
                if not quiet:
                    print("error hashing %s: %s" % (rel_path, exc), file=sys.stderr)
                continue

            tl_row = _match_tracklist(tracklist, filename, stem)
            tl_text, tl_json = _tracklist_fields(tl_row)

            if file_hash in existing_by_sha:
                row_id, old_tl_json = existing_by_sha[file_hash]
                if tl_row and tl_json != old_tl_json:
                    conn.execute(
                        "UPDATE sfx SET tracklist_text = ?, tracklist_json = ? WHERE id = ?",
                        (tl_text, tl_json, row_id),
                    )
                    existing_by_sha[file_hash] = (row_id, tl_json)
                    stats["updated_tracklist"] += 1
                    pending_commits += 1
                stats["skipped"] += 1
                continue

            try:
                size = os.path.getsize(full_path)
                meta = read_metadata(full_path)
                samples = decode_mono_float(full_path, rate=ANALYSIS_RATE)
                feats = analyze_samples(
                    samples,
                    rate=ANALYSIS_RATE,
                    orig_sr=meta["sample_rate"] or ANALYSIS_RATE,
                    channels=meta["channels"] or 1,
                )
            except (subprocess.SubprocessError, OSError, ValueError, MemoryError, json.JSONDecodeError) as exc:
                stats["errors"] += 1
                if not quiet:
                    print("error indexing %s: %s" % (rel_path, exc), file=sys.stderr)
                continue

            publisher, library, folder_path = parse_library_publisher(rel_path, library_dir)
            if not library and tl_row:
                for k, v in tl_row.items():
                    if "library" in k.lower() and v:
                        library = v
                        break
            if not publisher and tl_row:
                for k, v in tl_row.items():
                    if any(w in k.lower() for w in ("publisher", "vendor", "creator", "designer")) and v:
                        publisher = v
                        break

            ucs_catid = extract_ucs_catid(stem)
            if not ucs_catid and meta["tags"].get("ixml_catid"):
                ucs_catid = meta["tags"]["ixml_catid"]
            tokens = tokenize_name(stem)
            meta_tags = meta["tags"]
            meta_text = " ".join(v for v in meta_tags.values() if v)
            meta_json = json.dumps(meta_tags, sort_keys=True, ensure_ascii=False)

            conn.execute(
                """
                INSERT INTO sfx (
                    path, rel_path, filename, ext, size, sha256,
                    library, publisher, folder_path, filename_tokens, ucs_catid,
                    meta_text, meta_json, tracklist_text, tracklist_json,
                    duration_s, sample_rate, channels, peak_dbfs, lufs,
                    attack_ms, decay_ms, centroid_hz,
                    band_low, band_mid, band_high, spectral_flatness, loopability
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?, ?
                )
                ON CONFLICT(path) DO UPDATE SET
                    rel_path=excluded.rel_path,
                    filename=excluded.filename,
                    ext=excluded.ext,
                    size=excluded.size,
                    sha256=excluded.sha256,
                    library=excluded.library,
                    publisher=excluded.publisher,
                    folder_path=excluded.folder_path,
                    filename_tokens=excluded.filename_tokens,
                    ucs_catid=excluded.ucs_catid,
                    meta_text=excluded.meta_text,
                    meta_json=excluded.meta_json,
                    tracklist_text=excluded.tracklist_text,
                    tracklist_json=excluded.tracklist_json,
                    duration_s=excluded.duration_s,
                    sample_rate=excluded.sample_rate,
                    channels=excluded.channels,
                    peak_dbfs=excluded.peak_dbfs,
                    lufs=excluded.lufs,
                    attack_ms=excluded.attack_ms,
                    decay_ms=excluded.decay_ms,
                    centroid_hz=excluded.centroid_hz,
                    band_low=excluded.band_low,
                    band_mid=excluded.band_mid,
                    band_high=excluded.band_high,
                    spectral_flatness=excluded.spectral_flatness,
                    loopability=excluded.loopability
                """,
                (
                    npath, rel_path, filename, ext, size, file_hash,
                    library, publisher, folder_path, tokens, ucs_catid,
                    meta_text, meta_json, tl_text, tl_json,
                    feats["duration_s"], feats["sample_rate"], feats["channels"],
                    feats["peak_dbfs"], feats["lufs"],
                    feats["attack_ms"], feats["decay_ms"], feats["centroid_hz"],
                    feats["band_low"], feats["band_mid"], feats["band_high"],
                    feats["spectral_flatness"], feats["loopability"],
                ),
            )
            row_id = conn.execute("SELECT id FROM sfx WHERE path = ?", (npath,)).fetchone()["id"]
            existing_by_sha[file_hash] = (row_id, tl_json)
            stats["indexed"] += 1
            pending_commits += 1
            if pending_commits >= 100:
                conn.commit()
                pending_commits = 0

        conn.commit()
    finally:
        conn.close()
    return stats


# ---------------------------------------------------------------- search subcommand

def _prepare_fts_query(text):
    """Turn a user text query into a safe FTS5 MATCH expression."""
    text = text.strip()
    if not text:
        return ""
    # Preserve explicit FTS5 syntax if the caller used quotes, boolean operators, or prefix wildcards
    if any(op in text for op in ('"', " OR ", " AND ", " NOT ", "NEAR(", " NEAR ", "*")):
        return text
    # Quote plain tokens so hyphens/dots (e.g. 'sci-fi') are not parsed as FTS5 NOT operators
    terms = re.findall(r"[A-Za-z0-9_]+", text)
    if not terms:
        return ""
    return " ".join('"%s"' % t for t in terms)


def _run_query(conn, sql, params):
    """Run a search; text SQLite cannot parse as a full-text query is the caller's mistake, not a crash."""
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        raise IndexError_("cannot run that search (check the --text syntax): %s" % exc)


def _find_seed_row(conn, like_ref):
    """Resolve --like <path or sha> to one sfx row."""
    ref = like_ref.strip()
    ref_norm = ref.replace("\\", "/")
    ref_abs = norm_path(ref) if os.path.exists(ref) else ref_norm

    # 1. Exact path / abs path / rel_path / sha256
    row = conn.execute(
        "SELECT * FROM sfx WHERE path = ? OR path = ? OR rel_path = ? OR sha256 = ? LIMIT 1",
        (ref_norm, ref_abs, ref_norm, ref.lower()),
    ).fetchone()
    if row is not None:
        return row

    # 2. Unique sha256 prefix (at least 6 hex chars)
    if re.fullmatch(r"[0-9a-fA-F]{6,64}", ref):
        rows = conn.execute(
            "SELECT * FROM sfx WHERE sha256 LIKE ? LIMIT 2",
            (ref.lower() + "%",),
        ).fetchall()
        if len(rows) == 1:
            return rows[0]
        if len(rows) > 1:
            raise IndexError_("ambiguous sha256 prefix for --like: %s" % ref)

    # 3. Unique filename match
    rows = conn.execute(
        "SELECT * FROM sfx WHERE filename = ? LIMIT 2",
        (os.path.basename(ref_norm),),
    ).fetchall()
    if len(rows) == 1:
        return rows[0]
    if len(rows) > 1:
        raise IndexError_("ambiguous filename for --like (pass full path or sha256): %s" % ref)

    raise IndexError_("no indexed file matches --like %r" % like_ref)


def _row_to_result(row, distance=None, rank=None):
    out = {
        "path": row["path"],
        "rel_path": row["rel_path"],
        "sha256": row["sha256"],
        "library": row["library"],
        "publisher": row["publisher"],
        "ucs_catid": row["ucs_catid"],
        "duration_s": row["duration_s"],
        "sample_rate": row["sample_rate"],
        "channels": row["channels"],
        "peak_dbfs": row["peak_dbfs"],
        "lufs": row["lufs"],
        "attack_ms": row["attack_ms"],
        "decay_ms": row["decay_ms"],
        "centroid_hz": row["centroid_hz"],
        "band_low": row["band_low"],
        "band_mid": row["band_mid"],
        "band_high": row["band_high"],
        "spectral_flatness": row["spectral_flatness"],
        "loopability": row["loopability"],
    }
    if distance is not None:
        out["distance"] = round(float(distance), 4)
    if rank is not None:
        out["fts_rank"] = round(float(rank), 4)
    return out


def search_index(
    db_path,
    text=None,
    min_dur=None,
    max_dur=None,
    min_attack_ms=None,
    max_attack_ms=None,
    min_decay_ms=None,
    max_decay_ms=None,
    centroid_above=None,
    centroid_below=None,
    min_lufs=None,
    max_lufs=None,
    min_loopability=None,
    tonal=False,
    noisy=False,
    library=None,
    catid=None,
    like=None,
    k=20,
    include_self=False,
):
    """Query the SFX SQLite index with FTS5 text, numeric filters, and --like similarity."""
    if not os.path.exists(db_path):
        raise IndexError_("database not found: %s" % db_path)
    if tonal and noisy:
        raise IndexError_("--tonal and --noisy cannot be used together")

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        where = []
        params = []
        joins = []
        fts_query = _prepare_fts_query(text) if text else ""

        if fts_query:
            joins.append("JOIN sfx_fts ON sfx_fts.rowid = sfx.id")
            where.append("sfx_fts MATCH ?")
            params.append(fts_query)

        if min_dur is not None:
            where.append("sfx.duration_s >= ?")
            params.append(float(min_dur))
        if max_dur is not None:
            where.append("sfx.duration_s <= ?")
            params.append(float(max_dur))
        if min_attack_ms is not None:
            where.append("sfx.attack_ms >= ?")
            params.append(float(min_attack_ms))
        if max_attack_ms is not None:
            where.append("sfx.attack_ms <= ?")
            params.append(float(max_attack_ms))
        if min_decay_ms is not None:
            where.append("sfx.decay_ms >= ?")
            params.append(float(min_decay_ms))
        if max_decay_ms is not None:
            where.append("sfx.decay_ms <= ?")
            params.append(float(max_decay_ms))
        if centroid_above is not None:
            where.append("sfx.centroid_hz >= ?")
            params.append(float(centroid_above))
        if centroid_below is not None:
            where.append("sfx.centroid_hz <= ?")
            params.append(float(centroid_below))
        if min_lufs is not None:
            where.append("sfx.lufs >= ?")
            params.append(float(min_lufs))
        if max_lufs is not None:
            where.append("sfx.lufs <= ?")
            params.append(float(max_lufs))
        if min_loopability is not None:
            where.append("sfx.loopability >= ?")
            params.append(float(min_loopability))
        if tonal:
            where.append("sfx.spectral_flatness <= ?")
            params.append(TONAL_MAX_FLATNESS)
        if noisy:
            where.append("sfx.spectral_flatness >= ?")
            params.append(NOISY_MIN_FLATNESS)
        if library:
            where.append("(LOWER(sfx.library) LIKE ? OR LOWER(sfx.publisher) LIKE ?)")
            pat = "%" + library.strip().lower() + "%"
            params.extend([pat, pat])
        if catid:
            where.append("LOWER(sfx.ucs_catid) LIKE ?")
            params.append(catid.strip().lower() + "%")

        seed = _find_seed_row(conn, like) if like else None
        if seed is not None and not include_self:
            where.append("sfx.id != ?")
            params.append(seed["id"])

        select_cols = "sfx.*, bm25(sfx_fts) AS fts_rank" if fts_query else "sfx.*, NULL AS fts_rank"
        sql = "SELECT %s FROM sfx %s" % (select_cols, " ".join(joins))
        if where:
            sql += " WHERE " + " AND ".join(where)

        if seed is None:
            if fts_query:
                sql += " ORDER BY fts_rank ASC, sfx.path ASC"
            else:
                sql += " ORDER BY sfx.path ASC"
            sql += " LIMIT ?"
            params.append(int(k))
            rows = _run_query(conn, sql, params)
            return [_row_to_result(r, rank=r["fts_rank"]) for r in rows]

        # --like: standardize over the full DB's numeric features, then rank candidates by Euclidean distance
        cols_sql = ", ".join(LIKE_FEATURES)
        all_rows = conn.execute("SELECT %s FROM sfx" % cols_sql).fetchall()
        mat = np.array([[float(r[c]) for c in LIKE_FEATURES] for r in all_rows], dtype=np.float64)
        means = mat.mean(axis=0)
        stds = mat.std(axis=0)
        stds = np.where(stds < 1e-12, 1.0, stds)

        seed_vec = (np.array([float(seed[c]) for c in LIKE_FEATURES], dtype=np.float64) - means) / stds

        cand_rows = _run_query(conn, sql, params)
        if not cand_rows:
            return []
        cand_mat = np.array([[float(r[c]) for c in LIKE_FEATURES] for r in cand_rows], dtype=np.float64)
        cand_z = (cand_mat - means) / stds
        dists = np.linalg.norm(cand_z - seed_vec, axis=1)

        order = sorted(range(len(cand_rows)), key=lambda i: (float(dists[i]), cand_rows[i]["path"]))
        results = []
        for idx in order[:int(k)]:
            r = cand_rows[idx]
            results.append(_row_to_result(r, distance=dists[idx], rank=r["fts_rank"]))
        return results
    finally:
        conn.close()


# ---------------------------------------------------------------- CLI

def _format_table(results):
    if not results:
        return "(no matches)"
    has_dist = any("distance" in r for r in results)
    lines = []
    header = (
        "dist   " if has_dist else ""
    ) + "dur_s  lufs   peak   atk_ms dec_ms cent_hz flat  loop  library | path"
    lines.append(header)
    lines.append("-" * len(header))
    for r in results:
        prefix = ("%6.3f " % r["distance"]) if has_dist else ""
        lines.append(
            "%s%6.2f %6.1f %6.1f %6.1f %6.1f %7.0f %5.3f %5.3f %s | %s"
            % (
                prefix,
                r["duration_s"],
                r["lufs"],
                r["peak_dbfs"],
                r["attack_ms"],
                r["decay_ms"],
                r["centroid_hz"],
                r["spectral_flatness"],
                r["loopability"],
                r["library"] or "-",
                r["path"],
            )
        )
    return "\n".join(lines)


def _positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def build_parser():
    p = argparse.ArgumentParser(
        prog="sfx_index.py",
        description="Index and search a local SFX sample library with SQLite FTS5 + plain DSP features.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("build", help="Walk a sample library (read-only) and build/update the SQLite index.")
    pb.add_argument("library_dir", help="Root folder containing .wav/.ogg/.flac files.")
    pb.add_argument("--db", required=True, help="Output SQLite index path.")
    pb.add_argument(
        "--tracklist",
        action="append",
        default=[],
        help="Optional CSV tracklist (e.g. Sonniss spreadsheet exported as CSV) to join by filename. Repeatable.",
    )
    pb.add_argument("--quiet", action="store_true", help="Suppress per-file error output.")

    ps = sub.add_parser("search", help="Search the SFX index by text, numeric filters, and --like similarity.")
    ps.add_argument("--db", required=True, help="SQLite index path.")
    ps.add_argument("--text", default=None, help="FTS5 search query across all text fields.")
    ps.add_argument("--min-dur", type=float, default=None, help="Minimum duration in seconds.")
    ps.add_argument("--max-dur", type=float, default=None, help="Maximum duration in seconds.")
    ps.add_argument("--min-attack-ms", type=float, default=None, help="Minimum attack time (10%%->90%%) in ms.")
    ps.add_argument("--max-attack-ms", type=float, default=None, help="Maximum attack time (10%%->90%%) in ms.")
    ps.add_argument("--min-decay-ms", type=float, default=None, help="Minimum decay time (peak->-30 dB) in ms.")
    ps.add_argument("--max-decay-ms", type=float, default=None, help="Maximum decay time (peak->-30 dB) in ms.")
    ps.add_argument("--centroid-above", type=float, default=None, help="Minimum spectral centroid in Hz.")
    ps.add_argument("--centroid-below", type=float, default=None, help="Maximum spectral centroid in Hz.")
    ps.add_argument("--min-lufs", type=float, default=None, help="Minimum integrated loudness (LUFS approx).")
    ps.add_argument("--max-lufs", type=float, default=None, help="Maximum integrated loudness (LUFS approx).")
    ps.add_argument("--min-loopability", type=float, default=None, help="Minimum loopability score (0..1).")
    tone_group = ps.add_mutually_exclusive_group()
    tone_group.add_argument("--tonal", action="store_true", help="Filter to tonal sounds (low spectral flatness).")
    tone_group.add_argument("--noisy", action="store_true", help="Filter to noisy sounds (high spectral flatness).")
    ps.add_argument("--library", default=None, help="Case-insensitive substring match on library or publisher.")
    ps.add_argument("--catid", default=None, help="Case-insensitive prefix match on UCS CatID.")
    ps.add_argument("--like", default=None, help="Find nearest sounds by standardized feature distance to this path or sha256.")
    ps.add_argument("--k", type=_positive_int, default=20, help="Maximum number of results to return (default 20).")
    ps.add_argument("--include-self", action="store_true", help="Include the --like seed file itself in results.")
    ps.add_argument("--json", dest="as_json", action="store_true", help="Output JSON instead of a table.")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # file names are not always in the console code page
        sys.stdout.reconfigure(errors="replace")
    try:
        if args.cmd == "build":
            stats = build_index(
                args.library_dir,
                args.db,
                tracklist_paths=args.tracklist,
                quiet=args.quiet,
            )
            if not args.quiet:
                print(
                    "indexed=%d skipped=%d updated_tracklist=%d errors=%d db=%s"
                    % (stats["indexed"], stats["skipped"], stats["updated_tracklist"], stats["errors"], args.db)
                )
            return 0

        if args.cmd == "search":
            results = search_index(
                args.db,
                text=args.text,
                min_dur=args.min_dur,
                max_dur=args.max_dur,
                min_attack_ms=args.min_attack_ms,
                max_attack_ms=args.max_attack_ms,
                min_decay_ms=args.min_decay_ms,
                max_decay_ms=args.max_decay_ms,
                centroid_above=args.centroid_above,
                centroid_below=args.centroid_below,
                min_lufs=args.min_lufs,
                max_lufs=args.max_lufs,
                min_loopability=args.min_loopability,
                tonal=args.tonal,
                noisy=args.noisy,
                library=args.library,
                catid=args.catid,
                like=args.like,
                k=args.k,
                include_self=args.include_self,
            )
            if args.as_json:
                print(json.dumps(results, indent=2, ensure_ascii=False))
            else:
                print(_format_table(results))
            return 0
    except (IndexError_, OSError, sqlite3.Error) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
