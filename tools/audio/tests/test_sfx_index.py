"""Tests for tools/audio/sfx_index.py (synthetic audio only; never touches any real sample library)."""
import csv
import json
import os
import sqlite3
import struct
import subprocess
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import sfx_index as si  # noqa: E402


# ---------------------------------------------------------------- synthetic audio helpers

def _chunk(fourcc, payload):
    pad = b"\x00" if (len(payload) & 1) else b""
    return fourcc + struct.pack("<I", len(payload)) + payload + pad


def write_wav(path, x, sr=48000, info=None, bext_desc=None, bext_orig=None, ixml=None):
    """Write a synthetic 16-bit PCM WAV with optional LIST/INFO, bext and iXML chunks."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim == 1:
        channels = 1
        pcm = np.clip(np.round(arr * 32767.0), -32768, 32767).astype("<i2").tobytes()
    else:
        channels = arr.shape[1]
        pcm = np.clip(np.round(arr * 32767.0), -32768, 32767).astype("<i2").tobytes()

    fmt_body = struct.pack(
        "<HHIIHH",
        1,  # PCM
        channels,
        sr,
        sr * channels * 2,
        channels * 2,
        16,
    )
    chunks = [_chunk(b"fmt ", fmt_body)]

    if bext_desc is not None or bext_orig is not None:
        desc_b = (bext_desc or "").encode("utf-8")[:256].ljust(256, b"\x00")
        orig_b = (bext_orig or "").encode("utf-8")[:32].ljust(32, b"\x00")
        ref_b = b"SYNTH001".ljust(32, b"\x00")
        rest = b"\x00" * (602 - 320)
        chunks.append(_chunk(b"bext", desc_b + orig_b + ref_b + rest))

    if info:
        sub = b"".join(
            _chunk(k.encode("ascii")[:4].ljust(4, b" "), v.encode("utf-8") + b"\x00")
            for k, v in info.items()
        )
        chunks.append(_chunk(b"LIST", b"INFO" + sub))

    if ixml is not None:
        chunks.append(_chunk(b"iXML", ixml.encode("utf-8") + b"\x00"))

    chunks.append(_chunk(b"data", pcm))
    body = b"WAVE" + b"".join(chunks)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", len(body)) + body)


def write_ffmpeg_encoded(path, x, sr=48000, codec="libvorbis", metadata=None):
    """Encode a synthetic numpy array to OGG or FLAC via ffmpeg with optional Vorbis comments."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pcm = np.asarray(x, dtype="<f4").tobytes()
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "-",
        "-c:a", codec,
    ]
    for k, v in (metadata or {}).items():
        cmd.extend(["-metadata", "%s=%s" % (k, v)])
    cmd.append(path)
    subprocess.run(cmd, input=pcm, capture_output=True, check=True)


def make_sine(freq, dur_s=0.6, amp=0.5, sr=48000):
    t = np.arange(int(round(dur_s * sr))) / sr
    return amp * np.sin(2.0 * np.pi * freq * t)


def make_noise(dur_s=0.6, amp=0.4, sr=48000, seed=7):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(int(round(dur_s * sr)))
    return x * (amp / max(float(np.max(np.abs(x))), 1e-9))


def make_click(dur_s=0.5, decay_tau=0.015, lead_s=0.05, amp=0.8, sr=48000):
    n = int(round(dur_s * sr))
    x = np.zeros(n, dtype=np.float64)
    start = int(round(lead_s * sr))
    t = np.arange(n - start) / sr
    x[start:] = amp * np.exp(-t / decay_tau) * np.sin(2.0 * np.pi * 1200.0 * t)
    return x


def make_swell(dur_s=0.6, ramp_s=0.35, amp=0.6, sr=48000):
    n = int(round(dur_s * sr))
    t = np.arange(n) / sr
    env = np.clip(t / ramp_s, 0.0, 1.0)
    # Short fade-out at tail so peak is clearly after the ramp
    tail = np.clip((dur_s - t) / 0.05, 0.0, 1.0)
    return amp * env * tail * np.sin(2.0 * np.pi * 600.0 * t)


