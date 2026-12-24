"""--install and --check (docs/audio/sfx-pipeline.md#installing-a-take): always in a throwaway repo root, never in
the real frontend/ or data/ trees."""
import json
import os
import wave

import numpy as np
import pytest
import sfx_add_source as add
import sfx_render as rnd
import sfx_sources as srcs


def _wav(path, freq=440.0, sec=0.3):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    t = np.arange(int(sec * 44100)) / 44100.0
    pcm = (np.sin(2 * np.pi * freq * t) * 0.5 * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(pcm.tobytes())
    return str(path)


def _installed(root, cue):
    return root / "frontend" / "public" / "assets" / "sounds" / "sfx" / (cue + ".wav")


def _record(root, cue):
    return root / "data" / "sfx" / "provenance" / (cue + ".json")


def _main(root, *argv):
    return rnd.main(["--root", str(root)] + list(argv))


def test_the_test_repo_is_not_the_real_repo(tmp_path, new_repo):
    root = new_repo()
    assert os.path.normcase(str(root)) != os.path.normcase(rnd.ROOT)
    assert str(root).startswith(str(tmp_path))


def test_install_writes_the_take_and_its_provenance_and_check_passes(tmp_path, new_repo, fresh_render, capsys):
    root = new_repo()
    assert _main(root, "--install", "coin_gain", "--take", "1") == 0
    said = capsys.readouterr().out
    assert "cd frontend && npm run sfx:durations" in said
    assert _installed(root, "coin_gain").read_bytes() == fresh_render["coin_gain/coin_gain_v1.wav"]
    rec = json.loads(_record(root, "coin_gain").read_text(encoding="utf-8"))
    assert rec["installed"] == {"file": "frontend/public/assets/sounds/sfx/coin_gain.wav", "take": 1}
    assert rec["variation"] == 1 and rec["cue"] == "coin_gain" and rec["sources"] == []
    assert sorted(p.name for p in (root / "frontend" / "public" / "assets" / "sounds" / "sfx").iterdir()) == [
        "coin_gain.wav"], "only the picked take is installed"
    assert _main(root, "--check") == 0
    assert rnd.check_installed(str(root)) == [("coin_gain", "ok", "")]
    assert "1 installed cues, 1 ok, 0 skipped, 0 differ or fail" in capsys.readouterr().out


def test_install_needs_a_take_number_when_there_are_several(tmp_path, new_repo, capsys):
    root = new_repo()
    assert _main(root, "--install", "coin_gain") == 2
    assert "--take" in capsys.readouterr().err
    assert _main(root, "--install", "coin_gain", "--take", "7") == 2
    assert _main(root, "--install", "no_such_cue") == 2
    assert not _installed(root, "coin_gain").exists()


def test_install_refuses_to_clobber_a_legacy_file(tmp_path, new_repo, capsys):
    """A file with no provenance record was not made by this pipeline (the Song-class synth's 19 sounds)."""
    root = new_repo()
    legacy = _installed(root, "coin_gain")
    _wav(legacy)
    before = legacy.read_bytes()
    assert _main(root, "--install", "coin_gain", "--take", "0") == 2
    assert "refusing to overwrite" in capsys.readouterr().err
    assert legacy.read_bytes() == before and not _record(root, "coin_gain").exists()
    assert _main(root, "--check") == 0, "a legacy file is not an installed cue: --check leaves it alone"
    assert _main(root, "--install", "coin_gain", "--take", "0", "--force") == 0
    assert legacy.read_bytes() != before and _record(root, "coin_gain").exists()
    assert _main(root, "--check") == 0


def test_a_cue_this_pipeline_installed_can_be_installed_again_without_force(tmp_path, new_repo):
    root = new_repo()
    assert _main(root, "--install", "door_open", "--take", "0") == 0
    first = _installed(root, "door_open").read_bytes()
    assert _main(root, "--install", "door_open", "--take", "2") == 0
    assert _installed(root, "door_open").read_bytes() != first
    assert json.loads(_record(root, "door_open").read_text(encoding="utf-8"))["installed"]["take"] == 2
    assert _main(root, "--check") == 0


def test_check_fails_when_the_installed_file_the_record_or_the_recipe_changes(tmp_path, new_repo, capsys):
    root = new_repo()
    assert _main(root, "--install", "chest_open", "--take", "0") == 0
    good_wav, good_rec = _installed(root, "chest_open").read_bytes(), _record(root, "chest_open").read_bytes()

    _wav(_installed(root, "chest_open"))
    assert _main(root, "--check") == 1
    assert "not what the recipe renders" in capsys.readouterr().out
    _installed(root, "chest_open").unlink()
    assert _main(root, "--check") == 1
    _installed(root, "chest_open").write_bytes(good_wav)
    assert _main(root, "--check") == 0

    rec = json.loads(good_rec)
    rec["seed"] = 1
    _record(root, "chest_open").write_text(json.dumps(rec), encoding="utf-8")
    assert _main(root, "--check") == 1
    _record(root, "chest_open").write_bytes(good_rec)

    recipe = root / "data" / "sfx" / "pilot.json"
    fam = json.loads(recipe.read_text(encoding="utf-8"))
    fam["cues"]["chest_open"]["layers"][0]["gain_db"] = -20
    recipe.write_text(json.dumps(fam), encoding="utf-8")
    assert _main(root, "--check") == 1
    del fam["cues"]["chest_open"]
    recipe.write_text(json.dumps(fam), encoding="utf-8")
    assert _main(root, "--check") == 1
    assert "no recipe" in capsys.readouterr().out


def test_check_ignores_line_endings_and_tool_versions_in_the_record(tmp_path, new_repo):
    root = new_repo()
    assert _main(root, "--install", "coin_gain", "--take", "0") == 0
    p = _record(root, "coin_gain")
    rec = json.loads(p.read_text(encoding="utf-8"))
    rec["generator"]["tool_chain"] = ["numpy 0.0"]
    p.write_bytes(json.dumps(rec, indent=1, sort_keys=True).replace("\n", "\r\n").encode("utf-8"))
    assert _main(root, "--check") == 0


def _sample_repo(tmp_path, new_repo, source):
    """A repo with one installed cue made of a synth body and one sample of the given source."""
    root = new_repo(enable=("sonniss_gdc",))
    dl = tmp_path / "downloads"
    lic = dl / "licence.txt"
    _wav(dl / "s.wav")
    lic.write_text("licence text", encoding="utf-8")
    if source == "kenney":
        argv = ["kenney", "--file", str(dl / "s.wav"), "--pack-url", "https://kenney.nl/assets/x", "--licence-file",
                str(lic), "--id", "smp"]
    else:
        argv = ["sonniss", "--file", str(dl / "s.wav"), "--bundle-year", "2026", "--bundle-url", "https://x/",
                "--library", "P - L", "--licence-page", str(lic), "--retrieved", "2026-09-01", "--id", "smp"]
    assert add.main(["--root", str(root)] + argv) == 0
    recipe = root / "data" / "sfx" / "pilot.json"
    fam = json.loads(recipe.read_text(encoding="utf-8"))
    fam["cues"]["coin_gain"]["layers"].append({"type": "sample", "ref": "smp", "role": "body", "gain_db": -12})
    recipe.write_text(json.dumps(fam), encoding="utf-8")
    assert _main(root, "--install", "coin_gain", "--take", "0") == 0
    assert _main(root, "--check") == 0
    original = root / srcs.load_sources(str(root / "data" / "sfx" / "sources.json"))["sources"]["smp"]["file"]
    return root, original


def test_check_skips_a_cue_whose_git_ignored_original_is_not_present(tmp_path, new_repo, capsys):
    """This repo is public: a Sonniss original is never committed, so CI cannot re-render the cue. Not a failure."""
    root, original = _sample_repo(tmp_path, new_repo, "sonniss_gdc")
    rec = json.loads(_record(root, "coin_gain").read_text(encoding="utf-8"))
    assert rec["third_party_audio"] is True and rec["ai_restricted_audio"] is True
    original.unlink()
    capsys.readouterr()
    assert _main(root, "--check") == 0
    out = capsys.readouterr().out
    assert "skipped: original not present (smp)" in out and "1 skipped" in out


def test_check_fails_when_a_committed_kenney_original_is_missing(tmp_path, new_repo, capsys):
    root, original = _sample_repo(tmp_path, new_repo, "kenney")
    original.unlink()
    capsys.readouterr()
    assert _main(root, "--check") == 1
    assert "file missing" in capsys.readouterr().out


def test_a_plain_render_goes_to_the_audition_tree_and_drops_stale_takes(tmp_path, new_repo):
    root = new_repo()
    stale = root / "reports" / "sfx" / "coin_gain" / "coin_gain_v9.wav"
    _wav(stale)
    keep = root / "reports" / "sfx" / "coin_gain" / "notes.txt"
    keep.write_text("mine", encoding="utf-8")
    assert _main(root, "--cue", "coin_gain") == 0
    names = sorted(p.name for p in (root / "reports" / "sfx" / "coin_gain").iterdir())
    assert names == ["coin_gain_v0.wav", "coin_gain_v0.wav.provenance.json", "coin_gain_v1.wav",
                     "coin_gain_v1.wav.provenance.json", "coin_gain_v2.wav", "coin_gain_v2.wav.provenance.json",
                     "notes.txt"]
    assert not (root / "frontend").exists() and not (root / "data" / "sfx" / "provenance").exists()


def test_the_audition_page_shows_the_installed_file_and_draws_no_picture_of_sample_audio(tmp_path, new_repo):
    pytest.importorskip("PIL")
    import sfx_audition as aud
    root, _original = _sample_repo(tmp_path, new_repo, "sonniss_gdc")
    assert _main(root, "--install", "door_open", "--take", "0") == 0
    assert _main(root) == 0
    page, cues, pictures = aud.build(str(root / "reports" / "sfx-audition"), root=str(root))
    files = sorted(os.listdir(root / "reports" / "sfx-audition" / "files"))
    assert cues == 3 and pictures == 6, "coin_gain has a sample layer: numbers only, no spectrogram"
    assert not [f for f in files if f.startswith("coin_gain") and f.endswith(".png")]
    assert "installed_door_open.wav" in files and "installed_door_open.png" not in files
    html = open(page, encoding="utf-8").read()
    assert "installed now" in html and "--install CUE --take N" in html
