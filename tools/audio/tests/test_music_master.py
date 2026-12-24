"""Music mastering (tools/audio/music_master.py): loudness, true peak, the optional band cut.
Ported from Metal Clash; the targets come from data/music/targets.json. How-to: docs/audio/music-pipeline.md."""
import json
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import music_master as mm  # noqa: E402

RATE = mm.RATE


def sine(freq, amp, seconds=4.0, phase=0.0):
    t = np.arange(int(seconds * RATE)) / RATE
    x = amp * np.sin(2 * np.pi * freq * t + phase)
    return np.stack([x, x], axis=1)


def music_like(seconds=6.0, amp=0.2):
    rng = np.random.default_rng(11)
    x = rng.standard_normal((int(seconds * RATE), 2))
    spec = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1.0 / RATE)
    x = np.fft.irfft(spec / np.maximum(f, 30.0)[:, None] ** 0.5, n=len(x), axis=0)  # pink-ish
    return x * amp / np.abs(x).max()


BAND = {"lo_hz": 1200.0, "hi_hz": 4000.0, "cut_db": 3.0}


def tv(band=False, loudness=-18.0):
    """Targets for the tests: fixed numbers, so a change to data/music/targets.json does not move them."""
    t = {"loudness": loudness, "tolerance": 1.0, "true_peak": -1.0, "band": None, "band_cut": 0.0}
    if band:
        t["band"], t["band_cut"] = (BAND["lo_hz"], BAND["hi_hz"]), BAND["cut_db"]
    return t


def write_targets(root, **changes):
    t = {"status": "test", "loudness_lufs": -18.0, "loudness_tolerance_lu": 1.0, "true_peak_dbtp": -1.0,
         "band_cut": None}
    t.update(changes)
    os.makedirs(os.path.join(str(root), "data", "music"), exist_ok=True)
    with open(os.path.join(str(root), "data", "music", "targets.json"), "w", encoding="utf-8") as f:
        json.dump(t, f)
    return str(root)


def test_the_repo_targets_load_and_are_sane():
    t = mm.targets()
    assert t["true_peak"] == -1.0 and t["tolerance"] > 0 and -30.0 < t["loudness"] < -5.0
    assert t["band"] is None  # Heart of Virtue has no band cut
    with open(os.path.join(mm.ROOT, "data", "music", "targets.json"), encoding="utf-8") as f:
        raw = json.load(f)
    assert raw["loudness_lufs"] * 2 == round(raw["loudness_lufs"] * 2)  # rounded to 0.5 LU
    assert raw["status"] and set(raw["notes"]) >= {"loudness_lufs", "true_peak_dbtp"}  # each number says where it is from


def test_targets_with_and_without_a_band_cut(tmp_path):
    assert mm.targets(write_targets(tmp_path / "a")) == tv()
    assert mm.targets(write_targets(tmp_path / "b", band_cut=BAND)) == tv(band=True)
    assert mm.targets(write_targets(tmp_path / "c", band_cut=BAND))["band"] == (1200.0, 4000.0)


@pytest.mark.parametrize("changes", [{"band_cut": {"lo_hz": 4000, "hi_hz": 1200, "cut_db": 3}},
                                     {"band_cut": {"lo_hz": 1200, "hi_hz": 4000}}, {"loudness_lufs": "loud"}])
def test_bad_targets_are_refused(tmp_path, changes):
    with pytest.raises(mm.MasterError):
        mm.targets(write_targets(tmp_path, **changes))


def test_missing_targets_are_refused(tmp_path):
    with pytest.raises(mm.MasterError, match="targets"):
        mm.targets(str(tmp_path))


def test_without_a_band_cut_the_step_is_skipped_and_the_spectrum_is_untouched():
    x = music_like()
    y, rep = mm.master(x, tv())
    assert len(rep["steps"]) == 1 and rep["steps"][0].startswith("gain") and rep["targets"]["band_cut"] is None
    gain = 10.0 ** (rep["gain_db"] / 20.0)
    # one gain and the 16-bit rounding, nothing else (the report rounds the gain to 0.001 dB)
    assert np.abs(y - x * gain).max() <= 1.5 / 32767.0
    assert abs(rep["after"]["lufs"] - (-18.0)) <= 0.1


def test_loudness_of_a_reference_tone():
    # BS.1770: a 997 Hz sine at -20 dBFS peak in both channels reads -20.0 LKFS
    assert abs(mm.integrated_lufs(sine(997.0, 0.1)) - (-20.0)) < 0.1
    assert abs(mm.integrated_lufs(sine(997.0, 0.05)) - (-26.02)) < 0.1


def test_silence_does_not_lower_the_reading():
    tone = sine(997.0, 0.1)
    padded = np.concatenate([tone, np.zeros((4 * RATE, 2)), tone])
    # ungated, a file that is one third silence would read 1.8 LU lower; the gates leave only the block edges
    assert abs(mm.integrated_lufs(padded) - mm.integrated_lufs(tone)) < 0.3


