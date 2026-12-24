"""Guards for the review board tool and the refusals added to the art tools in review.

Board: a sprite sheet is posted with a game-speed GIF, pixel art keeps its transparency, two files never land on
one name, take ids do not move, and audio that holds Sonniss or Freesound samples is never posted.
Art tools: names are checked before anything is generated, only a generated image is promoted, a trial portrait
never replaces the real record, and the ComfyUI client ignores proxies."""
import argparse
import json
import os
import socket
import sys
import threading

import pytest
from PIL import Image

import board_ops
import comfy_generate
import concept_gen
import portrait_fit
from test_art_tools import gen, promote

NOW = "2026-12-24T10:00Z"
FRAME_COLOURS = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 0, 255)]


def art_args(files, **over):
    base = dict(item="cave-bat-fly", title="Cave bat: fly", brief="b", lane="Sprites", lane_order=1, order=0,
                pixel=False, sheet=None, fps=None, frames=None, files=[str(f) for f in files], now=NOW)
    base.update(over)
    return argparse.Namespace(**base)


def sound_args(files, current=None):
    return argparse.Namespace(item="chest-open", cue="chest_open", family="Pilot SFX", family_order=0, order=0,
                              ask="Which take?", note=None, current=current, files=[str(f) for f in files], now=NOW)


def sheet_file(path, frame=16, colours=FRAME_COLOURS):
    """A one-row sprite sheet: each frame a solid colour on a transparent ground, so frames can be told apart."""
    im = Image.new("RGBA", (frame * len(colours), frame), (0, 0, 0, 0))
    for i, colour in enumerate(colours):
        im.paste(Image.new("RGBA", (frame - 4, frame - 4), colour), (i * frame + 2, 2))
    im.save(path)
    return path


def no_ffmpeg(calls):
    return lambda cmd, check: calls.append(cmd)


