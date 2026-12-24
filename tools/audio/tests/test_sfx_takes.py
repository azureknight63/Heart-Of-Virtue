"""Kept takes and designed siblings (docs/audio/sfx-pipeline.md#picks-and-siblings): a developer pick keeps its file
name and bytes when the other seeded takes are dropped, and siblings are added beside it with exact pitch and time
shifts plus a seeded per-layer jitter. Tier 1 siblings keep their pitch; exact-length cues keep their length.
Ported from Metal Clash, whose tests used its railgun family; here a small synthetic family stands in, with its cues
added to the config in memory (nothing is written)."""
import copy
import json

import pytest
import sfx_render as rnd

BODY = [{"type": "noise", "dur": 0.02, "filter": {"type": "hp", "f0": 2500, "q": 0.7}, "env": {"decay": 0.005}},
        {"type": "tone", "wave": "sine", "dur": 0.2, "f0": 300, "f1": 150, "env": {"decay": 0.05, "a": 0.001}}]
TIERS = {"t_hit": 2, "t_hit_far": 2, "t_warn": 1, "t_exact": 2, "t_loop": 3}


def _family(cue=None, **variation_keys):
    """The synthetic family, with one cue's take plan changed."""
    fam = {"family": "t", "_path": "data/sfx/t.json", "kit": {}, "cues": {
        "t_hit": {"variations": {"seeds": [11, 12, 13], "pitch_semi": 1.0, "dur_pct": 5}, "snes": None,
                  "layers": copy.deepcopy(BODY)},
        "t_hit_far": {"far_of": "t_hit"},
        "t_warn": {"variations": {"seeds": [21, 22, 23], "pitch_semi": 0, "dur_pct": 5}, "snes": None,
                   "layers": [{"type": "tone", "wave": "square", "dur": 0.3, "f0": 2000,
                               "env": {"a": 0.001, "d": 0.01, "s": 1.0, "r": 0.01}}]},
        "t_exact": {"variations": {"seeds": [31, 32, 33], "pitch_semi": 1.0, "dur_pct": 0}, "length": 0.4,
                    "snes": None, "layers": copy.deepcopy(BODY)},
        "t_loop": {"variations": {"seeds": [41]}, "loop": 0.5, "loop_xfade": 0.04, "snes": None,
                   "layers": [{"type": "tone", "wave": "sine", "dur": 0.54, "f0": 200,
                               "env": {"a": 0.0, "d": 0.01, "s": 1.0, "r": 0.0}}]}}}
    if cue:
        fam["cues"][cue]["variations"].update(variation_keys)
    return fam


def _ctx():
    ctx = rnd.make_ctx()
    ctx["config"]["cues"] = {cue: {"tier": tier} for cue, tier in TIERS.items()}
    return ctx


def _render(fam, cue):
    return rnd.render_all({"t": fam}, only_cue=cue, ctx=_ctx())


SIB = {"take": 3, "seed": 99, "pitch_semi": -2.0, "dur_pct": 10,
       "jitter": {"gain_db": 3, "filter_pct": 20, "decay_pct": 30}}


def test_the_default_plan_is_every_seed():
    assert rnd.take_plan({"seeds": [5, 6, 7]}) == [(0, 5, None), (1, 6, None), (2, 7, None)]


def test_take_0_is_the_recipe_and_the_others_are_shifted():
    out = _render(_family(), "t_hit")
    jit = [json.loads(out["t_hit/t_hit_v%d.wav.provenance.json" % k])["jitter"] for k in range(3)]
    assert jit[0] == {"pitch": 1.0, "tscale": 1.0}
    assert jit[1]["pitch"] != 1.0 and jit[2]["pitch"] != jit[1]["pitch"]
    assert len({out["t_hit/t_hit_v%d.wav" % k] for k in range(3)}) == 3


def test_a_kept_take_keeps_its_name_and_bytes():
    full = _render(_family(), "t_hit")
    out = _render(_family("t_hit", keep=[2]), "t_hit")
    wavs = sorted(rel for rel in out if rel.endswith(".wav"))
    assert wavs == ["t_hit/t_hit_v2.wav"]
    assert out[wavs[0]] == full[wavs[0]], "dropping the other takes changed the kept one"