def make_chirp(f0=300.0, f1=4000.0, dur_s=0.6, amp=0.5, sr=48000):
    n = int(round(dur_s * sr))
    freqs = np.geomspace(f0, f1, n)
    phase = 2.0 * np.pi * np.cumsum(freqs) / sr
    return amp * np.sin(phase)


@pytest.fixture(scope="module")
def synthetic_library(tmp_path_factory):
    """Build a small synthetic SFX library on disk with WAV, OGG, FLAC and tracklist CSV."""
    tmp_path = tmp_path_factory.mktemp("sfx_index_lib")
    lib = tmp_path / "sfx_lib"

    # 1. Pure 1000 Hz sine loop (tonal, mid-band, high loopability) with UCS CatID + bext + INFO + iXML
    write_wav(
        str(lib / "Sonniss GDC 2020" / "SoundBits - Alarms" / "ALRMKlax_Emergency_Klaxon_01.wav"),
        make_sine(1000.0, dur_s=0.8, amp=0.5),
        sr=48000,
        info={"INAM": "Emergency Klaxon Warning", "IKEY": "alarm, siren, red alert"},
        bext_desc="Heavy industrial klaxon alarm horn for reactor overheat",
        bext_orig="SoundBits",
        ixml=(
            "<BWFXML><USER><KEYWORDS>klaxon, emergency, warning</KEYWORDS>"
            "<DESCRIPTION>Loud tonal alert</DESCRIPTION></USER></BWFXML>"
        ),
    )

    # 2. Nearly identical 1050 Hz sine loop (for --like nearest-neighbor check)
    write_wav(
        str(lib / "Sonniss GDC 2020" / "SoundBits - Alarms" / "ALRMKlax_Backup_Tone_02.wav"),
        make_sine(1050.0, dur_s=0.8, amp=0.5),
        sr=48000,
    )

    # 3. White noise (noisy, bright centroid, high band share)
    write_wav(
        str(lib / "Boom Library - SciFi" / "Weapons" / "steam_hiss_white_01.wav"),
        make_noise(dur_s=0.6, amp=0.4, seed=42),
        sr=48000,
    )

    # 4. Fast click with short decay (fast attack, short decay, low loopability)
    write_wav(
        str(lib / "Kenney" / "Impact Sounds" / "Audio" / "metalClick_000.wav"),
        make_click(dur_s=0.5, decay_tau=0.012, lead_s=0.05, amp=0.8),
        sr=44100,
    )

    # 5. Slow swell (slow attack, low loopability)
    write_wav(
        str(lib / "Kenney" / "SciFi Pack" / "Audio" / "plasma_swell_01.wav"),
        make_swell(dur_s=0.6, ramp_s=0.35, amp=0.6),
        sr=48000,
    )

    # 6. Low-frequency bass tone (120 Hz, stereo 44.1 kHz, long decay)
    bass_mono = make_sine(120.0, dur_s=1.2, amp=0.5, sr=44100)
    bass_stereo = np.stack([bass_mono, bass_mono], axis=1)
    write_wav(
        str(lib / "Reactor Audio - SubBass" / "MECH_Reactor_Hum_01.wav"),
        bass_stereo,
        sr=44100,
    )

    # 7. High-frequency chirp (non-loopable despite constant amplitude because spectrum changes)
    write_wav(
        str(lib / "Boom Library - SciFi" / "Telemetry" / "telemetry_chirp_01.wav"),
        make_chirp(300.0, 6000.0, dur_s=0.6, amp=0.5),
        sr=48000,
    )

    # 8. OGG with Vorbis comments
    write_ffmpeg_encoded(
        str(lib / "Kenney" / "UI Audio" / "Audio" / "ui_radar_ping.ogg"),
        make_sine(2200.0, dur_s=0.4, amp=0.4),
        sr=48000,
        codec="libvorbis",
        metadata={"title": "Radar Ping Beep", "comment": "Crisp sonar ping for HUD lock"},
    )

    # 9. FLAC with Vorbis comments (short high-freq tone)
    write_ffmpeg_encoded(
        str(lib / "StudioX" / "Electronics" / "high_spark_8k.flac"),
        make_sine(8000.0, dur_s=0.5, amp=0.4),
        sr=48000,
        codec="flac",
        metadata={"title": "High Frequency Spark", "genre": "Sci-Fi"},
    )

    # Tracklist CSV (with a leading banner row like exported spreadsheets often have)
    tl_path = tmp_path / "sonniss_tracklist.csv"
    with open(tl_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Sonniss GDC Tracklist Export"])
        w.writerow(["Filename", "Description", "Category", "Library", "Publisher"])
        w.writerow([
            "ALRMKlax_Backup_Tone_02.wav",
            "Cockpit meltdown klaxon buzzer",
            "Alarms",
            "Alarms",
            "SoundBits",
        ])
        w.writerow([
            "steam_hiss_white_01",
            "Pressurized hydraulic vent discharge",
            "Steam",
            "SciFi",
            "Boom Library",
        ])

    return {"lib": lib, "tracklist": tl_path}


@pytest.fixture(scope="module")
def built_index(synthetic_library, tmp_path_factory):
    """Pre-built SQLite index over synthetic_library for read-only search and --like tests."""
    db = tmp_path_factory.mktemp("sfx_index_db") / "sfx.sqlite"
    stats = si.build_index(
        str(synthetic_library["lib"]),
        str(db),
        tracklist_paths=[str(synthetic_library["tracklist"])],
        quiet=True,
    )
    assert stats["indexed"] == 9
    assert stats["errors"] == 0
    return {"lib": synthetic_library["lib"], "db": db, "tracklist": synthetic_library["tracklist"]}


# ---------------------------------------------------------------- unit tests: DSP & parsers

def test_ucs_catid_and_folder_parsing():
    assert si.extract_ucs_catid("ALRMKlax_Emergency_01") == "ALRMKlax"
    assert si.extract_ucs_catid("MECHServ-Heavy_Arm_02") == "MECHServ"
    assert si.extract_ucs_catid("MECH_Reactor_Hum_01") == "MECH"
    assert si.extract_ucs_catid("impactMetal_000") == ""
    assert si.extract_ucs_catid("Klaxon_01") == ""
    assert si.extract_ucs_catid("BOOM_01") == ""

    pub, lib, _ = si.parse_library_publisher("Sonniss GDC 2020/SoundBits - Alarms/Klaxon/a.wav", "/root")
    assert (pub, lib) == ("SoundBits", "Alarms")

    pub, lib, _ = si.parse_library_publisher("Kenney/Impact Sounds/Audio/metalClick_000.wav", "/root")
    assert (pub, lib) == ("Kenney", "Impact Sounds")

    pub, lib, _ = si.parse_library_publisher("Boom Library - SciFi/Weapons/hiss.wav", "/root")
    assert (pub, lib) == ("Boom Library", "SciFi")


def test_dsp_features_rank_correctly():
    sine_lo = si.analyze_samples(make_sine(120.0, dur_s=0.8, amp=0.5))
    sine_mid = si.analyze_samples(make_sine(1000.0, dur_s=0.8, amp=0.5))
    sine_hi = si.analyze_samples(make_sine(8000.0, dur_s=0.8, amp=0.5))
    sine_quiet = si.analyze_samples(make_sine(1000.0, dur_s=0.8, amp=0.25))
    noise = si.analyze_samples(make_noise(dur_s=0.8, amp=0.4))
    click_fast = si.analyze_samples(make_click(dur_s=0.5, decay_tau=0.012, lead_s=0.05))
    click_long = si.analyze_samples(make_click(dur_s=1.0, decay_tau=0.18, lead_s=0.05))
    swell = si.analyze_samples(make_swell(dur_s=0.6, ramp_s=0.35))
    chirp = si.analyze_samples(make_chirp(300.0, 6000.0, dur_s=0.6))
    silence = si.analyze_samples(np.zeros(4800, dtype=np.float64))

    # Tonality: sine is tonal (low flatness), noise is noisy (high flatness)
    assert sine_mid["spectral_flatness"] < 0.05
    assert noise["spectral_flatness"] > 0.35
    assert sine_mid["spectral_flatness"] < noise["spectral_flatness"]

    # Attack: click is fast, swell is slow
    assert click_fast["attack_ms"] < 10.0
    assert swell["attack_ms"] > 180.0
    assert click_fast["attack_ms"] < swell["attack_ms"]

    # Decay: short exponential decay < long exponential decay
    assert click_fast["decay_ms"] < 80.0
    assert click_long["decay_ms"] > 350.0
    assert click_fast["decay_ms"] < click_long["decay_ms"]

    # Centroid & band energy shares
    assert sine_lo["centroid_hz"] < 200.0
    assert 900.0 < sine_mid["centroid_hz"] < 1100.0
    assert 7500.0 < sine_hi["centroid_hz"] < 8500.0
    assert sine_lo["centroid_hz"] < sine_mid["centroid_hz"] < sine_hi["centroid_hz"]
    assert sine_lo["band_low"] > 0.90
    assert sine_mid["band_mid"] > 0.90
    assert sine_hi["band_high"] > 0.90
    assert abs((noise["band_low"] + noise["band_mid"] + noise["band_high"]) - 1.0) < 0.01

    # Loudness & peak scale with amplitude (~6 dB per 2x)
    assert abs((sine_mid["peak_dbfs"] - sine_quiet["peak_dbfs"]) - 6.02) < 0.2
    assert abs((sine_mid["lufs"] - sine_quiet["lufs"]) - 6.02) < 0.2

    # Loopability: steady sine loop & steady noise loop beat click, swell, and pitch chirp
    assert sine_mid["loopability"] > 0.85
    assert noise["loopability"] > 0.65
    assert click_fast["loopability"] < 0.10
    assert swell["loopability"] < 0.15
    assert chirp["loopability"] < 0.20

    # Silence produces finite safe defaults
    assert silence["peak_dbfs"] == -120.0
    assert silence["lufs"] == -120.0
    assert silence["centroid_hz"] == 0.0


def test_wav_chunk_parser_reads_info_bext_ixml(tmp_path):
    p = str(tmp_path / "meta_test.wav")
    write_wav(
        p,
        make_sine(440.0, dur_s=0.2),
        sr=44100,
        info={"INAM": "Servo Whir", "ICMT": "Hydraulics test"},
        bext_desc="Arm actuator motor whirr",
        bext_orig="FoundryLab",
        ixml="<BWFXML><USER><KEYWORDS>servo, hydraulic, mech</KEYWORDS><CATID>MECHServ</CATID></USER></BWFXML>",
    )
    info = si.parse_wav_info(p)
    assert info["sample_rate"] == 44100
    assert info["channels"] == 1
    assert info["tags"]["info_inam"] == "Servo Whir"
    assert info["tags"]["info_icmt"] == "Hydraulics test"
    assert info["tags"]["bext_description"] == "Arm actuator motor whirr"
    assert info["tags"]["bext_originator"] == "FoundryLab"
    assert "hydraulic" in info["tags"]["ixml_keywords"]
    assert info["tags"]["ixml_catid"] == "MECHServ"


# ---------------------------------------------------------------- integration tests: build, incremental, search

def test_build_incremental_skip_and_tracklist_update(synthetic_library, tmp_path, monkeypatch):
    lib = str(synthetic_library["lib"])
    db = str(tmp_path / "inc.sqlite")
    tl = str(synthetic_library["tracklist"])

    # First build without tracklist
    s1 = si.build_index(lib, db, quiet=True)
    assert s1["indexed"] == 9
    assert s1["skipped"] == 0
    assert s1["errors"] == 0

    # Verify original sample_rate & channels preserved for stereo 44.1 kHz WAV
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM sfx WHERE filename = 'MECH_Reactor_Hum_01.wav'").fetchone()
    conn.close()
    assert row["sample_rate"] == 44100
    assert row["channels"] == 2
    assert row["ucs_catid"] == "MECH"
    assert row["publisher"] == "Reactor Audio"
    assert row["library"] == "SubBass"

    # Second build must skip all 9 files without calling ffmpeg decode
    def fail_decode(*_args, **_kwargs):
        raise AssertionError("incremental build should not re-decode unchanged sha256")

    monkeypatch.setattr(si, "decode_mono_float", fail_decode)
    s2 = si.build_index(lib, db, quiet=True)
    assert s2["indexed"] == 0
    assert s2["skipped"] == 9
    assert s2["errors"] == 0

    # Incremental build WITH tracklist updates tracklist metadata without re-decoding audio
    s3 = si.build_index(lib, db, tracklist_paths=[tl], quiet=True)
    assert s3["indexed"] == 0
    assert s3["skipped"] == 9
    assert s3["updated_tracklist"] == 2

    # Tracklist words are now searchable in FTS5
    res = si.search_index(db, text="meltdown buzzer")
    assert [os.path.basename(r["path"]) for r in res] == ["ALRMKlax_Backup_Tone_02.wav"]

    res_vent = si.search_index(db, text="hydraulic vent")
    assert [os.path.basename(r["path"]) for r in res_vent] == ["steam_hiss_white_01.wav"]


def test_incremental_reindexes_modified_file_and_handles_corrupt(tmp_path):
    lib = tmp_path / "mut_lib"
    db = str(tmp_path / "mut.sqlite")
    wav_path = str(lib / "PackA" / "tone.wav")
    bad_path = str(lib / "PackA" / "corrupt.wav")

    write_wav(wav_path, make_sine(500.0, dur_s=0.3), sr=48000)
    with open(bad_path, "wb") as f:
        f.write(b"NOT_A_VALID_WAV_FILE")

    s1 = si.build_index(str(lib), db, quiet=True)
    assert s1["indexed"] == 1
    assert s1["errors"] == 1
    r1 = si.search_index(db, text="tone")
    assert 400.0 < r1[0]["centroid_hz"] < 600.0

    # Replace audio content at same path -> new sha256 triggers re-index
    write_wav(wav_path, make_sine(3000.0, dur_s=0.3), sr=48000)
    s2 = si.build_index(str(lib), db, quiet=True)
    assert s2["indexed"] == 1
    assert s2["skipped"] == 0
    assert s2["errors"] == 1
    r2 = si.search_index(db, text="tone")
    assert 2800.0 < r2[0]["centroid_hz"] < 3200.0


def test_fts_search_and_numeric_filters(built_index):
    db = str(built_index["db"])

    # FTS matches WAV bext + INFO + iXML metadata
    klaxon = si.search_index(db, text="klaxon alarm")
    names = [os.path.basename(r["path"]) for r in klaxon]
    assert "ALRMKlax_Emergency_Klaxon_01.wav" in names

    # FTS matches bext description term only present in bext chunk
    overheat = si.search_index(db, text="reactor overheat")
    assert [os.path.basename(r["path"]) for r in overheat] == ["ALRMKlax_Emergency_Klaxon_01.wav"]

    # FTS matches OGG Vorbis comment
    sonar = si.search_index(db, text="sonar ping")
    assert [os.path.basename(r["path"]) for r in sonar] == ["ui_radar_ping.ogg"]

    # FTS matches FLAC metadata with hyphenated query (must not throw FTS5 syntax error)
    scifi = si.search_index(db, text="sci-fi spark")
    assert [os.path.basename(r["path"]) for r in scifi] == ["high_spark_8k.flac"]

    # --tonal vs --noisy
    tonal_names = {os.path.basename(r["path"]) for r in si.search_index(db, tonal=True)}
    noisy_names = {os.path.basename(r["path"]) for r in si.search_index(db, noisy=True)}
    assert "ALRMKlax_Emergency_Klaxon_01.wav" in tonal_names
    assert "steam_hiss_white_01.wav" not in tonal_names
    assert "steam_hiss_white_01.wav" in noisy_names
    assert "ALRMKlax_Emergency_Klaxon_01.wav" not in noisy_names

    # Duration, attack, centroid filters
    short_fast = si.search_index(db, max_dur=0.55, max_attack_ms=15.0)
    assert "metalClick_000.wav" in [os.path.basename(r["path"]) for r in short_fast]
    assert "plasma_swell_01.wav" not in [os.path.basename(r["path"]) for r in short_fast]

    slow_attacks = si.search_index(db, min_attack_ms=150.0)
    assert [os.path.basename(r["path"]) for r in slow_attacks] == ["plasma_swell_01.wav"]

    low_cent = si.search_index(db, centroid_below=500.0)
    assert [os.path.basename(r["path"]) for r in low_cent] == ["MECH_Reactor_Hum_01.wav"]

    loopable = si.search_index(db, min_loopability=0.80)
    loop_names = {os.path.basename(r["path"]) for r in loopable}
    assert "ALRMKlax_Emergency_Klaxon_01.wav" in loop_names
    assert "metalClick_000.wav" not in loop_names
    assert "telemetry_chirp_01.wav" not in loop_names


def test_like_standardized_distance_ordering(built_index):
    db = str(built_index["db"])

    seed_path = str(
        built_index["lib"]
        / "Sonniss GDC 2020"
        / "SoundBits - Alarms"
        / "ALRMKlax_Emergency_Klaxon_01.wav"
    )
    seed_sha = si.sha256_file(seed_path)

    # Query by path
    near_by_path = si.search_index(db, like=seed_path, k=5)
    assert len(near_by_path) == 5
    # Closest sound to 1000 Hz 0.8s sine must be the 1050 Hz 0.8s sine
    assert os.path.basename(near_by_path[0]["path"]) == "ALRMKlax_Backup_Tone_02.wav"
    assert near_by_path[0]["distance"] < near_by_path[1]["distance"]
    # Distances are sorted ascending
    dists = [r["distance"] for r in near_by_path]
    assert dists == sorted(dists)
    # Seed itself is excluded by default
    assert all(r["sha256"] != seed_sha for r in near_by_path)

    # Query by sha256 prefix yields identical ordering
    near_by_sha = si.search_index(db, like=seed_sha[:12], k=5)
    assert [r["path"] for r in near_by_sha] == [r["path"] for r in near_by_path]


def test_cli_json_output_and_library_readonly(synthetic_library, tmp_path, capsys):
    lib = synthetic_library["lib"]
    db = str(tmp_path / "cli.sqlite")
    tl = str(synthetic_library["tracklist"])

    def snapshot_dir(root):
        snap = {}
        for r, _dirs, files in os.walk(root):
            for fn in files:
                fp = os.path.join(r, fn)
                st = os.stat(fp)
                snap[os.path.relpath(fp, root)] = (st.st_size, si.sha256_file(fp))
        return snap

    before = snapshot_dir(lib)

    rc = si.main(["build", str(lib), "--db", db, "--tracklist", tl])
    assert rc == 0
    capsys.readouterr()

    rc = si.main([
        "search", "--db", db,
        "--text", "klaxon",
        "--max-dur", "1.0",
        "--centroid-below", "1500",
        "--tonal",
        "--json",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) >= 1
    first = payload[0]
    for key in (
        "path", "library", "duration_s", "sample_rate", "channels",
        "peak_dbfs", "lufs", "attack_ms", "decay_ms", "centroid_hz",
        "band_low", "band_mid", "band_high", "spectral_flatness", "loopability",
    ):
        assert key in first
    # Never audio samples/bytes
    assert "audio" not in first and "samples" not in first

    # Library directory is strictly untouched (read-only)
    after = snapshot_dir(lib)
    assert after == before
