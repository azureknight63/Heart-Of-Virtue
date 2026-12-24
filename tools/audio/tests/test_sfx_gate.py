"""Licence gate and sources registry (docs/audio/sfx-pipeline.md#sources-and-the-licence-gate). Fixtures are tiny WAVs
synthesised here (no third-party audio is used by any test), in a throwaway copy of the data folder (conftest.py:
"repo" has every source switched on so each licence rule is tested on its own; "shipped_repo" is the allowlist as
shipped, where sonniss_gdc, freesound and moss_v2 are disabled)."""
import json
import os
import wave

import numpy as np
import pytest
import sfx_add_source as add
import sfx_render as rnd
import sfx_sources as srcs

ROOT = rnd.ROOT


def _wav(path, freq=440.0, sec=0.3):
    t = np.arange(int(sec * 44100)) / 44100.0
    pcm = (np.sin(2 * np.pi * freq * t) * 0.5 * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(pcm.tobytes())
    return str(path)


def _text(path, s):
    with open(path, "w", encoding="utf-8") as f:
        f.write(s)
    return str(path)


def _allow(root):
    return srcs.load_allowlist(os.path.join(root, "data", "sfx", "allowlist.json"))


def _sources(root):
    return srcs.load_sources(os.path.join(root, "data", "sfx", "sources.json"))


def _save_allow(root, allow):
    add.write_json(os.path.join(root, "data", "sfx", "allowlist.json"), allow)


def _kenney(root, dl, name="impact.wav", rid=None):
    argv = ["--root", str(root), "kenney", "--file", _wav(dl / name), "--pack-url", "https://kenney.nl/assets/x",
            "--licence-file", _text(dl / "License.txt", "CC0 1.0 Universal (pack licence file)")]
    if rid:
        argv += ["--id", rid]
    assert add.main(argv) == 0
    return rid or "kenney_" + os.path.splitext(name)[0]


def _freesound(root, dl, username="fieldrec", licence="Creative Commons 0", fid=4242):
    api = {"id": fid, "username": username, "license": licence, "url": "https://freesound.org/s/%d/" % fid}
    add.main(["--root", str(root), "freesound", "--file", _wav(dl / ("%d.wav" % fid)), "--api-json",
              _text(dl / ("%d.json" % fid), json.dumps(api)), "--licence-page", _text(dl / "cc0.html", "<p>CC0</p>")])
    return "fs%d" % fid


def _ctx(root, shipped=True):
    """The throwaway repo's render context with the test cue "t_cue" added as a tier 2 cue."""
    ctx = rnd.make_ctx(str(root), shipped=shipped)
    ctx["config"]["cues"]["t_cue"] = {"tier": 2}
    return ctx


def _sonniss(root, dl, retrieved="2026-09-01"):
    return add.main(["--root", str(root), "sonniss", "--file", _wav(dl / "s.wav"), "--bundle-year", "2026",
                     "--bundle-url", "https://gdc.sonniss.com/", "--library", "Publisher - Library", "--licence-page",
                     _text(dl / "sonniss.html", "<p>licence 2.0</p>"), "--retrieved", retrieved])


def _gate(root, layers, tier=2):
    return srcs.check_cue_layers("cue", layers, tier, _allow(root), _sources(root), str(root))[1]


def test_a_recorded_kenney_sample_passes(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    assert _gate(root, [{"type": "sample", "ref": rid, "role": "body"}]) == []
    assert srcs.audit_registry(_allow(root), _sources(root), str(root)) == []


def test_an_unlisted_sample_is_refused(repo):
    root, _dl = repo
    errs = _gate(root, [{"type": "sample", "ref": "nobody_knows", "role": "body"}])
    assert any("no record" in e for e in errs)


def test_an_unlisted_file_in_the_sample_folder_is_flagged(repo):
    root, dl = repo
    _kenney(root, dl)
    stray = root / "audio" / "sfx_src" / "kenney" / "stray.wav"
    _wav(stray)
    errs = srcs.audit_registry(_allow(root), _sources(root), str(root))
    assert any("unlisted file" in e for e in errs)


def test_a_changed_file_is_refused(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    _wav(root / _sources(root)["sources"][rid]["file"], freq=880.0)
    assert any("hash mismatch" in e for e in _gate(root, [{"type": "sample", "ref": rid, "role": "body"}]))


def test_a_changed_licence_snapshot_is_refused(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    snap = root / _sources(root)["sources"][rid]["licence_snapshot"]["path"]
    _text(snap, "edited licence")
    assert any("licence_snapshot hash changed" in e for e in _gate(root, [{"type": "sample", "ref": rid, "role": "body"}]))


@pytest.mark.parametrize("name", ["CC BY", "CC BY-NC", "Sampling+", "CC BY-SA", "GPL"])
def test_banned_licences_are_refused(repo, name):
    root, dl = repo
    rid = _kenney(root, dl)
    data = _sources(root)
    data["sources"][rid]["licence"] = {"name": name, "version": "4.0", "url": "x"}
    add.write_json(os.path.join(root, "data", "sfx", "sources.json"), data)
    errs = _gate(root, [{"type": "sample", "ref": rid, "role": "body"}])
    assert any("is banned" in e for e in errs), errs


def test_a_licence_version_off_the_allowlist_is_refused(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    data = _sources(root)
    data["sources"][rid]["licence"]["version"] = "9.9"
    add.write_json(os.path.join(root, "data", "sfx", "sources.json"), data)
    assert any("not on the allowlist" in e for e in _gate(root, [{"type": "sample", "ref": rid, "role": "body"}]))


@pytest.mark.parametrize("source", ["pixabay", "opengameart", "mixkit", "bbc", "some_new_site"])
def test_banned_or_unknown_sources_are_refused(repo, source):
    root, dl = repo
    rid = _kenney(root, dl)
    data = _sources(root)
    data["sources"][rid]["source"] = source
    add.write_json(os.path.join(root, "data", "sfx", "sources.json"), data)
    errs = _gate(root, [{"type": "sample", "ref": rid, "role": "body"}])
    assert any(("banned" in e) or ("not on the allowlist" in e) for e in errs), errs


def test_sonniss_needs_a_download_under_licence_2_0(repo):
    root, dl = repo
    argv = ["--root", str(root), "sonniss", "--file", _wav(dl / "s.wav"), "--bundle-year", "2026", "--bundle-url",
            "https://gdc.sonniss.com/", "--library", "Publisher - Library", "--licence-page",
            _text(dl / "sonniss.html", "<p>licence 2.0</p>"), "--retrieved", "2026-03-01"]
    assert add.main(argv) == 1  # added but refused: downloaded before v2.0 took effect
    rid = "sonniss_gdc_s"
    assert any("before licence version" in e for e in _gate(root, [{"type": "sample", "ref": rid, "role": "body"}]))


def test_freesound_needs_a_vetted_uploader_cc0_and_a_texture_role(repo):
    root, dl = repo
    rid = _freesound(root, dl)
    errs = _gate(root, [{"type": "tone", "f0": 200, "dur": 0.1}, {"type": "sample", "ref": rid, "role": "texture"}])
    assert any("not vetted" in e for e in errs)
    assert add.main(["--root", str(root), "vet-uploader", "--username", "fieldrec", "--note", "test"]) == 0
    assert _gate(root, [{"type": "tone", "f0": 200, "dur": 0.1}, {"type": "sample", "ref": rid, "role": "texture"}]) == []
    assert any("texture layers only" in e for e in _gate(root, [{"type": "tone", "f0": 200, "dur": 0.1},
                                                                {"type": "sample", "ref": rid, "role": "body"}]))
    assert any("only texture layers" in e for e in _gate(root, [{"type": "sample", "ref": rid, "role": "texture"}]))


def test_freesound_with_a_cc_by_api_licence_is_refused(repo):
    root, dl = repo
    add.main(["--root", str(root), "vet-uploader", "--username", "fieldrec", "--note", "test"])
    rid = _freesound(root, dl, licence="Attribution", fid=77)
    errs = _gate(root, [{"type": "tone", "f0": 200, "dur": 0.1}, {"type": "sample", "ref": rid, "role": "texture"}])
    assert any("not CC0" in e for e in errs)


def _moss(root, dl, prompt="dry metallic scrape, short", pin=True, checked=True):
    w1 = _text(dl / "transformer.safetensors", "weights-1")
    w2 = _text(dl / "vae.pth", "weights-2")
    if pin:
        add.main(["--root", str(root), "pin-moss", "--weights", w1, w2])
    meta = {"revision": _allow(root)["sources"]["moss_v2"]["revision"], "prompt": prompt, "negative_prompt": "",
            "seed": 7, "seconds": 0.6, "steps": 24, "local_files_only": True}
    argv = ["--root", str(root), "moss", "--file", _wav(dl / "layer.wav"), "--meta", _text(dl / "m.json", json.dumps(meta)),
            "--licence-page", _text(dl / "apache.txt", "Apache 2.0"), "--weights", w1, w2]
    if checked:
        argv.append("--prompt-checked")
    add.main(argv)
    return "moss_layer"


def test_a_moss_layer_passes_only_as_processed_texture_under_a_synth_body(repo):
    root, dl = repo
    rid = _moss(root, dl)
    body = {"type": "tone", "f0": 200, "dur": 0.1}
    assert _gate(root, [body, {"type": "moss", "ref": rid, "role": "texture"}], tier=2) == []
    assert any("never used in a tier 1" in e for e in _gate(root, [body, {"type": "moss", "ref": rid, "role": "texture"}], tier=1))
    assert any("never a finished cue" in e for e in _gate(root, [{"type": "moss", "ref": rid, "role": "texture"}], tier=2))


def test_moss_weights_must_be_pinned_and_prompts_must_not_name_works(repo):
    root, dl = repo
    rid = _moss(root, dl, prompt="a lightsaber hum", pin=False)
    errs = _gate(root, [{"type": "tone", "f0": 200, "dur": 0.1}, {"type": "moss", "ref": rid, "role": "texture"}])
    assert any("no MOSS weights are pinned" in e for e in errs)
    assert any("prompt names" in e for e in errs)


def test_a_moss_prompt_must_be_checked_by_the_developer(repo):
    root, dl = repo
    rid = _moss(root, dl, checked=False)
    errs = _gate(root, [{"type": "tone", "f0": 200, "dur": 0.1}, {"type": "moss", "ref": rid, "role": "texture"}])
    assert any("prompt_check" in e for e in errs)


def test_a_moss_cue_is_not_shipped_before_the_ai_disclosure(repo):
    root, dl = repo
    rid = _moss(root, dl)
    fam = {"family": "t", "_path": "data/sfx/t.json", "kit": {},
           "cues": {"t_cue": {"variations": {"seeds": [1, 2]}, "snes": None,
                              "layers": [{"type": "tone", "f0": 300, "dur": 0.2, "env": {"decay": 0.05, "a": 0.001}},
                                         {"type": "moss", "ref": rid, "role": "texture", "gain_db": -12}]}}}
    with pytest.raises(rnd.RenderError, match="AI disclosure"):
        rnd.render_cue(fam, "t_cue", _ctx(root, shipped=True))
    out = rnd.render_cue(fam, "t_cue", _ctx(root, shipped=False))  # an audition render is fine
    prov = json.loads(out["t_cue/t_cue_v0.wav.provenance.json"])
    assert prov["ai_exposure"] == "generated" and prov["sources"][0]["ref"] == rid


def test_the_renderer_refuses_an_unlisted_sample(repo):
    root, _dl = repo
    fam = {"family": "t", "_path": "data/sfx/t.json", "kit": {},
           "cues": {"t_cue": {"variations": {"seeds": [1, 2]}, "snes": None,
                              "layers": [{"type": "sample", "ref": "ripped_from_somewhere", "role": "body"}]}}}
    with pytest.raises(rnd.RenderError, match="licence gate refused"):
        rnd.render_cue(fam, "t_cue", _ctx(root))


def test_a_sample_layer_renders_through_the_gate(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    fam = {"family": "t", "_path": "data/sfx/t.json", "kit": {},
           "cues": {"t_cue": {"variations": {"seeds": [1, 2], "pitch_semi": 0.5}, "snes": None,
                              "layers": [{"type": "sample", "ref": rid, "role": "body", "trim": [0.0, 0.2]}]}}}
    out = rnd.render_cue(fam, "t_cue", _ctx(root))
    prov = json.loads(out["t_cue/t_cue_v1.wav.provenance.json"])
    assert prov["sources"][0]["ref"] == rid and prov["sources"][0]["source"] == "kenney"
    assert any(t.startswith("ffmpeg") for t in prov["generator"]["tool_chain"])
    assert prov["third_party_audio"] is True
    assert prov["ai_restricted_audio"] is False  # Kenney CC0 has no AI clause; Sonniss and Freesound samples do


def test_the_real_registry_is_clean():
    """absent_ok: a clone of this public repo has no git-ignored originals; everything else is still checked."""
    assert srcs.audit_registry(srcs.load_allowlist(), srcs.load_sources(), ROOT, absent_ok=True) == []


# ---------- Heart of Virtue additions: the per-source switch and the public-repo rules ----------

def test_the_shipped_allowlist_switches_are_the_ones_the_developer_decided():
    """A tripwire: a source goes on or off only by the developer's decision (2026-12-24: all five on). Change this
    map in the same commit as the decision that changes the file."""
    allow = srcs.load_allowlist()
    state = {name: conf.get("enabled") for name, conf in allow["sources"].items()}
    assert state == {"own_synth": True, "kenney": True, "sonniss_gdc": True, "freesound": True, "moss_v2": True}
    assert [n for n, c in allow["sources"].items() if c.get("originals_in_repo")] == ["kenney"]
    moss = allow["sources"]["moss_v2"]
    assert "steam_disclosure_date" not in moss and "disclosure_date" in moss


def test_kenney_works_with_the_allowlist_as_shipped(shipped_repo):
    root, dl = shipped_repo
    rid = _kenney(root, dl)
    assert _gate(root, [{"type": "sample", "ref": rid, "role": "body"}]) == []


@pytest.mark.parametrize("source", ["sonniss_gdc", "freesound", "moss_v2"])
def test_a_layer_from_a_disabled_source_is_refused(repo, source):
    """A record that passed while its source was on is refused, with a clear message, once the source is off."""
    root, dl = repo
    body = {"type": "tone", "f0": 200, "dur": 0.1}
    if source == "sonniss_gdc":
        assert _sonniss(root, dl) == 0
        layers = [{"type": "sample", "ref": "sonniss_gdc_s", "role": "body"}]
    elif source == "freesound":
        add.main(["--root", str(root), "vet-uploader", "--username", "fieldrec", "--note", "test"])
        layers = [body, {"type": "sample", "ref": _freesound(root, dl), "role": "texture"}]
    else:
        layers = [body, {"type": "moss", "ref": _moss(root, dl), "role": "texture"}]
    assert _gate(root, layers) == []
    allow = _allow(root)
    allow["sources"][source]["enabled"] = False
    _save_allow(root, allow)
    errs = _gate(root, layers)
    assert len(errs) == 1 and "source %s is disabled for Heart of Virtue" % source in errs[0], errs
    fam = {"family": "t", "_path": "data/sfx/t.json", "kit": {},
           "cues": {"t_cue": {"variations": {"seeds": [1]}, "snes": None, "layers": layers}}}
    with pytest.raises(rnd.RenderError, match="disabled for Heart of Virtue"):
        rnd.render_cue(fam, "t_cue", _ctx(root, shipped=False))


def test_a_source_without_an_explicit_enabled_true_is_off(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    allow = _allow(root)
    del allow["sources"]["kenney"]["enabled"]
    _save_allow(root, allow)
    assert any("disabled" in e for e in _gate(root, [{"type": "sample", "ref": rid, "role": "body"}]))


def test_the_helper_copies_nothing_for_a_disabled_source(shipped_repo):
    root, dl = shipped_repo
    assert _sonniss(root, dl) == 2
    assert _sources(root) == {"sources": {}}
    assert not os.path.exists(root / "audio") and not os.path.exists(root / "data" / "sfx" / "licences")


def test_a_missing_original_is_excused_only_for_a_git_ignored_source(repo):
    root, dl = repo
    ken = _kenney(root, dl)
    assert _sonniss(root, dl) == 0
    recs = _sources(root)["sources"]
    for rid in (ken, "sonniss_gdc_s"):
        os.remove(root / recs[rid]["file"])
    allow = _allow(root)
    assert srcs.original_absent_and_ignored(recs["sonniss_gdc_s"], allow, str(root)) is True
    assert srcs.original_absent_and_ignored(recs[ken], allow, str(root)) is False
    errs = srcs.audit_registry(allow, _sources(root), str(root), absent_ok=True)
    assert len(errs) == 1 and ken in errs[0] and "file missing" in errs[0], errs
    assert len(srcs.audit_registry(allow, _sources(root), str(root))) == 2
    gate = _gate(root, [{"type": "sample", "ref": "sonniss_gdc_s", "role": "body"}])
    assert any("file missing" in e for e in gate), "the renderer itself never excuses a missing file"


def test_the_prompt_denylist_fits_this_game(repo):
    root, dl = repo
    rid = _moss(root, dl, prompt="sword clash like in Dark Souls")
    errs = _gate(root, [{"type": "tone", "f0": 200, "dur": 0.1}, {"type": "moss", "ref": rid, "role": "texture"}])
    assert any("prompt names 'dark souls'" in e for e in errs), errs
