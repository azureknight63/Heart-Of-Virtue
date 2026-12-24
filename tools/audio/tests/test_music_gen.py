"""Music renders and their records (tools/audio/music_gen.py).
Rules: docs/audio/music-pipeline.md (text prompts only, no artist or work named, no audio as an input; a dated terms
check before a cloud render ships; no agent reads the key). No test here renders anything: the runner is a stub."""
import hashlib
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import music_gen as mg  # noqa: E402

GOOD = "Slow modal lament for solo lute and low strings, 72 BPM, D dorian, sparse, candle-lit chapel, no vocals.\n"
KEY_WORDS = ("GEMINI_API_KEY", "gemini_api_key", ".metalclash", "MC_GEMINI_KEY_FILE")


def tree(tmp_path, terms=("Hans Zimmer", "Zelda", "Suno", "Udio", "Bach", "Dungeons & Dragons")):
    root = tmp_path / "root"
    (root / "data" / "music").mkdir(parents=True)
    (root / "data" / "music" / "prompt_denylist.txt").write_text(
        "# a comment\n\n" + "\n".join(terms) + "\nLyria  # trailing comment\n", encoding="utf-8")
    return str(root)


def prompt(tmp_path, text=GOOD, name="p.txt"):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return str(path)


def tools(tmp_path):
    """A stand-in for the tools folder outside the repo: the two files exist, neither is ever run."""
    folder = tmp_path / "tools" / "gemini-api"
    (folder / "Scripts").mkdir(parents=True, exist_ok=True)
    (folder / "Scripts" / "python.exe").write_bytes(b"")
    (folder / "mc_gemini.py").write_text("raise SystemExit('never run in tests')\n", encoding="utf-8")
    return {mg.TOOLS_ENV: str(tmp_path / "tools")}


# ---------------------------------------------------------------- check
def test_a_plain_prompt_passes(tmp_path):
    assert mg.check(prompt(tmp_path), tree(tmp_path)) == GOOD


@pytest.mark.parametrize("text", ["", "   \n\t\n"])
def test_an_empty_prompt_is_refused(tmp_path, text):
    with pytest.raises(mg.GenError, match="empty"):
        mg.check(prompt(tmp_path, text), tree(tmp_path))


@pytest.mark.parametrize("text, named", [
    ("An epic theme like Hans Zimmer would write", "Hans Zimmer"),
    ("overworld music, ZELDA-style", "Zelda"),
    ("hans\nzimmer brass", "Hans Zimmer"),
    ("a fugue after Bach.", "Bach"),
    ("tavern music for Dungeons and Dragons", None),  # '&' and 'and' are different spellings: both are listed
    ("made with (suno)", "Suno"),
])
def test_a_named_artist_work_or_brand_is_refused(tmp_path, text, named):
    root = tree(tmp_path)
    if named is None:
        assert mg.prompt_problems(text, mg.read_denylist(root)) == []
        return
    with pytest.raises(mg.GenError, match="names: .*%s" % named):
        mg.check(prompt(tmp_path, text), root)


def test_a_name_inside_another_word_is_not_a_match(tmp_path):
    terms = mg.read_denylist(tree(tmp_path))
    assert mg.prompt_problems("a studio recording with clean audio, bachelor's lute", terms) == []


@pytest.mark.parametrize("text", ["like this: C:\\renders\\theme.mp3", "continue ref.wav in the same key",
                                  "like https://example.com/track"])
def test_a_prompt_that_points_at_audio_is_refused(tmp_path, text):
    with pytest.raises(mg.GenError, match="no audio as an input"):
        mg.check(prompt(tmp_path, text), tree(tmp_path))


def test_a_prompt_that_is_not_text_is_refused(tmp_path):
    root = tree(tmp_path)
    with pytest.raises(mg.GenError, match="not UTF-8"):
        mg.check(prompt(tmp_path, b"RIFF\xff\xfe\x00\x00WAVE"), root)
    with pytest.raises(mg.GenError, match="plain text"):
        mg.check(prompt(tmp_path, "lute\x00\x01 and drum"), root)
    with pytest.raises(mg.GenError, match="cannot read"):
        mg.check(str(tmp_path / "missing.txt"), root)


