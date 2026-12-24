"""Tests for tools/art (concept_gen, comfy_generate, portrait_fit) and tools/board/board_ops.

No network: a fake Codex CLI writes the image, ComfyUI is only dry-run, ffmpeg is replaced by a stub.
Run: python -m pytest tools/art/tests -q
"""
import argparse
import datetime
import json
import os

import pytest
from PIL import Image

import board_ops
import comfy_generate
import concept_gen
import portrait_fit

HERE = os.path.dirname(os.path.abspath(__file__))


def gen(tmp_path, fake_codex, name="gorran_sad", count=2):
    a = argparse.Namespace(name=name, prompt="a stone golem, sorrowful", prompt_file=None, ref=[], count=count,
                           runs_dir=str(tmp_path / "runs"))
    return concept_gen.cmd_gen(a, cmd=fake_codex, today=datetime.date(2026, 12, 20))


def promote(tmp_path, src, cls="gorran", view="sad"):
    concepts = tmp_path / "art" / "concepts"
    concepts.mkdir(parents=True, exist_ok=True)
    log = concepts / "LOG.md"
    if not log.exists():
        log.write_text("| file |\n|---|\n", encoding="utf-8")
    a = argparse.Namespace(src=src, cls=cls, view=view, id="P-GORRAN", notes="on brief | eyes dimmer")
    return concept_gen.cmd_promote(a, concepts_dir=str(concepts), log_path=str(log))


def test_gen_writes_images_records_and_sheet_and_a_rerun_adds(tmp_path, fake_codex):
    made = gen(tmp_path, fake_codex)
    assert [os.path.basename(m) for m in made] == ["gorran_sad_1.png", "gorran_sad_2.png"]
    rec = json.load(open(made[0][:-4] + ".json", encoding="utf-8"))
    assert rec["prompt"] == "a stone golem, sorrowful" and rec["date"] == "2026-12-20" and rec["refs"] == []
    assert os.path.isfile(os.path.join(os.path.dirname(made[0]), "gorran_sad_sheet.png"))
    assert os.path.basename(gen(tmp_path, fake_codex, count=1)[0]) == "gorran_sad_3.png"


def test_promote_copies_logs_and_refuses_a_second_time(tmp_path, fake_codex):
    made = gen(tmp_path, fake_codex, count=1)
    dst = promote(tmp_path, made[0])
    assert os.path.basename(dst) == "gorran_pgorran_sad_codex_2026-12-20.png"
    side = json.load(open(dst[:-4] + ".json", encoding="utf-8"))
    assert side["request"]["class"] == "gorran" and side["request"]["view"] == "sad"
    log = (tmp_path / "art" / "concepts" / "LOG.md").read_text(encoding="utf-8")
    assert "gorran/gorran_pgorran_sad_codex_2026-12-20.png" in log and "eyes dimmer" in log
    assert "on brief / eyes dimmer" in log  # a pipe in the notes must not break the table
    with pytest.raises(SystemExit):
        promote(tmp_path, made[0])


def test_reference_outside_the_concept_folders_is_refused():
    shipped = os.path.join(concept_gen.ROOT, "frontend", "public", "assets", "portraits", "gorran", "neutral.png")
    with pytest.raises(SystemExit):
        concept_gen.check_ref(shipped, roots_file=os.path.join(HERE, "no_such_file.json"))


def test_reference_root_needs_a_dated_approval(tmp_path):
    shipped = os.path.join(concept_gen.ROOT, "frontend", "public", "assets", "portraits", "gorran", "neutral.png")
    roots = tmp_path / "ref_roots.json"
    roots.write_text(json.dumps({"roots": [{"path": "frontend/public/assets/portraits", "approved": ""}]}))
    with pytest.raises(SystemExit):
        concept_gen.check_ref(shipped, roots_file=str(roots))
    roots.write_text(json.dumps({"roots": [{"path": "frontend/public/assets/portraits", "approved": "2026-12-21"}]}))
    assert concept_gen.check_ref(shipped, roots_file=str(roots)) == os.path.realpath(shipped)


def test_concept_class_takes_categories_and_ids_only():
    assert concept_gen.concept_class("portrait") == "portrait"
    assert concept_gen.concept_class("votha_krr") == "votha_krr"
    with pytest.raises(argparse.ArgumentTypeError):
        concept_gen.concept_class("Gorran Sad")


def test_comfy_is_local_only_and_styles_set_lora_and_size(capsys):
    with pytest.raises(SystemExit):
        comfy_generate.parse_args(["x", "--subject", "y", "--host", "10.0.0.2"])
    a = comfy_generate.parse_args(["gorran", "--style", "portrait", "--subject", "a stone golem"])
    wf = comfy_generate.build_workflow(a, a.subject)
    assert "2" not in wf and wf["5"]["inputs"] == {**wf["5"]["inputs"], "width": 704, "height": 1024}
    assert "a stone golem" in wf["3"]["inputs"]["text"]
    s = comfy_generate.parse_args(["bat", "--subject", "cave bat"])
    assert "2" in comfy_generate.build_workflow(s, s.subject)
    assert comfy_generate.main(["bat", "--subject", "cave bat", "--dry-run"]) == 0  # no network on a dry run
    assert "pixel art" in capsys.readouterr().out


