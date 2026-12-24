"""Installing a mastered track (tools/audio/music_install.py). Everything is written into a temp tree: these
tests never touch the real frontend/ or data/. The ones that encode skip when ffmpeg is not on the PATH."""
import json
import os
import shutil
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import music_install as mi  # noqa: E402

mm, me = mi.mm, mi.me
RATE = mm.RATE
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not on the PATH")


def music_like(seconds=6.0, amp=0.2):
    rng = np.random.default_rng(11)
    x = rng.standard_normal((int(seconds * RATE), 2))
    spec = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(len(x), 1.0 / RATE)
    x = np.fft.irfft(spec / np.maximum(f, 30.0)[:, None] ** 0.5, n=len(x), axis=0)
    return x * amp / np.abs(x).max()


def dump(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    return str(path)


def staged(tmp_path, edited=False, loudness=-20.0, **record_changes):
    """A temp repo root with targets, plus a render, its record, an optional edit record and a mastered WAV."""
    root, work = tmp_path / "root", tmp_path / "work"
    (root / "data" / "music").mkdir(parents=True)
    work.mkdir()
    dump(root / "data" / "music" / "targets.json",
         {"status": "test targets", "loudness_lufs": loudness, "loudness_tolerance_lu": 1.0, "true_peak_dbtp": -1.0,
          "band_cut": None})
    render = str(work / "render.wav")
    with open(render, "wb") as f:
        f.write(me.wav_bytes(music_like()))
    rec = {"kind": "music", "engine": "ACE-Step (ComfyUI, local)", "cloud": False, "text_only": True,
           "prompt": "slow lute lament", "prompt_sha256": "p" * 64, "file": "render.wav",
           "sha256": me.sha256_file(render)}
    rec.update(record_changes)
    record = dump(work / "render.wav.record.json", rec)
    source, edit = render, None
    if edited:
        source = str(work / "edit.wav")
        with open(source, "wb") as f:
            f.write(me.wav_bytes(music_like()[RATE:]))
        edit = dump(work / "edit.wav.edit.json",
                    {"name": "cut", "source": {"file": "render.wav", "sha256": rec["sha256"]},
                     "sha256": me.sha256_file(source), "seams": []})
    y, rep = mm.master(me.load_audio(source), mm.targets(str(root)))
    mastered = str(work / "track.wav")
    with open(mastered, "wb") as f:
        f.write(me.wav_bytes(y))
    rep["source"] = {"file": os.path.basename(source), "sha256": me.sha256_file(source)}
    rep["sha256"] = me.sha256_file(mastered)
    dump(mastered + ".master.json", rep)
    return {"root": str(root), "mastered": mastered, "record": record, "edit": edit}


def files_under(root):
    return sorted(os.path.relpath(os.path.join(d, f), root).replace("\\", "/")
                  for d, _dirs, fs in os.walk(root) for f in fs)


@needs_ffmpeg
def test_install_writes_the_mp3_and_the_provenance_and_prints_the_map_line(tmp_path, capsys, monkeypatch):
    s = staged(tmp_path, edited=True)
    prov, line = mi.install(s["mastered"], "chapel_vigil", "The Long Vigil", s["record"], s["edit"], root=s["root"],
                            today="2026-12-20")
    assert line == "    'chapel_vigil': getAssetPath('/assets/sounds/bgm/The Long Vigil.mp3'),"
    assert files_under(s["root"]) == ["data/music/provenance/chapel_vigil.json", "data/music/targets.json",
                                      "frontend/public/assets/sounds/bgm/The Long Vigil.mp3"]
    mp3 = os.path.join(s["root"], "frontend", "public", "assets", "sounds", "bgm", "The Long Vigil.mp3")
    with open(os.path.join(s["root"], "data", "music", "provenance", "chapel_vigil.json"), encoding="utf-8") as f:
        saved = json.load(f)
    assert saved == prov
    assert saved["file"]["path"] == "frontend/public/assets/sounds/bgm/The Long Vigil.mp3"
    assert saved["file"]["sha256"] == me.sha256_file(mp3) and saved["file"]["bytes"] == os.path.getsize(mp3)
    assert saved["file"]["bitrate"] == "256k" and saved["file"]["sample_rate_hz"] == 48000
    again = mm.measure(mp3)  # the numbers in the record are those of the MP3 itself, measured after encoding
    assert saved["file"]["measured"] == again and abs(again["lufs"] - (-20.0)) <= 1.0
    assert abs(again["length_s"] - 5.0) < 0.2
    assert saved["render"]["prompt"] == "slow lute lament" and saved["edit"]["name"] == "cut"
    assert saved["master"]["sha256"] == saved["mastered_wav"]["sha256"] == me.sha256_file(s["mastered"])
    assert saved["targets_status"] == "test targets" and saved["installed_date"] == "2026-12-20"
    assert saved["bgm_map_line"] == line.strip()

    with pytest.raises(mi.InstallError, match="exists already"):
        mi.install(s["mastered"], "chapel_vigil", "The Long Vigil", s["record"], s["edit"], root=s["root"])
    with pytest.raises(mi.InstallError, match="exists already"):  # the same key under another title
        mi.install(s["mastered"], "chapel_vigil", "Another Title", s["record"], s["edit"], root=s["root"])
    assert len(files_under(s["root"])) == 3
    mi.install(s["mastered"], "chapel_vigil", "The Long Vigil", s["record"], s["edit"], root=s["root"], force=True)
    assert len(files_under(s["root"])) == 3


@needs_ffmpeg
def test_the_command_line_installs_into_the_given_root_only(tmp_path, capsys, monkeypatch):
    s = staged(tmp_path)
    monkeypatch.setattr(mi, "ROOT", s["root"])
    assert mi.main(["install", s["mastered"], "--id", "vigil", "--title", "Vigil", "--record", s["record"],
                    "--subdir", ""]) == 0
    out = capsys.readouterr().out
    assert "'vigil': getAssetPath('/assets/sounds/Vigil.mp3')," in out and "does not edit the client" in out
    assert "frontend/public/assets/sounds/Vigil.mp3" in files_under(s["root"])
    assert mi.main(["install", s["mastered"], "--id", "vigil", "--title", "Vigil", "--record", s["record"],
                    "--subdir", ""]) == 2
    assert "exists already" in capsys.readouterr().err


def refused(s, match, **changes):
    args = {"mastered": s["mastered"], "track_id": "vigil", "title": "Vigil", "record_path": s["record"],
            "edit_path": s["edit"], "root": s["root"]}
    args.update(changes)
    before = files_under(s["root"])
    with pytest.raises(mi.InstallError, match=match):
        mi.install(**args)
    assert files_under(s["root"]) == before  # a refusal writes nothing


def test_a_wav_without_its_master_record_is_refused(tmp_path):
    s = staged(tmp_path)
    os.remove(s["mastered"] + ".master.json")
    refused(s, "master.json is missing")
    refused(s, "no file", mastered=str(tmp_path / "nope.wav"))


def test_a_wav_changed_after_mastering_is_refused(tmp_path):
    s = staged(tmp_path)
    with open(s["mastered"], "ab") as f:
        f.write(b"\0\0\0\0")
    refused(s, "changed after it was mastered")


def test_a_broken_chain_of_hashes_is_refused(tmp_path):
    s = staged(tmp_path, edited=True)
    refused(s, "pass --edit", edit_path=None)  # the master came from the edit, not straight from the render
    with open(s["edit"], encoding="utf-8") as f:
        edit = json.load(f)
    refused(s, "not cut from the render", edit_path=dump(tmp_path / "e1.json", dict(edit, source={"sha256": "0" * 64})))
    refused(s, "not made from this edit", edit_path=dump(tmp_path / "e2.json", dict(edit, sha256="0" * 64)))


@pytest.mark.parametrize("changes, match", [
    ({"text_only": False}, "music_gen.py"),
    ({"prompt": ""}, "music_gen.py"),
    ({"cloud": True}, "terms check"),
])
def test_a_render_record_that_breaks_the_rules_is_refused(tmp_path, changes, match):
    refused(staged(tmp_path, **changes), match)


def test_a_wrapper_only_record_is_refused(tmp_path):
    s = staged(tmp_path)
    wrapper_only = dump(tmp_path / "w.json", {"model": "lyria-3.5", "prompt": "x", "sha256": "0" * 64})
    refused(s, "music_gen.py", record_path=wrapper_only)
    refused(s, "cannot read", record_path=str(tmp_path / "missing.json"))


@needs_ffmpeg
def test_a_cloud_render_with_a_dated_terms_check_installs(tmp_path):
    s = staged(tmp_path, cloud=True, terms_checked="2026-12-01")
    prov, _line = mi.install(s["mastered"], "vigil", "Vigil", s["record"], root=s["root"])
    assert prov["render"]["terms_checked"] == "2026-12-01"


def test_targets_changed_since_mastering_are_refused(tmp_path):
    s = staged(tmp_path)
    path = os.path.join(s["root"], "data", "music", "targets.json")
    with open(path, encoding="utf-8") as f:
        t = json.load(f)
    dump(path, dict(t, loudness_lufs=-16.0))
    refused(s, "other targets")


@pytest.mark.parametrize("changes", [{"track_id": "Vigil"}, {"track_id": "../x"}, {"track_id": ""},
                                     {"title": "a/b"}, {"title": "..\\evil"}, {"title": " x"}, {"title": "x.mp3"},
                                     {"title": ""}, {"subdir": "../.."}, {"subdir": "a/b"}])
def test_bad_ids_titles_and_folders_are_refused(tmp_path, changes):
    refused(staged(tmp_path), "--id|--title|--subdir", **changes)


def test_without_ffmpeg_install_refuses_and_writes_nothing(tmp_path, monkeypatch):
    s = staged(tmp_path)
    monkeypatch.setattr(mi.shutil, "which", lambda name: None)
    refused(s, "ffmpeg is not on the PATH")


def test_the_map_line_escapes_a_quote_in_the_title():
    assert mi.bgm_map_line("oath", "bgm", "Jean's Oath") == \
        "    'oath': getAssetPath('/assets/sounds/bgm/Jean\\'s Oath.mp3'),"
    assert mi.bgm_map_line("oath", "", "Oath") == "    'oath': getAssetPath('/assets/sounds/Oath.mp3'),"
