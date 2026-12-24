"""DSP building blocks (tools/audio/sfx_dsp.py): the SNES pass and the measures the gate tests rely on. Ported from
Metal Clash; the rate here is 44.1 kHz."""
import numpy as np
import sfx_dsp as dsp


def _tone(freq, sec=0.25, amp=0.5):
    t = np.arange(int(sec * dsp.RATE)) / dsp.RATE
    return amp * np.sin(2 * np.pi * freq * t)


def test_brr_round_trip_keeps_a_tone_and_is_deterministic():
    x = _tone(880.0)
    y = dsp.brr_roundtrip(x)
    snr = 10 * np.log10(np.sum(x ** 2) / np.sum((x - y) ** 2))
    assert snr > 30.0
    assert np.array_equal(y, dsp.brr_roundtrip(x))


def test_gaussian_playback_at_16k_storage_removes_the_top_octave():
    x = _tone(11000.0, amp=0.5) + _tone(1000.0, amp=0.5)
    y = dsp.snes_pass(x, {"src_rate": 16000, "brr": False})
    assert dsp.band_share(y, 9000, 16000) < 0.05
    assert dsp.band_share(y, 800, 1200) > 0.9


def test_the_rate_is_44100_and_the_echo_step_is_16_ms():
    assert dsp.RATE == 44100
    assert abs(dsp.ECHO_STEP / dsp.RATE - 0.016) < 1.0 / dsp.RATE


def test_echo_adds_a_tail_in_16ms_steps():
    x = np.zeros(1000)
    x[0] = 1.0
    y = dsp.sdsp_echo(x, delay_steps=2, feedback=0.3, mix=0.5)
    step = dsp.ECHO_STEP
    assert len(y) == 1000 + 2 * step * 4
    assert abs(y[2 * step]) > 0.1 and np.all(np.abs(y[1:2 * step - 4]) < 1e-12)


def test_the_snes_pass_keeps_the_length_and_the_tone_at_its_default_storage_rate():
    x = _tone(1000.0)
    y = dsp.snes_pass(x, {"brr": True})
    assert abs(len(y) - len(x)) <= 2, "the pass resamples to SNES_RATE and back to RATE"
    assert dsp.band_share(y, 800, 1200) > 0.9
    assert dsp.snes_pass(x, None) is x, "snes null = no pass"


def test_normalise_hits_the_target_under_the_peak_ceiling():
    x = _tone(1500.0, amp=0.05)
    y = dsp.normalise(x, -8.0, -1.0, 0.05)
    assert abs(dsp.window_rms_db(y, 0.05) + 8.0) < 0.5
    assert dsp.peak_db(y) <= -1.0


def test_band_share_and_onset():
    x = np.concatenate([np.zeros(64), _tone(2000.0)])
    assert dsp.band_share(x, 1200, 4000) > 0.95
    assert abs(dsp.onset_s(x) - 64 / dsp.RATE) < 2 / dsp.RATE


def test_note_pattern_rests_are_silent():
    L = {"type": "tone", "wave": "square", "dur": 0.44, "seq": [[1500, 0.08], [2100, 0.08], [0, 0.06]],
         "env": {"a": 0.001, "d": 0.01, "s": 1.0, "r": 0.01}}
    _start, sig = dsp.render_layer(L, np.random.default_rng(1), 1.0, 1.0)
    rest = sig[int(0.165 * dsp.RATE):int(0.215 * dsp.RATE)]
    assert np.max(np.abs(rest)) < 1e-9
    assert np.max(np.abs(sig[:int(0.07 * dsp.RATE)])) > 0.9