def test_no_style_template_names_a_work():
    text = json.dumps(comfy_generate.STYLES).lower()
    for word in ("snes", "nintendo", "zelda", "final fantasy", "dark souls", "berserk", "tolkien"):
        assert word not in text


def test_portrait_fit_installs_at_size_with_a_record_and_never_overwrites(tmp_path, fake_codex):
    dst = promote(tmp_path, gen(tmp_path, fake_codex, count=1)[0])
    out = portrait_fit.install(dst, "gorran", "sad", root=str(tmp_path))
    with Image.open(out) as im:
        assert im.size == (328, 468)
    rec = json.load(open(tmp_path / "art" / "portraits" / "gorran_sad.json", encoding="utf-8"))
    assert rec["source"]["file"].startswith("art/concepts/gorran/") and rec["sha256"] == portrait_fit.sha256_file(out)
    with pytest.raises(portrait_fit.FitError):
        portrait_fit.install(dst, "gorran", "sad", root=str(tmp_path))
    portrait_fit.install(dst, "gorran", "sad", force=True, root=str(tmp_path))
    assert portrait_fit.missing(str(tmp_path))["gorran"] == [e for e in portrait_fit.EMOTIONS if e != "sad"]


def test_portrait_fit_refuses_unpromoted_sources_bad_crops_and_unknown_emotions(tmp_path, fake_codex):
    made = gen(tmp_path, fake_codex, count=1)
    with pytest.raises(portrait_fit.FitError):  # a review-folder image was never picked
        portrait_fit.install(made[0], "gorran", "sad", root=str(tmp_path))
    dst = promote(tmp_path, made[0])
    with pytest.raises(portrait_fit.FitError):
        portrait_fit.install(dst, "gorran", "furious", root=str(tmp_path))
    with pytest.raises(portrait_fit.FitError):  # wrong proportions
        portrait_fit.install(dst, "gorran", "sad", crop=(0, 0, 800, 800), root=str(tmp_path))
    with pytest.raises(portrait_fit.FitError):  # would be scaled up
        portrait_fit.install(dst, "gorran", "sad", crop=(0, 0, 164, 234), root=str(tmp_path))


def test_emotions_match_what_the_game_ships():
    base = os.path.join(portrait_fit.ROOT, portrait_fit.PORTRAITS, "jean")
    shipped = {f[:-4] for f in os.listdir(base) if f.endswith(".png") and "_" not in f}
    assert shipped == set(portrait_fit.EMOTIONS)


def test_board_art_entry_uses_names_the_page_will_serve(tmp_path, fake_codex):
    made = gen(tmp_path, fake_codex)
    a = argparse.Namespace(item="gorran-sad", title="Gorran: sad", brief="b", lane="Portraits", lane_order=1, order=0,
                           pixel=False, files=made, now="2026-12-20T10:00Z")
    out = board_ops.cmd_art(a, out_dir=str(tmp_path / "board"))
    assert out["collection"] == "art" and out["id"] == "gorran-sad" and out["doc"]["status"] == "review"
    for cand, rel in zip(out["doc"]["cands"], out["files"]):
        assert cand["file"] == rel and board_ops.re.fullmatch(r"art/[A-Za-z0-9_.\-]+", rel)
        with Image.open(tmp_path / "board" / rel) as im:
            assert max(im.size) <= board_ops.MAX_PX
        assert "2026-12-20" in cand["note"]


def test_board_sound_entry_transcodes_without_reading_audio(tmp_path):
    take = tmp_path / "chest open_v0.wav"
    take.write_bytes(b"RIFF")
    (tmp_path / "chest open_v0.wav.provenance.json").write_text(json.dumps(
        {"metrics": {"level_dbfs": -17.02, "peak_dbfs": -6.5, "len_s": 0.412}}))
    calls = []
    a = argparse.Namespace(item="chest-open", cue="chest_open", family="Pilot SFX", family_order=0, order=0,
                           ask="Which take?", note=None, current=None, files=[str(take)], now="2026-12-20T10:00Z")
    out = board_ops.cmd_sound(a, out_dir=str(tmp_path / "board"), run=lambda cmd, check: calls.append(cmd))
    cell = out["doc"]["cells"][0]
    assert cell["file"] == "audio/chest-open__chest_open_v0.mp3" and cell["meta"] == "-17.0 dBFS, peak -6.5, 0.41 s"
    assert calls[0][0] == "ffmpeg" and calls[0][-1].endswith(".mp3")