def test_a_sibling_is_added_beside_the_pick_and_is_reproducible():
    full = _render(_family(), "t_hit")
    fam = _family("t_hit", keep=[2], siblings=[SIB])
    out = _render(fam, "t_hit")
    pick, sib = "t_hit/t_hit_v2.wav", "t_hit/t_hit_v3.wav"
    assert sorted(rel for rel in out if rel.endswith(".wav")) == [pick, sib]
    assert out[pick] == full[pick]
    assert out[sib] != out[pick]
    assert _render(fam, "t_hit")[sib] == out[sib], "the same sibling spec rendered different bytes"
    prov = json.loads(out[sib + ".provenance.json"])
    assert prov["variation"] == 3 and prov["seed"] == 99
    assert prov["jitter"]["sibling"] is True
    assert prov["jitter"]["pitch"] == round(2.0 ** (-2.0 / 12.0), 6) and prov["jitter"]["tscale"] == 1.1


def test_sibling_jitter_stays_inside_its_ranges_and_skips_locked_layers():
    layers = [{"type": "noise", "dur": 0.1, "gain_db": -4, "filter": {"type": "lp", "f0": 1000, "f1": 500},
               "env": {"decay": 0.02}},
              {"type": "tone", "dur": 0.1, "f0": 440, "vary": False},
              {"type": "partials", "dur": 0.1, "f0": 500, "ratios": [1.0, 2.0], "decays": [0.03, 0.01]}]
    _rng, pitch, tscale, out, meta = rnd.sibling_layers(layers, SIB, tier=2, exact_length=None)
    assert (round(pitch, 6), tscale) == (round(2.0 ** (-2.0 / 12.0), 6), 1.1)
    assert out[1] == {"type": "tone", "dur": 0.1, "f0": 440}, "a locked layer changed"
    assert meta["layers_gain_db_filter_decay"][1] is None
    assert abs(out[0]["gain_db"] + 4) <= 3 and out[0]["gain_db"] != -4
    assert 0.8 <= out[0]["filter"]["f0"] / 1000 <= 1.2
    assert out[0]["filter"]["f0"] / 1000 == pytest.approx(out[0]["filter"]["f1"] / 500), "the sweep changed shape"
    assert 0.7 <= out[0]["env"]["decay"] / 0.02 <= 1.3
    assert out[2]["decays"][0] / 0.03 == pytest.approx(out[2]["decays"][1] / 0.01)
    assert "vary" in layers[1], "the recipe was edited in place"
    again = rnd.sibling_layers(layers, SIB, tier=2, exact_length=None)
    assert again[3] == out and again[4] == meta


def test_a_tier1_cue_never_varies_its_pitch():
    """Tier 1 = warnings the player must never miss: recognised by pitch, so no take may shift it."""
    out = _render(_family(), "t_warn")
    for k in range(3):
        assert json.loads(out["t_warn/t_warn_v%d.wav.provenance.json" % k])["jitter"]["pitch"] == 1.0
    with pytest.raises(rnd.RenderError, match="tier 1 cue with pitch_semi"):
        _render(_family("t_warn", pitch_semi=0.5), "t_warn")


def test_a_tier1_sibling_keeps_its_pitch():
    with pytest.raises(rnd.RenderError, match="tier 1 sibling"):
        _render(_family("t_warn", siblings=[SIB]), "t_warn")
    out = _render(_family("t_warn", siblings=[dict(SIB, pitch_semi=0)]), "t_warn")
    assert json.loads(out["t_warn/t_warn_v3.wav.provenance.json"])["jitter"]["pitch"] == 1.0


