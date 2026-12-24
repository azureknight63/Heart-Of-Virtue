"""Output checks of the real recipes (docs/audio/sfx-pipeline.md): every recipe cue is in the config, renders
reproducibly, and meets the format, length, level and onset rules of data/sfx/config.json. Ported from Metal Clash
(the Godot, .tres and committed-render checks are gone: renders here are git-ignored auditions, and only installed
cues are compared, by sfx_render.py --check). Every check reads numbers only; nothing is shown to any model."""
import hashlib
import io
import json
import os
import wave

import numpy as np
import sfx_dsp as dsp
import sfx_render as rnd

ROOT = rnd.ROOT


def _recipe_cues():
    out = []
    for name, fam in sorted(rnd.load_families().items()):
        out += [(name, c) for c in fam["cues"] if not c.startswith("_")]
    return out


def _loop_cues():
    return {c for fam in rnd.load_families().values() for c, rec in fam["cues"].items()
            if not c.startswith("_") and rec.get("loop") is not None}


def _wavs(fresh_render):
    return {rel: data for rel, data in fresh_render.items() if rel.endswith(".wav")}


def _prov(fresh_render, rel):
    return json.loads(fresh_render[rel + ".provenance.json"])


def _pcm(data):
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getparams(), np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768.0


def test_every_recipe_cue_is_in_the_config_with_a_known_tier(config):
    assert _recipe_cues(), "no recipes found"
    for _fam, cue in _recipe_cues():
        assert cue in config["cues"], "%s has a recipe but no entry in data/sfx/config.json cues" % cue
        assert rnd.cue_tier(config, cue) in (1, 2, 3)


def test_the_pilot_family_is_three_synth_cues_with_three_takes_each(fresh_render):
    pilot = rnd.load_families()["pilot"]
    assert sorted(c for c in pilot["cues"] if not c.startswith("_")) == ["chest_open", "coin_gain", "door_open"]
    for cue in ("chest_open", "coin_gain", "door_open"):
        takes = sorted(rel for rel in _wavs(fresh_render) if rel.startswith(cue + "/"))
        assert takes == ["%s/%s_v%d.wav" % (cue, cue, k) for k in range(3)]
        assert len({fresh_render[rel] for rel in takes}) == 3, "%s: two takes are the same file" % cue
        for rel in takes:
            prov = _prov(fresh_render, rel)
            assert prov["tier"] == 3 and prov["sources"] == [] and prov["third_party_audio"] is False
        assert pilot["cues"][cue]["snes"] is None, "the pilot cues have the SNES pass off"


def test_the_pilot_cues_are_not_names_the_game_already_ships():
    """The 19 legacy sounds are made by tools/generate_audio.py; a pilot cue must not share a name with one."""
    for _fam, cue in _recipe_cues():
        path = os.path.join(ROOT, rnd.INSTALL_REL, cue + ".wav")
        assert not os.path.exists(path) or os.path.exists(os.path.join(ROOT, rnd.PROV_REL, cue + ".json")), cue


def test_rendering_twice_gives_the_same_bytes(fresh_render):
    again = rnd.render_all(rnd.load_families(), ctx=rnd.make_ctx())
    assert sorted(again) == sorted(fresh_render)
    for rel, data in again.items():
        assert fresh_render[rel] == data, rel


def test_an_audition_render_and_a_shipped_render_are_the_same_bytes(fresh_render):
    out = rnd.render_all(rnd.load_families(), only_cue="coin_gain", ctx=rnd.make_ctx(shipped=False))
    for rel, data in out.items():
        assert fresh_render[rel] == data, rel


def test_format_is_44k_mono_16bit(fresh_render, config):
    assert config["format"] == {"rate": 44100, "channels": 1, "bits": 16}
    for rel, data in _wavs(fresh_render).items():
        p, _x = _pcm(data)
        assert (p.nchannels, p.sampwidth, p.framerate) == (1, 2, 44100), rel