# ---------------------------------------------------------------- sprite sheets get an animation
def test_a_sprite_sheet_is_posted_with_a_gif_of_its_frames_at_game_speed(tmp_path):
    src = sheet_file(tmp_path / "fly_1.png")
    out = board_ops.cmd_art(art_args([src], sheet="4x1", fps=8), out_dir=str(tmp_path / "board"))
    sheet, anim = out["doc"]["cands"]
    assert sheet["id"] == "c1" and sheet["px"] is True and sheet["file"].endswith(".png") and "ref" not in sheet
    assert anim["id"] == "c1-anim" and anim["ref"] is True and anim["file"].endswith("fly_1_anim.gif")
    assert "4 frames, game speed 8 fps" in anim["note"] and "120 ms" in anim["note"] and out["files"] == [sheet["file"], anim["file"]]
    with Image.open(tmp_path / "board" / anim["file"]) as gif:
        assert gif.n_frames == 4 and gif.info["loop"] == 0
        centres = []
        for n in range(gif.n_frames):
            gif.seek(n)
            assert gif.info["duration"] == 120  # 125 ms at 8 fps, on the 10 ms steps a GIF can store
            frame = gif.convert("RGBA")
            centres.append(frame.getpixel((frame.width // 2, frame.height // 2)))
            assert frame.getpixel((0, 0))[3] == 0  # the transparent ground stays transparent
        assert gif.size == (16 * board_ops.GIF_MAX_SCALE, 16 * board_ops.GIF_MAX_SCALE)
    assert centres == FRAME_COLOURS  # the frames, in sheet order


def test_every_sheet_of_a_batch_gets_its_own_gif(tmp_path):
    files = [sheet_file(tmp_path / ("walk_%d.png" % n)) for n in (1, 2)]
    out = board_ops.cmd_art(art_args(files, sheet="4x1", fps=12, frames=3), out_dir=str(tmp_path / "board"))
    assert [c["id"] for c in out["doc"]["cands"]] == ["c1", "c1-anim", "c2", "c2-anim"]
    with Image.open(tmp_path / "board" / out["doc"]["cands"][3]["file"]) as gif:
        assert gif.n_frames == 3


@pytest.mark.parametrize("over, match", [
    (dict(sheet="4x1"), "needs --fps"),  # the speed is the game's, never a guess
    (dict(sheet="four", fps=8), "COLSxROWS"),
    (dict(sheet="3x1", fps=8), "does not divide"),
    (dict(sheet="4x1", fps=8, frames=9), "the sheet holds 4"),
    (dict(sheet="4x1", fps=0), "needs --fps"),
    (dict(sheet="4x1", fps=500), "1 to 50"),
])
def test_a_sheet_that_cannot_be_animated_as_asked_is_refused(tmp_path, over, match):
    with pytest.raises(board_ops.BoardError, match=match):
        board_ops.cmd_art(art_args([sheet_file(tmp_path / "s.png")], **over), out_dir=str(tmp_path / "board"))


def test_the_command_line_takes_the_sheet_options(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOV_BOARD_DIR", str(tmp_path / "board"))
    src = sheet_file(tmp_path / "idle.png")
    assert board_ops.main(["art", "--item", "bat-idle", "--title", "Bat", "--sheet", "4x1", "--fps", "6", str(src)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert [c["id"] for c in doc["doc"]["cands"]] == ["c1", "c1-anim"]
    assert board_ops.main(["art", "--item", "bat-idle", "--title", "Bat", "--sheet", "4x1", str(src)]) == 2
    assert "needs --fps" in capsys.readouterr().err


# ---------------------------------------------------------------- art copies
def test_pixel_art_keeps_its_transparent_background(tmp_path):
    src = sheet_file(tmp_path / "sprite.png")
    out = board_ops.cmd_art(art_args([src], pixel=True), out_dir=str(tmp_path / "board"))
    with Image.open(tmp_path / "board" / out["files"][0]) as im:
        assert im.mode == "RGBA" and im.getpixel((0, 0))[3] == 0 and im.getpixel((8, 8)) == FRAME_COLOURS[0]


def test_a_large_image_is_scaled_down_in_proportion(tmp_path):
    src = tmp_path / "big.png"
    Image.new("RGB", (3000, 1500), (10, 20, 30)).save(src)
    out = board_ops.cmd_art(art_args([src]), out_dir=str(tmp_path / "board"))
    with Image.open(tmp_path / "board" / out["files"][0]) as im:
        assert im.size == (board_ops.MAX_PX, board_ops.MAX_PX // 2)


def test_two_files_that_would_share_a_name_are_refused(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one, two = tmp_path / "a" / "take.png", tmp_path / "b" / "take.png"
    for p in (one, two):
        Image.new("RGB", (8, 8)).save(p)
    with pytest.raises(board_ops.BoardError, match="would both be posted as art/cave-bat-fly__take.jpg"):
        board_ops.cmd_art(art_args([one, two]), out_dir=str(tmp_path / "board"))
    spaced, under = tmp_path / "x y.wav", tmp_path / "x_y.wav"
    for p in (spaced, under):
        p.write_bytes(b"RIFF")
    with pytest.raises(board_ops.BoardError, match="would both be posted"):
        board_ops.cmd_sound(sound_args([spaced, under]), out_dir=str(tmp_path / "board"), run=no_ffmpeg([]),
                            root=str(tmp_path))


def test_a_record_that_is_not_an_object_does_not_crash_the_post(tmp_path):
    src = tmp_path / "c.png"
    Image.new("RGB", (8, 8)).save(src)
    (tmp_path / "c.json").write_text("[1, 2]", encoding="utf-8")
    out = board_ops.cmd_art(art_args([src]), out_dir=str(tmp_path / "board"))
    assert "note" not in out["doc"]["cands"][0]


# ---------------------------------------------------------------- sound
def _take(path, **record):
    path.write_bytes(b"RIFF")
    if record:
        (path.parent / (path.name + ".provenance.json")).write_text(json.dumps(record), encoding="utf-8")
    return path


def test_take_ids_do_not_move_when_a_reference_is_added(tmp_path):
    takes = [_take(tmp_path / "v0.wav"), _take(tmp_path / "v1.wav")]
    current = _take(tmp_path / "installed.wav")
    plain = board_ops.cmd_sound(sound_args(takes), out_dir=str(tmp_path / "b1"), run=no_ffmpeg([]), root=str(tmp_path))
    with_ref = board_ops.cmd_sound(sound_args(takes, current=str(current)), out_dir=str(tmp_path / "b2"),
                                   run=no_ffmpeg([]), root=str(tmp_path))
    assert [c["id"] for c in plain["doc"]["cells"]] == ["t1", "t2"]
    assert [c["id"] for c in with_ref["doc"]["cells"]] == ["ref", "t1", "t2"]


def test_the_review_copy_carries_no_tags_from_the_source(tmp_path):
    calls = []
    board_ops.cmd_sound(sound_args([_take(tmp_path / "v0.wav")]), out_dir=str(tmp_path / "b"), run=no_ffmpeg(calls),
                        root=str(tmp_path))
    cmd = calls[0]
    assert cmd[cmd.index("-map_metadata") + 1] == "-1" and cmd[cmd.index("-map") + 1] == "0:a:0"


def test_audio_that_holds_restricted_samples_is_never_posted(tmp_path):
    """The hard rule: Sonniss or Freesound audio does not go to a hosted page an agent publishes."""
    board, calls = tmp_path / "board", []
    flagged = _take(tmp_path / "door_v0.wav", third_party_audio=True, ai_restricted_audio=True)
    with pytest.raises(board_ops.BoardError, match="AI-restricted sample audio"):
        board_ops.cmd_sound(sound_args([_take(tmp_path / "ok.wav"), flagged]), out_dir=str(board),
                            run=no_ffmpeg(calls), root=str(tmp_path))
    assert calls == [] and not board.exists()  # refused before anything is transcoded or written

    original = tmp_path / "audio" / "sfx_src" / "sonniss_gdc"
    original.mkdir(parents=True)
    with pytest.raises(board_ops.BoardError, match="third-party original"):
        board_ops.cmd_sound(sound_args([_take(original / "boom.wav")]), out_dir=str(board), run=no_ffmpeg(calls),
                            root=str(tmp_path))

    installed = _take(tmp_path / "chest_open.wav")  # an installed cue: its record is in data/sfx/provenance/
    prov = tmp_path / "data" / "sfx" / "provenance"
    prov.mkdir(parents=True)
    (prov / "chest_open.json").write_text(json.dumps({"ai_restricted_audio": True}), encoding="utf-8")
    with pytest.raises(board_ops.BoardError, match="AI-restricted"):
        board_ops.cmd_sound(sound_args([_take(tmp_path / "ok2.wav")], current=str(installed)), out_dir=str(board),
                            run=no_ffmpeg(calls), root=str(tmp_path))
    assert calls == []


def test_kenney_originals_and_clean_takes_are_posted(tmp_path):
    kenney = tmp_path / "audio" / "sfx_src" / "kenney"
    kenney.mkdir(parents=True)
    clean = _take(tmp_path / "v0.wav", third_party_audio=True, ai_restricted_audio=False)
    out = board_ops.cmd_sound(sound_args([_take(kenney / "impact.wav"), clean]), out_dir=str(tmp_path / "board"),
                              run=no_ffmpeg([]), root=str(tmp_path))
    assert len(out["doc"]["cells"]) == 2


# ---------------------------------------------------------------- concept_gen
@pytest.mark.parametrize("name", ["../escape", "a/b", "a\\b", "", "has space"])
def test_a_run_name_that_is_not_a_plain_name_is_refused_before_anything_is_generated(tmp_path, name):
    marker = tmp_path / "codex_was_run"
    fake = tmp_path / "never.py"
    fake.write_text("open(%r, 'w').close()\n" % str(marker))
    a = argparse.Namespace(name=name, prompt="a golem", prompt_file=None, ref=[], count=1,
                           runs_dir=str(tmp_path / "runs"))
    with pytest.raises(SystemExit, match="--name"):
        concept_gen.cmd_gen(a, cmd=[sys.executable, str(fake)])
    assert not marker.exists() and not (tmp_path / "runs").exists()


def test_only_a_generated_image_is_promoted(tmp_path, fake_codex):
    """art/concepts/ is trusted as generator output when a reference is sent out, so promote is the gate."""
    stray = tmp_path / "photo.png"
    Image.new("RGB", (8, 8)).save(stray)
    with pytest.raises(SystemExit, match="no generation record"):
        promote(tmp_path, str(stray))
    (tmp_path / "photo.json").write_text(json.dumps({"note": "not a generation record"}), encoding="utf-8")
    with pytest.raises(SystemExit, match="not a generation record"):
        promote(tmp_path, str(stray))
    made = gen(tmp_path, fake_codex, count=1)[0]
    with pytest.raises(SystemExit, match="generated .png"):
        promote(tmp_path, made[:-4] + ".json")
    assert os.path.isfile(promote(tmp_path, made))


@pytest.mark.parametrize("field, value", [("view", "../x"), ("view", "Sad"), ("cls", "gorran\n"), ("cls", "../../x")])
def test_promote_refuses_names_that_are_not_plain(tmp_path, fake_codex, field, value):
    made = gen(tmp_path, fake_codex, count=1)[0]
    with pytest.raises(SystemExit):
        promote(tmp_path, made, **{field: value})
    assert not [f for f in os.listdir(tmp_path / "art" / "concepts") if f not in ("LOG.md", ".promote.lock")]


def test_a_reference_outside_the_repo_is_recorded_without_its_path(tmp_path):
    label = concept_gen.ref_label(str(tmp_path / "private folder" / "style.png"))
    assert label == "%s/style.png" % concept_gen.EXTERNAL_REF and "private folder" not in label
    inside = os.path.join(concept_gen.ROOT, "art", "concepts", "gorran", "x.png")
    assert concept_gen.ref_label(inside) == "art/concepts/gorran/x.png"


def test_no_log_cell_can_break_the_table():
    rec = {"prompt": "line one\nline | two", "refs": ["a|b"], "generator": "codex\n9", "date": "2026-12-24"}
    row = concept_gen.log_row("gorran/x.png", "gorran", "sad", rec, "note\nwith | bar", "P-1")
    assert "\n" not in row and row.count("|") == 8  # seven cells


def test_a_comfyui_pick_is_not_named_as_codex_output(tmp_path, fake_codex):
    made = gen(tmp_path, fake_codex, count=1)[0]
    side = made[:-4] + ".json"
    with open(side, encoding="utf-8") as f:
        rec = json.load(f)
    with open(side, "w", encoding="utf-8") as f:
        json.dump(dict(rec, generator="local ComfyUI, some_checkpoint"), f)
    assert "_comfyui_" in os.path.basename(promote(tmp_path, made))


def test_the_shipped_ref_roots_file_approves_only_dated_entries():
    with open(concept_gen.REF_ROOTS_FILE, encoding="utf-8") as f:
        entries = json.load(f)["roots"]
    dated = [e for e in entries if concept_gen.ISO_DATE.fullmatch(str(e.get("approved", "")))]
    roots = concept_gen.approved_roots()
    assert len(roots) == len(dated) and all(os.path.isdir(r) for r in roots)
    assert all(set(e) >= {"path", "approved", "note"} for e in entries)


# ---------------------------------------------------------------- portrait_fit, comfy_generate
def test_a_trial_portrait_does_not_replace_the_real_record(tmp_path, fake_codex):
    """--out-root is a trial: the record used to be written into the repo all the same."""
    dst = promote(tmp_path, gen(tmp_path, fake_codex, count=1)[0])
    real = tmp_path / "art" / "portraits" / "gorran_sad.json"
    real.parent.mkdir(parents=True)
    real.write_text('{"the": "shipped record"}', encoding="utf-8")
    trial = tmp_path / "trial"
    out = portrait_fit.install(dst, "gorran", "sad", root=str(tmp_path), out_root=str(trial))
    assert out.startswith(str(trial)) and real.read_text(encoding="utf-8") == '{"the": "shipped record"}'
    assert (trial / "art" / "portraits" / "gorran_sad.json").is_file()


def test_the_comfyui_client_does_not_send_requests_through_a_proxy(monkeypatch):
    """A proxy set in the environment used to receive the prompt and the guide image."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.settimeout(3)
    seen = []

    def serve():
        try:
            conn, _ = srv.accept()
            seen.append(conn.recv(200))
            conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}")
            conn.close()
        except OSError:
            pass

    worker = threading.Thread(target=serve)
    worker.start()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:%d" % srv.getsockname()[1])
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with pytest.raises(OSError):
        comfy_generate.get_json(comfy_generate.base_url(9) + "/system_stats", 2)  # nothing listens on port 9
    worker.join()
    srv.close()
    assert seen == []


# ---------------------------------------------------------------- the board check fails closed
def _sfx_take(path, **changes):
    """A take with an SFX render record that clears it: its own hash, and ai_restricted_audio false."""
    path.write_bytes(b"RIFF" + path.name.encode())
    rec = dict({"cue": "chest_open", "sha256": board_ops.sha256_file(str(path)), "third_party_audio": False,
                "ai_restricted_audio": False}, **changes)
    (path.parent / (path.name + ".provenance.json")).write_text(json.dumps(rec), encoding="utf-8")
    return path


def _post(tmp_path, take, calls):
    return board_ops.cmd_sound(sound_args([take]), out_dir=str(tmp_path / "board"), run=no_ffmpeg(calls),
                               root=str(tmp_path))


def test_a_cleared_sfx_take_is_posted(tmp_path):
    assert len(_post(tmp_path, _sfx_take(tmp_path / "v0.wav"), [])["doc"]["cells"]) == 1


@pytest.mark.parametrize("changes, match", [
    ({"ai_restricted_audio": None}, "does not say"),
    ({"ai_restricted_audio": "false"}, "does not say"),
    ({"sha256": "0" * 64}, "describes another file"),
])
def test_an_sfx_record_that_does_not_clear_this_file_refuses_it(tmp_path, changes, match):
    calls = []
    with pytest.raises(board_ops.BoardError, match=match):
        _post(tmp_path, _sfx_take(tmp_path / "v0.wav", **changes), calls)
    assert calls == []


def test_a_record_that_cannot_be_read_refuses_the_take(tmp_path):
    take = _take(tmp_path / "v0.wav")
    (tmp_path / "v0.wav.provenance.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(board_ops.BoardError, match="cannot be read"):
        _post(tmp_path, take, [])


def test_a_stray_record_beside_an_installed_cue_does_not_hide_its_real_record(tmp_path):
    take = _take(tmp_path / "chest_open.wav")
    (tmp_path / "chest_open.json").write_text(json.dumps({"note": "unrelated"}), encoding="utf-8")
    prov = tmp_path / "data" / "sfx" / "provenance"
    prov.mkdir(parents=True)
    (prov / "chest_open.json").write_text(json.dumps({"ai_restricted_audio": True}), encoding="utf-8")
    with pytest.raises(board_ops.BoardError, match="AI-restricted"):
        _post(tmp_path, take, [])


def test_names_that_differ_only_in_case_are_one_name(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one, two = _take(tmp_path / "a" / "Take.wav"), _take(tmp_path / "b" / "take.wav")
    with pytest.raises(board_ops.BoardError, match="would both be posted"):
        board_ops.cmd_sound(sound_args([one, two]), out_dir=str(tmp_path / "board"), run=no_ffmpeg([]),
                            root=str(tmp_path))
