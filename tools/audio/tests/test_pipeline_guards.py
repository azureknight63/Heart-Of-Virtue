"""Guards for the refusals added in review: each test fails when its check is taken out of the tool.

Licence gate and add-source helper (paths, dates, ids), the sample index (hostile files and queries), the music
editor (silent segment, ending-only timeline, unreadable WAV header), the music generator (key-shaped prompt, prompt
changed mid-run, no machine path in the record) and the installer (terms date, missing hashes)."""
import datetime
import json
import os
import struct
import threading

import numpy as np
import pytest

import music_edit as me
import music_gen as mg
import music_install as mi
import sfx_add_source as add
import sfx_dsp
import sfx_index as ix
import sfx_sources as srcs
from test_music_gen import GOOD, prompt, tools, tree
from test_music_install import dump, staged
from test_sfx_gate import _kenney, _sonniss, _sources, _text, _wav


def _allowlist(root):
    return srcs.load_allowlist(srcs.allowlist_path(str(root)))


def _record_errors(root, rid, **changes):
    rec = dict(_sources(root)["sources"][rid], **changes)
    return srcs.record_errors(rec, _allowlist(root), str(root))


# ---------------------------------------------------------------- licence gate
@pytest.mark.parametrize("rel, inside", [
    ("audio/sfx_src/kenney/a.wav", True),
    ("audio/sfx_src/kenney/../sonniss_gdc/a.wav", False),  # says kenney, is not
    ("audio/sfx_src/sonniss_gdc/a.wav", False),
    ("../audio/sfx_src/kenney/a.wav", False),
    ("C:/audio/sfx_src/kenney/a.wav", False),
])
def test_a_record_file_must_sit_in_its_own_source_folder(rel, inside):
    assert srcs.in_source_folder(rel, "kenney") is inside