def test_an_exact_length_cue_and_its_siblings_keep_their_length():
    out = _render(_family(), "t_exact")
    for rel, data in out.items():
        if rel.endswith(".wav"):
            assert json.loads(out[rel + ".provenance.json"])["metrics"]["len_s"] == 0.4
    with pytest.raises(rnd.RenderError, match="exact-length cue"):
        _render(_family("t_exact", dur_pct=5), "t_exact")
    with pytest.raises(rnd.RenderError, match="exact-length sibling"):
        _render(_family("t_exact", siblings=[dict(SIB, pitch_semi=0)]), "t_exact")


def test_a_far_cue_follows_its_parents_takes_and_is_lower_and_duller():
    import io
    import wave

    import numpy as np
    import sfx_dsp as dsp
    fam = _family("t_hit", keep=[1], siblings=[SIB])
    out = _render(fam, "t_hit_far")
    assert sorted(rel for rel in out if rel.endswith(".wav")) == ["t_hit_far/t_hit_far_v1.wav",
                                                                  "t_hit_far/t_hit_far_v3.wav"]
    near = _render(fam, "t_hit")

    def pcm(data):
        with wave.open(io.BytesIO(data), "rb") as w:
            return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768.0
    config = rnd.load_config()
    cut = float(rnd.cv(config, "far.lowpass_hz"))
    x, y = pcm(out["t_hit_far/t_hit_far_v1.wav"]), pcm(near["t_hit/t_hit_v1.wav"])
    assert dsp.band_share(x, cut * 2, 16000) < dsp.band_share(y, cut * 2, 16000)
    assert len(x) > len(y), "the far version should ring longer (more echo)"
    prov = json.loads(out["t_hit_far/t_hit_far_v1.wav.provenance.json"])
    assert prov["derived_from"] == "t_hit"
    assert prov["level_target_dbfs"] == rnd.level_target(config, 2) + float(rnd.cv(config, "far.gain_db"))
    with pytest.raises(rnd.RenderError, match="cannot be a parent"):
        bad = _family()
        bad["cues"]["t_hit"] = {"far_of": "t_hit_far"}
        _render(bad, "t_hit")


@pytest.mark.parametrize("variations, message", [
    ({"seeds": [1, 2, 3], "keep": [3]}, "keep"),
    ({"seeds": [1, 2, 3], "keep": [2, 1]}, "keep"),
    ({"seeds": [1, 2, 3], "keep": []}, "no take left"),
    ({"seeds": [1, 2, 3], "siblings": [{"take": 2, "seed": 9}]}, "sibling take 2"),
    ({"seeds": [1, 2, 3], "siblings": [{"take": 4, "seed": 9}, {"take": 4, "seed": 8}]}, "sibling take 4"),
])
def test_a_bad_take_plan_is_refused(variations, message):
    with pytest.raises(rnd.RenderError, match=message):
        rnd.take_plan(variations, "cue")


def test_a_loop_is_one_take_with_no_shift_and_no_echo_and_runs_on_into_its_start():
    import io
    import wave

    import numpy as np
    import sfx_dsp as dsp

    def fam(**change):
        f = _family()
        for k, v in change.items():
            if k == "variations":
                f["cues"]["t_loop"]["variations"].update(v)
            else:
                f["cues"]["t_loop"][k] = v
        return f
    out = _render(fam(), "t_loop")
    with wave.open(io.BytesIO(out["t_loop/t_loop_v0.wav"]), "rb") as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768.0
    assert len(x) == int(round(0.5 * dsp.RATE)), "a loop is exactly its loop length"
    assert abs(x[0] - x[-1]) <= np.abs(np.diff(x)).max() + 1e-9, "the loop jumps at its loop point"
    with pytest.raises(rnd.RenderError, match="one take"):
        _render(fam(variations={"seeds": [1, 2]}), "t_loop")
    with pytest.raises(rnd.RenderError, match="one take"):
        _render(fam(variations={"pitch_semi": 1.0}), "t_loop")
    with pytest.raises(rnd.RenderError, match="no echo"):
        _render(fam(snes={"brr": True, "echo": {"delay_steps": 2, "feedback": 0.2, "mix": 0.1}}), "t_loop")
    with pytest.raises(rnd.RenderError, match="needs"):
        _render(fam(loop=5.0), "t_loop")