def test_format_matches_the_sounds_the_game_already_has():
    path = os.path.join(ROOT, rnd.INSTALL_REL, "click.wav")
    with wave.open(path, "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, dsp.RATE)


def test_length_caps_per_tier(fresh_render, config):
    for rel, data in _wavs(fresh_render).items():
        cue = rel.split("/")[0]
        _p, x = _pcm(data)
        sec = len(x) / dsp.RATE
        if cue in _loop_cues():
            continue  # the cap is for one-shots; a loop has its recipe's exact length
        assert sec <= rnd.length_max(config, rnd.cue_tier(config, cue)) + 1e-9, "%s: %.3f s" % (rel, sec)


def test_peak_and_short_window_level_per_tier(fresh_render, config):
    peak_max = float(rnd.cv(config, "peak_max_dbfs"))
    tol = float(rnd.cv(config, "level_tolerance_db"))
    window = float(rnd.cv(config, "level_window_ms")) / 1000.0
    for rel, data in _wavs(fresh_render).items():
        cue = rel.split("/")[0]
        _p, x = _pcm(data)
        assert dsp.peak_db(x) <= peak_max + 1e-6, "%s peak %.2f dBFS" % (rel, dsp.peak_db(x))
        prov = _prov(fresh_render, rel)
        if prov["derived_from"]:
            target = rnd.cue_target(config, prov["derived_from"]) + float(rnd.cv(config, "far.gain_db"))
        else:
            target = rnd.cue_target(config, cue)
        lvl = dsp.window_rms_db(x, window)
        assert abs(lvl - target) <= tol, "%s level %.2f, target %.2f" % (rel, lvl, target)
        assert prov["level_target_dbfs"] == round(target, 2)


def test_onset_within_the_cap(fresh_render, config):
    cap = float(rnd.cv(config, "onset_max_ms")) / 1000.0
    for rel, data in _wavs(fresh_render).items():
        _p, x = _pcm(data)
        assert dsp.onset_s(x) <= cap, "%s starts %.1f ms late" % (rel, dsp.onset_s(x) * 1000)


def test_tier_levels_are_ordered(config):
    """Tier 3 (UI, movement, ambient ticks) sits below tier 2 (combat), which is not above tier 1 (warnings)."""
    assert rnd.level_target(config, 3) < rnd.level_target(config, 2) <= rnd.level_target(config, 1)


def test_volume_db_moves_the_level_target(config):
    cfg = json.loads(json.dumps(config))
    cfg["cues"]["coin_gain"]["volume_db"] = -3
    assert rnd.cue_target(cfg, "coin_gain") == rnd.level_target(cfg, 3) - 3


def test_tier1_warning_signals_sit_in_the_warning_band(fresh_render, config):
    """Held only when a tier 1 cue exists (none yet); a cue marked "physical": true is not held to it."""
    lo, hi = rnd.band(config)
    share = float(rnd.cv(config, "warning_band_share_pct")) / 100.0
    physical = {c for fam in rnd.load_families().values() for c, d in fam["cues"].items() if d.get("physical") is True}
    for rel, data in _wavs(fresh_render).items():
        cue = rel.split("/")[0]
        if rnd.cue_tier(config, cue) != 1 or cue in physical:
            continue
        _p, x = _pcm(data)
        assert dsp.band_share(x, lo, hi) >= share, rel
        assert _prov(fresh_render, rel)["jitter"]["pitch"] == 1.0, rel


def test_provenance_matches_each_file_and_carries_no_time_stamp(fresh_render):
    for rel, data in _wavs(fresh_render).items():
        prov = _prov(fresh_render, rel)
        assert prov["sha256"] == hashlib.sha256(data).hexdigest()
        assert prov["file"] == rel
        assert prov["ai_exposure"] in ("none", "generated")
        for s in prov["sources"]:
            assert s["source"] in rnd.srcs.load_allowlist()["sources"], s
        text = fresh_render[rel + ".provenance.json"].decode()
        for word in ("date", "time", "rendered_at", "created"):
            assert '"%s' % word not in text, "%s: a %s field would break same-bytes renders" % (rel, word)


def test_a_cue_missing_from_the_config_or_a_wrong_rate_is_refused(config):
    import pytest
    cfg = json.loads(json.dumps(config))
    del cfg["cues"]["coin_gain"]
    with pytest.raises(rnd.RenderError, match="no such cue"):
        rnd.cue_tier(cfg, "coin_gain")
    with pytest.raises(rnd.RenderError, match="missing from data/sfx/config.json"):
        rnd.cv(cfg, "far.no_such_key")


def test_the_installed_tree_checks_clean():
    """sfx_render.py --check on the real repo: every installed cue is what its recipe renders (read-only)."""
    bad = [r for r in rnd.check_installed(ROOT) if r[1] in ("differs", "error")]
    assert not bad, bad