def test_without_a_denylist_nothing_passes(tmp_path):
    with pytest.raises(mg.GenError, match="denylist"):
        mg.check(prompt(tmp_path), str(tmp_path))
    root = tree(tmp_path)
    with open(os.path.join(root, "data", "music", "prompt_denylist.txt"), "w", encoding="utf-8") as f:
        f.write("# only a comment\n")
    with pytest.raises(mg.GenError, match="empty"):
        mg.check(prompt(tmp_path), root)


def test_the_repo_denylist_and_example_prompt_agree():
    terms = mg.read_denylist()
    assert len(terms) >= 40 and "Suno" in terms and "Hans Zimmer" in terms
    prompts = os.path.join(mg.ROOT, "data", "music", "prompts")
    files = [f for f in sorted(os.listdir(prompts)) if f.endswith(".txt")]
    assert files, "the example prompt is missing"
    for name in files:
        assert mg.check(os.path.join(prompts, name))


def test_the_command_line_check(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(mg, "ROOT", tree(tmp_path))
    assert mg.main(["check", prompt(tmp_path)]) == 0
    assert "passes" in capsys.readouterr().out
    assert mg.main(["check", prompt(tmp_path, "like Zelda", "bad.txt")]) == 2
    assert "no artist or work named" in capsys.readouterr().err


# ---------------------------------------------------------------- lyria
def test_lyria_refuses_without_a_dated_terms_check(tmp_path):
    root, calls = tree(tmp_path), []
    for value in (None, ""):
        with pytest.raises(mg.GenError, match="terms check"):
            mg.lyria(prompt(tmp_path), "run", value, root=root, runner=calls.append, environ=tools(tmp_path))
    for value in ("yes", "20-12-2026", "2999-01-01"):
        with pytest.raises(mg.GenError, match="date|future"):
            mg.lyria(prompt(tmp_path), "run", value, root=root, runner=calls.append, environ=tools(tmp_path))
    assert calls == [] and not os.path.exists(os.path.join(root, "reports"))


def test_the_command_line_requires_the_flag(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(mg, "ROOT", tree(tmp_path))
    assert mg.main(["lyria", prompt(tmp_path), "--name", "run", "--dry-run"]) == 2
    assert "--terms-checked" in capsys.readouterr().err


def test_lyria_checks_the_prompt_before_anything_else(tmp_path):
    root, calls = tree(tmp_path), []
    with pytest.raises(mg.GenError, match="Zelda"):
        mg.lyria(prompt(tmp_path, "like Zelda"), "run", "2026-12-01", root=root, runner=calls.append,
                 environ=tools(tmp_path), dry_run=True)
    assert calls == []


@pytest.mark.parametrize("name, count", [("../x", 1), ("a b", 1), ("", 1), ("ok", 0), ("ok", mg.MAX_COUNT + 1)])
def test_lyria_refuses_bad_names_and_counts(tmp_path, name, count):
    with pytest.raises(mg.GenError):
        mg.lyria(prompt(tmp_path), name, "2026-12-01", count=count, root=tree(tmp_path), runner=lambda c: 0,
                 environ=tools(tmp_path), dry_run=True)


def test_the_dry_run_prints_the_exact_command_and_touches_nothing(tmp_path, monkeypatch):
    root, env, calls, lines = tree(tmp_path), tools(tmp_path), [], []
    p = prompt(tmp_path)
    for word in ("GEMINI_API_KEY", "MC_GEMINI_KEY_FILE"):
        monkeypatch.setenv(word, "SENTINEL-NOT-A-KEY")
    cmds = mg.lyria(p, "chapel", "2026-12-01", count=2, dry_run=True, root=root, runner=calls.append, environ=env,
                    out=lines.append)
    folder = os.path.join(env[mg.TOOLS_ENV], "gemini-api")
    out_dir = os.path.join(root, "reports", "music", "chapel")
    assert cmds == [[os.path.join(folder, "Scripts", "python.exe"), os.path.join(folder, "mc_gemini.py"), "music", p,
                     os.path.join(out_dir, "chapel_%d.wav" % n)] for n in (1, 2)]
    assert calls == [] and not os.path.exists(os.path.join(root, "reports"))
    printed = "\n".join(lines)
    assert "nothing is sent" in printed and printed.count("mc_gemini.py") == 2 and "2026-12-01" in printed
    for word in KEY_WORDS + ("SENTINEL-NOT-A-KEY",):
        assert word not in printed and all(word not in part for cmd in cmds for part in cmd)


def test_the_tool_itself_never_names_the_key():
    """music_gen.py leaves the key to the wrapper's own process: its source has no way to find it."""
    with open(mg.__file__.replace(".pyc", ".py"), encoding="utf-8") as f:
        code = f.read()
    for word in KEY_WORDS:
        assert word not in code
    assert code.count("environ.get(") == 1 and "environ.get(TOOLS_ENV)" in code


def test_the_tools_folder_comes_from_the_environment_with_a_default(tmp_path):
    python, script = mg.lyria_tool({})
    assert python.startswith(mg.DEFAULT_TOOLS_DIR) and script.endswith("mc_gemini.py")
    python, script = mg.lyria_tool(tools(tmp_path))
    assert python.startswith(str(tmp_path)) and os.path.isfile(python) and os.path.isfile(script)
    with pytest.raises(mg.GenError, match="does not exist"):
        mg.lyria(prompt(tmp_path), "run", "2026-12-01", root=tree(tmp_path), runner=lambda c: 0,
                 environ={mg.TOOLS_ENV: str(tmp_path / "nowhere")})


def test_lyria_runs_the_wrapper_and_writes_a_record_when_it_did_not(tmp_path):
    root, env, calls = tree(tmp_path), tools(tmp_path), []
    p = prompt(tmp_path)

    def runner(cmd):
        calls.append(cmd)
        os.makedirs(os.path.dirname(cmd[-1]), exist_ok=True)
        with open(cmd[-1], "wb") as f:
            f.write(b"RIFF fake render %d" % len(calls))
        return 0

    made = mg.lyria(p, "chapel", "2026-12-01", count=2, root=root, runner=runner, environ=env, out=lambda s: None)
    assert [os.path.basename(m) for m in made] == ["chapel_1.wav", "chapel_2.wav"] and len(calls) == 2
    for n, path in enumerate(made, 1):
        with open(path + ".record.json", encoding="utf-8") as f:
            rec = json.load(f)
        assert rec["sha256"] == hashlib.sha256(b"RIFF fake render %d" % n).hexdigest()
        assert rec["prompt"] == GOOD.strip() and rec["prompt_sha256"] == hashlib.sha256(GOOD.encode()).hexdigest()
        assert rec["cloud"] is True and rec["text_only"] is True and rec["terms_checked"] == "2026-12-01"
        assert rec["engine"] == mg.LYRIA_ENGINE and rec["tool"].endswith("mc_gemini.py") and rec["render_date"]
        assert rec["file"] == "chapel_%d.wav" % n and mg.RULE_CLOUD in rec["rules"]
    with pytest.raises(mg.GenError, match="exists already"):  # a paid render is never overwritten
        mg.lyria(p, "chapel", "2026-12-01", root=root, runner=runner, environ=env, out=lambda s: None)
    assert len(calls) == 2


def test_lyria_keeps_the_wrappers_own_record_and_follows_an_mp3(tmp_path):
    root, env = tree(tmp_path), tools(tmp_path)

    def runner(cmd):  # the service returned MP3: the wrapper names the file after what arrived
        out = os.path.splitext(cmd[-1])[0] + ".mp3"
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as f:
            f.write(b"ID3 fake")
        with open(out + ".record.json", "w", encoding="utf-8") as f:
            json.dump({"model": "lyria-3.5", "interaction_id": "abc", "sha256": "from-the-wrapper"}, f)
        return 0

    made = mg.lyria(prompt(tmp_path), "r1", "2026-12-01", root=root, runner=runner, environ=env,
                    out=lambda s: None)
    assert made[0].endswith("r1_1.mp3")
    with open(made[0] + ".record.json", encoding="utf-8") as f:
        rec = json.load(f)
    assert rec["wrapper_record"]["interaction_id"] == "abc" and "lyria-3.5" in rec["engine"]
    assert rec["sha256"] == hashlib.sha256(b"ID3 fake").hexdigest() and rec["terms_checked"] == "2026-12-01"


def test_a_failed_render_stops_the_batch(tmp_path):
    calls = []

    def runner(cmd):
        calls.append(cmd)
        return 1

    with pytest.raises(mg.GenError, match="0 of 3"):
        mg.lyria(prompt(tmp_path), "r", "2026-12-01", count=3, root=tree(tmp_path), runner=runner,
                 environ=tools(tmp_path), out=lambda s: None)
    assert len(calls) == 1


# ---------------------------------------------------------------- record
def render_file(tmp_path, name="ace.flac", data=b"fLaC fake render"):
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def test_record_writes_the_provenance_of_a_local_render(tmp_path):
    root, f = tree(tmp_path), render_file(tmp_path)
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps({"3": {"class_type": "TextEncodeAceStepAudio", "inputs": {"tags": "lute"}}}),
                  encoding="utf-8")
    path = mg.record(f, prompt(tmp_path), " ACE-Step 1.5 XL turbo (ComfyUI, local) ", True, workflow=str(wf),
                     seed=1234, root=root)
    assert path == f + ".record.json"
    with open(path, encoding="utf-8") as fh:
        rec = json.load(fh)
    assert rec["engine"] == "ACE-Step 1.5 XL turbo (ComfyUI, local)" and rec["cloud"] is False
    assert rec["text_only"] is True and rec["text_only_asserted_by"] == "--text-only flag" and rec["seed"] == 1234
    assert rec["sha256"] == hashlib.sha256(b"fLaC fake render").hexdigest() and rec["bytes"] == 16
    assert rec["workflow"] == {"file": "wf.json", "sha256": mg.sha256_file(str(wf))}
    assert rec["prompt"] == GOOD.strip() and "terms_checked" not in rec and rec["render_date"]
    with pytest.raises(mg.GenError, match="exists already"):
        mg.record(f, prompt(tmp_path), "ACE-Step", True, root=root)
    assert mg.record(f, prompt(tmp_path), "ACE-Step", True, root=root, force=True) == path


def test_record_refusals(tmp_path):
    root, f, p = tree(tmp_path), render_file(tmp_path), prompt(tmp_path)
    with pytest.raises(mg.GenError, match="--text-only"):
        mg.record(f, p, "ACE-Step", False, root=root)
    with pytest.raises(mg.GenError, match="--engine"):
        mg.record(f, p, "  ", True, root=root)
    with pytest.raises(mg.GenError, match="no file"):
        mg.record(str(tmp_path / "nope.wav"), p, "ACE-Step", True, root=root)
    with pytest.raises(mg.GenError, match="Zelda"):
        mg.record(f, prompt(tmp_path, "like Zelda", "bad.txt"), "ACE-Step", True, root=root)
    with pytest.raises(mg.GenError, match="terms-checked"):
        mg.record(f, p, "Some cloud service", True, cloud=True, root=root)
    wf = tmp_path / "a2a.json"
    wf.write_text(json.dumps({"1": {"class_type": "LoadAudio", "inputs": {"audio": "x.wav"}}}), encoding="utf-8")
    with pytest.raises(mg.GenError, match="LoadAudio"):
        mg.record(f, p, "ACE-Step", True, workflow=str(wf), root=root)
    assert not os.path.exists(f + ".record.json")
    mg.record(f, p, "Some cloud service", True, cloud=True, terms_checked="2026-12-01", root=root)
    with open(f + ".record.json", encoding="utf-8") as fh:
        assert json.load(fh)["terms_checked"] == "2026-12-01"


def test_the_command_line_record(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(mg, "ROOT", tree(tmp_path))
    f, p = render_file(tmp_path), prompt(tmp_path)
    assert mg.main(["record", f, "--prompt", p, "--engine", "ACE-Step"]) == 2
    assert "--text-only" in capsys.readouterr().err
    assert mg.main(["record", f, "--prompt", p, "--engine", "ACE-Step", "--text-only", "--seed", "7"]) == 0
    assert os.path.isfile(f + ".record.json")