def test_a_record_pointing_into_another_source_folder_is_refused(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    assert _record_errors(root, rid) == []
    errs = _record_errors(root, rid, file="audio/sfx_src/kenney/../sonniss_gdc/x.wav")
    assert any("must live under audio/sfx_src/kenney/" in e for e in errs), errs


def test_a_licence_snapshot_outside_its_folder_is_refused(repo):
    """Any existing file with a matching hash used to pass as licence evidence."""
    root, dl = repo
    rid = _kenney(root, dl)
    rec = _sources(root)["sources"][rid]
    stray = dict(rec["licence_snapshot"], path=rec["file"], sha256=rec["sha256"])  # a real file, a true hash
    errs = _record_errors(root, rid, licence_snapshot=stray)
    assert any("licence_snapshot must be a file under data/sfx/licences/kenney/" in e for e in errs), errs
    assert any("must be an object" in e for e in _record_errors(root, rid, licence_snapshot="x"))


@pytest.mark.parametrize("retrieved", ["next week", "2026/09/01", "9999"])
def test_a_retrieved_date_that_is_not_a_date_is_refused(repo, retrieved):
    """Compared as text, "9999" or "next week" sorted after the licence date and passed."""
    root, dl = repo
    assert _sonniss(root, dl) == 0
    assert _record_errors(root, "sonniss_gdc_s") == []
    errs = _record_errors(root, "sonniss_gdc_s", retrieved=retrieved)
    assert any("cannot be compared" in e for e in errs), errs


def test_a_download_from_before_the_licence_version_is_refused(repo):
    root, dl = repo
    assert _sonniss(root, dl) == 0
    assert any("before licence version" in e for e in _record_errors(root, "sonniss_gdc_s", retrieved="2026-08-01"))


def test_a_file_claimed_by_two_records_is_reported(repo):
    root, dl = repo
    rid = _kenney(root, dl)
    data = _sources(root)
    data["sources"]["kenney_copy"] = dict(data["sources"][rid], id="kenney_copy")
    add.write_json(srcs.sources_path(str(root)), data)
    errs = srcs.audit_registry(_allowlist(root), _sources(root), str(root))
    assert any("already belongs to record" in e for e in errs), errs


# ---------------------------------------------------------------- add-source helper
def _files(root):
    return sorted(os.path.relpath(os.path.join(d, f), str(root)).replace("\\", "/")
                  for d, _dirs, fs in os.walk(str(root)) for f in fs)


@pytest.mark.parametrize("rid", ["../escape", "a/b", "a\\b", "C:x", "Upper", ""])
def test_an_id_that_is_not_a_plain_name_copies_nothing(repo, rid):
    root, dl = repo
    before = _files(root)
    argv = ["--root", str(root), "kenney", "--file", _wav(dl / "impact.wav"), "--pack-url", "https://kenney.nl/x",
            "--licence-file", _text(dl / "License.txt", "CC0"), "--id", rid]
    if rid == "":
        return  # an empty --id means "derive it"; nothing to refuse
    assert add.main(argv) == 2
    assert _files(root) == before and _sources(root) == {"sources": {}}


def test_a_missing_input_is_refused_before_the_first_copy(repo):
    root, dl = repo
    before = _files(root)
    argv = ["--root", str(root), "kenney", "--file", _wav(dl / "impact.wav"), "--pack-url", "https://kenney.nl/x",
            "--licence-file", str(dl / "no_such_licence.txt")]
    assert add.main(argv) == 2
    assert _files(root) == before  # the sample was not copied and left behind


@pytest.mark.parametrize("fid", ["../../evil", "12ab", "Sound 7"])  # the middle one is stopped by this check alone
def test_a_freesound_id_that_is_not_a_number_copies_nothing(repo, fid):
    root, dl = repo
    add.main(["--root", str(root), "vet-uploader", "--username", "fieldrec", "--note", "test"])
    before = _files(root)
    api = {"id": fid, "username": "fieldrec", "license": "Creative Commons 0"}
    code = add.main(["--root", str(root), "freesound", "--file", _wav(dl / "f.wav"), "--api-json",
                     _text(dl / "f.json", json.dumps(api)), "--licence-page", _text(dl / "cc0.html", "<p>CC0</p>")])
    assert code == 2 and _files(root) == before


def test_store_refuses_a_name_that_leaves_its_folder(repo):
    root, dl = repo
    with pytest.raises(SystemExit, match="outside"):
        add.store(str(root), _wav(dl / "x.wav"), "audio/sfx_src/kenney", "../../x.wav")


def test_retrieved_must_be_a_date_on_the_command_line(repo, capsys):
    root, dl = repo
    with pytest.raises(SystemExit):
        _sonniss(root, dl, retrieved="tomorrow")
    assert "YYYY-MM-DD" in capsys.readouterr().err


# ---------------------------------------------------------------- noise clock
def test_lfsr_noise_runs_at_the_rate_asked_for():
    """A whole-sample hold clocked 8000 Hz at 8820 Hz (44100 / 5)."""
    x = sfx_dsp.lfsr_noise(sfx_dsp.RATE, np.random.default_rng(1), 8000)
    assert len(x) == sfx_dsp.RATE
    steps = 1 + int(np.count_nonzero(np.diff(np.floor(np.arange(sfx_dsp.RATE) * 8000 / sfx_dsp.RATE))))
    assert steps == 8000
    runs = np.diff(np.flatnonzero(np.diff(x) != 0))
    assert runs.min() >= 5  # no value is held for less than one clock period (5.5 samples)
    with pytest.raises(ValueError, match="above 0"):
        sfx_dsp.lfsr_noise(10, np.random.default_rng(1), 0)


# ---------------------------------------------------------------- sample index
def test_a_wav_header_claiming_billions_of_table_entries_returns_at_once(tmp_path):
    path = tmp_path / "x.wav"
    ds = struct.pack("<QQQI", 0, 0, 0, 0xFFFFFFFF)
    path.write_bytes(b"RF64" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE" + b"ds64" + struct.pack("<I", len(ds)) + ds)
    done = threading.Event()
    worker = threading.Thread(target=lambda: (ix.parse_wav_info(str(path)), done.set()), daemon=True)
    worker.start()
    assert done.wait(10), "parse_wav_info is still looping over a table the file does not hold"


def test_samples_that_are_not_numbers_are_refused():
    x = np.zeros(4800)
    x[10] = np.nan
    with pytest.raises(ValueError, match="NaN or infinite"):
        ix.analyze_samples(x)


def test_a_text_query_sqlite_cannot_parse_is_an_error_message_not_a_crash(tmp_path, capsys):
    db, lib = str(tmp_path / "i.sqlite"), tmp_path / "lib"
    lib.mkdir()
    ix.build_index(str(lib), db, quiet=True)
    with pytest.raises(ix.IndexError_, match="cannot run that search"):
        ix.search_index(db, text='"unbalanced')
    assert ix.main(["search", "--db", db, "--text", '"unbalanced']) == 2
    with pytest.raises(SystemExit):
        ix.main(["search", "--db", db, "--k", "0"])


# ---------------------------------------------------------------- music editor
def _bars(n=8, bpm=120.0):
    """n bars, each a different sine, so a bar can be told from silence and from its neighbours."""
    bar = int(4 * 60.0 / bpm * me.RATE)
    t = np.arange(bar) / me.RATE
    src = np.zeros((n * bar, 2))
    for k in range(n):
        src[k * bar:(k + 1) * bar] = (0.5 * np.sin(2 * np.pi * (200 + 100 * k) * t))[:, None]
    return src, bar, {"bpm": bpm, "beats_per_bar": 4, "first_downbeat_s": 0.0}


def test_a_later_item_that_starts_at_the_source_start_is_not_silent():
    """Its slice began `lead` samples before the source, came back empty and rendered a silent bar."""
    src, bar, grid = _bars()
    out, _rec = me.render({"source": grid, "timeline": [{"bars": [2, 3]}, {"bars": [0, 1]}]}, src)
    second = out[bar + bar // 4: bar + bar // 2]
    assert float(np.sqrt((second ** 2).mean())) > 0.1


def test_a_timeline_with_only_an_ending_is_refused():
    src, _bar, grid = _bars()
    with pytest.raises(me.EditError, match="at least one bars item"):
        me.render({"source": grid, "timeline": [{"ending": {"hit_s": [1.0, 1.5], "tail_s": 2.0}}]}, src)


def test_a_wav_the_wave_module_cannot_read_goes_to_ffmpeg(tmp_path, monkeypatch):
    """A float WAV (format tag 3) raised wave.Error before the ffmpeg branch was reached."""
    path = tmp_path / "float.wav"
    data = np.zeros(8, "<f4").tobytes()
    fmt = struct.pack("<IHHIIHH", 16, 3, 2, me.RATE, me.RATE * 8, 8, 32)
    head = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + fmt
    path.write_bytes(head + b"data" + struct.pack("<I", len(data)) + data)
    calls = []

    class Done:
        stdout = np.zeros(8, "<f4").tobytes()

    monkeypatch.setattr(me.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or Done())
    assert me.load_audio(str(path)).shape == (4, 2) and calls and calls[0][0] == "ffmpeg"


def test_an_edit_file_may_not_name_a_network_path_as_its_source(tmp_path, capsys):
    source = {"file": "\\\\host\\share\\x.wav", "bpm": 120, "beats_per_bar": 4, "first_downbeat_s": 0.0}
    edit = dump(tmp_path / "e.json", {"source": source, "timeline": [{"bars": [0, 1]}]})
    assert me.main(["render", edit, "--out", str(tmp_path / "o.wav")]) == 2
    assert "network or device path" in capsys.readouterr().err


# ---------------------------------------------------------------- music generator
SECRET = "AIza" + "Sy" + "D" * 33  # the shape of a Google API key, not one


def test_a_prompt_holding_something_key_shaped_is_refused_and_not_echoed(tmp_path):
    with pytest.raises(mg.GenError) as e:
        mg.check(prompt(tmp_path, GOOD + " " + SECRET), tree(tmp_path))
    assert "shaped like a key" in str(e.value) and SECRET not in str(e.value) and SECRET[:12] not in str(e.value)
    assert mg.prompt_problems(GOOD, []) == []


def test_a_prompt_changed_after_the_check_stops_the_run(tmp_path):
    """The wrapper reads the prompt file itself, so the text sent could differ from the text checked."""
    root, env, calls = tree(tmp_path), tools(tmp_path), []
    p = prompt(tmp_path)

    def runner(cmd):
        calls.append(cmd)
        os.makedirs(os.path.dirname(cmd[-1]), exist_ok=True)
        with open(cmd[-1], "wb") as f:
            f.write(b"RIFF fake")
        with open(p, "w", encoding="utf-8") as f:  # someone edits the prompt between two renders
            f.write("in the style of Hans Zimmer")
        return 0

    with pytest.raises(mg.GenError, match="changed after it was checked; 1 of 2"):
        mg.lyria(p, "run", "2026-12-01", count=2, root=root, runner=runner, environ=env, out=lambda s: None)
    assert len(calls) == 1


def test_the_render_record_names_the_tool_not_this_machine(tmp_path):
    root, env = tree(tmp_path), tools(tmp_path)

    def runner(cmd):
        os.makedirs(os.path.dirname(cmd[-1]), exist_ok=True)
        with open(cmd[-1], "wb") as f:
            f.write(b"RIFF fake")
        return 0

    made = mg.lyria(prompt(tmp_path), "run", "2026-12-01", root=root, runner=runner, environ=env, out=lambda s: None)
    with open(made[0] + ".record.json", encoding="utf-8") as f:
        text = f.read()
    assert json.loads(text)["tool"] == "gemini-api/mc_gemini.py"
    assert str(tmp_path) not in text and str(tmp_path).replace("\\", "\\\\") not in text


def test_the_default_tools_folder_is_not_a_path_typed_into_the_source():
    with open(mg.__file__, encoding="utf-8") as f:
        assert "C:\\Users" not in f.read()
    assert os.path.basename(mg.DEFAULT_TOOLS_DIR) == "metalclash-audio-tools"


# ---------------------------------------------------------------- music installer
def _refused(s, match, **kw):
    with pytest.raises(mi.InstallError, match=match):
        mi.install(s["mastered"], "track", "Title", kw.pop("record", s["record"]), kw.pop("edit_path", s["edit"]),
                   root=s["root"], **kw)


@pytest.mark.parametrize("terms", ["yes", "20-12-2026", (datetime.date.today() + datetime.timedelta(days=400)).isoformat()])
def test_a_cloud_render_needs_a_real_past_terms_date(tmp_path, terms):
    """Any truthy value used to pass."""
    _refused(staged(tmp_path, cloud=True, terms_checked=terms), "terms check")


def test_a_chain_with_its_hashes_missing_is_refused(tmp_path):
    """None != None is False: an edit record with no hash and a master with no source hash matched each other."""
    s = staged(tmp_path, edited=True)
    with open(s["edit"], encoding="utf-8") as f:
        edit = json.load(f)
    with open(s["mastered"] + ".master.json", encoding="utf-8") as f:
        master = json.load(f)
    no_hash = dump(tmp_path / "e.json", {k: v for k, v in edit.items() if k != "sha256"})
    _refused(s, "no sha256 of its output", edit_path=no_hash)
    dump(s["mastered"] + ".master.json", dict(master, source={"file": "edit.wav"}))
    _refused(s, "does not say which file", edit_path=no_hash)


def test_the_shipped_record_drops_the_wrapper_records_local_detail():
    wrapper = {"model": "m", "interaction_id": "i", "out": "C:\\Users\\someone\\x.wav"}
    kept = mi._shipped_render_record({"prompt": "p", "wrapper_record": wrapper})
    assert kept == {"prompt": "p", "wrapper_record": {"model": "m", "interaction_id": "i"}}


# ---------------------------------------------------------------- evidence is tied to its record
def test_a_freesound_record_must_match_its_saved_api_record(repo):
    """The API folder is shared: a true hash of another sound's JSON is not evidence for this sound."""
    from test_sfx_gate import _freesound
    root, dl = repo
    add.main(["--root", str(root), "vet-uploader", "--username", "fieldrec", "--note", "test"])
    add.main(["--root", str(root), "vet-uploader", "--username", "someone_else", "--note", "test"])
    mine, other = _freesound(root, dl, fid=4242), _freesound(root, dl, username="someone_else", fid=77)
    assert _record_errors(root, mine) == []
    borrowed = _sources(root)["sources"][other]["api_json"]
    errs = _record_errors(root, mine, api_json=borrowed)
    assert any("API record's id" in e for e in errs) and any("API record's username" in e for e in errs), errs
    assert any("API record's license" in e for e in _record_errors(root, mine, api_license="Attribution"))


def test_a_picture_is_drawn_only_for_the_audio_the_record_describes(tmp_path):
    import sfx_audition
    wav = tmp_path / "v0.wav"
    wav.write_bytes(b"RIFF one")
    clean = {"third_party_audio": False, "ai_restricted_audio": False, "sha256": srcs.sha256_file(str(wav))}
    assert sfx_audition.may_draw(clean, str(wav)) is True
    assert sfx_audition.may_draw(dict(clean, ai_restricted_audio=True), str(wav)) is False
    assert sfx_audition.may_draw({k: v for k, v in clean.items() if k != "third_party_audio"}, str(wav)) is False
    wav.write_bytes(b"RIFF replaced by other audio")
    assert sfx_audition.may_draw(clean, str(wav)) is False


@pytest.mark.parametrize("changes", [
    {"engine": "Lyria 3 (Gemini API)"},  # a cloud engine recorded as local
    {"wrapper_record": {"model": "m"}},
])
def test_a_cloud_render_cannot_skip_the_terms_check_by_saying_it_is_local(tmp_path, changes):
    _refused(staged(tmp_path, **changes), "terms check")


def test_a_render_record_must_say_whether_it_was_a_cloud_render(tmp_path):
    _refused(staged(tmp_path, cloud=None), "does not say whether")