def test_low_tones_weigh_less_than_mid_tones():
    assert mm.integrated_lufs(sine(50.0, 0.1)) < mm.integrated_lufs(sine(997.0, 0.1)) - 4.0


def test_true_peak_sees_between_the_samples():
    x = sine(RATE / 4.0, 1.0, 1.0, phase=np.pi / 4)  # every sample sits at 0.707 of the real peak
    assert abs(20 * np.log10(np.abs(x).max()) - (-3.01)) < 0.05
    assert abs(mm.true_peak_db(x)) < 0.1
    assert abs(mm.true_peak_db(sine(440.0, 0.5, 1.0)) - (-6.02)) < 0.05


def test_the_band_cut_takes_the_tuned_amount_out_of_the_band_only():
    t = tv(band=True)
    lo, hi = t["band"]
    mid = (lo * hi) ** 0.5
    for freq, want in ((mid, -t["band_cut"]), (lo * 1.15, -t["band_cut"]), (hi / 1.15, -t["band_cut"]),
                       (lo / 2.5, 0.0), (hi * 2.5, 0.0), (80.0, 0.0)):
        x = sine(freq, 0.2, 2.0)
        y = mm.band_cut(x, lo, hi, t["band_cut"])
        got = 20 * np.log10(np.sqrt((y[RATE // 2:-RATE // 2] ** 2).mean()) / np.sqrt((x ** 2).mean()))
        assert abs(got - want) < 0.15, "%.0f Hz: %.2f dB" % (freq, got)


def test_master_hits_the_loudness_target_and_cuts_the_band():
    t = tv(band=True)
    x = music_like()
    y, rep = mm.master(x, t)
    assert abs(rep["after"]["lufs"] - t["loudness"]) <= 0.1
    assert rep["after"]["true_peak_dbtp"] <= t["true_peak"]
    lo, hi = t["band"]
    in_band = mm.band_level_db(y, lo * 1.2, hi / 1.2) - mm.band_level_db(x, lo * 1.2, hi / 1.2)
    below = mm.band_level_db(y, 60, lo / 2.5) - mm.band_level_db(x, 60, lo / 2.5)
    assert abs((in_band - below) - (-t["band_cut"])) < 0.2
    assert len(rep["steps"]) == 2 and np.allclose(y * 32767.0, np.round(y * 32767.0))
    assert rep["targets"]["band_cut"] == BAND


def test_master_is_one_gain_no_limiter():
    x = music_like()
    quiet, _r1 = mm.master(x * 0.25, tv())
    loud, _r2 = mm.master(x, tv())
    assert np.abs(quiet - loud).max() < 2.5 / 32767.0  # the same result whatever the input level


def test_master_refuses_a_result_over_the_true_peak_cap():
    t = tv()
    x = np.zeros((6 * RATE, 2))
    x[::RATE // 4] = 0.9  # clicks: a very high peak for very little loudness
    with pytest.raises(mm.MasterError, match="true peak"):
        mm.master(x, t)


def test_a_loud_target_under_the_cap_is_refused_not_limited():
    """The proposed Heart of Virtue numbers are loud: a render with strong peaks cannot reach them."""
    with pytest.raises(mm.MasterError, match="no limiter"):
        mm.master(music_like(), tv(loudness=-6.0))


def test_the_command_writes_the_file_and_its_record(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mm, "ROOT", write_targets(tmp_path / "root"))
    src, out = str(tmp_path / "in.wav"), str(tmp_path / "out.wav")
    with open(src, "wb") as f:
        f.write(mm.me.wav_bytes(music_like()))
    assert mm.main(["master", src, "--out", out]) == 0
    with open(out + ".master.json", encoding="utf-8") as f:
        rec = json.load(f)
    assert rec["sha256"] == mm.me.sha256_file(out) and rec["source"]["sha256"] == mm.me.sha256_file(src)
    assert abs(mm.integrated_lufs(mm.me.load_audio(out)) - (-18.0)) <= 1.0
    with open(out, "rb") as f:
        first = f.read()
    assert mm.main(["master", src, "--out", out]) == 0
    with open(out, "rb") as f:
        assert f.read() == first
    capsys.readouterr()
    assert mm.main(["measure", out, src]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2 and "LUFS integrated" in lines[0] and "dBTP" in lines[1]


def test_the_command_refuses_without_targets(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mm, "ROOT", str(tmp_path))
    src = str(tmp_path / "in.wav")
    with open(src, "wb") as f:
        f.write(mm.me.wav_bytes(music_like()))
    assert mm.main(["master", src, "--out", str(tmp_path / "out.wav")]) == 2
    assert "targets" in capsys.readouterr().err and not os.path.exists(str(tmp_path / "out.wav"))
