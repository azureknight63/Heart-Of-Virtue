"""The music editor (tools/audio/music_edit.py): bar-aligned cuts of an own render.
Ported from Metal Clash. How-to: docs/audio/music-pipeline.md."""
import io
import os
import sys
import wave

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import music_edit as me  # noqa: E402

RATE = me.RATE
BPM, FIRST, BARS = 120.0, 0.5, 12  # a bar is 2 s = 96000 samples
BAR = 2 * RATE


def tone(bar):
    return 200.0 + 50.0 * bar


def source(clicks=True):
    """Each bar holds its own steady tone (so a bar can be recognised) and, optionally, a click on its bar line."""
    n = int(FIRST * RATE) + BARS * BAR + RATE
    t = np.arange(n) / RATE
    x = np.zeros(n)
    x[:int(FIRST * RATE)] = 0.2 * np.sin(2 * np.pi * 150.0 * t[:int(FIRST * RATE)])
    for k in range(BARS):
        a = int(FIRST * RATE) + k * BAR
        x[a:a + BAR] = 0.2 * np.sin(2 * np.pi * tone(k) * t[:BAR])
        if clicks:
            x[a] += 0.7
    return np.stack([x, x], axis=1)


def edit(timeline, **more):
    e = {"name": "t", "source": {"file": "synthetic", "bpm": BPM, "beats_per_bar": 4, "first_downbeat_s": FIRST},
         "timeline": timeline}
    e.update(more)
    return e


def bar_tone(out, k):
    seg = out[k * BAR + BAR // 4:k * BAR + 3 * BAR // 4, 0]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    return np.fft.rfftfreq(len(seg), 1.0 / RATE)[np.argmax(spec)]


def test_each_output_bar_is_the_source_bar_the_timeline_names():
    out, rec = me.render(edit([{"bars": [0, 2]}, {"bars": [5, 7]}, {"bars": [1, 3]}]), source())
    assert rec["bars"] == 6 and rec["source_bars"] == [0, 1, 5, 6, 1, 2]
    assert len(out) == 6 * BAR  # no ending: the edit stops exactly on its last bar line
    for k, src_bar in enumerate(rec["source_bars"]):
        assert abs(bar_tone(out, k) - tone(src_bar)) < 2.0, "edit bar %d" % k


def test_bar_lines_keep_their_place_after_every_splice():
    out, _rec = me.render(edit([{"bars": [0, 2]}, {"bars": [5, 7]}, {"bars": [1, 3]}]), source())
    for k in range(6):
        lo = max(0, k * BAR - 200)
        near = np.abs(out[lo:k * BAR + 200, 0])
        assert abs(lo + int(np.argmax(near)) - k * BAR) <= 1, "the click of edit bar %d moved" % k


def test_a_splice_leaves_no_click():
    src = source(clicks=False)
    out, rec = me.render(edit([{"bars": [0, 2]}, {"bars": [5, 7]}, {"bars": [9, 10]}]), src)
    assert [s["as_composed"] for s in rec["seams"]] == [False, False]
    step = np.abs(np.diff(out[:, 0])).max()
    a = int(FIRST * RATE) + 9 * BAR
    natural = np.abs(np.diff(src[a + 10:a + BAR - 10, 0])).max()
    assert step <= 1.5 * natural * 10 ** (rec["gain_db"] / 20.0), "largest sample step %.4f" % step


def test_neighbours_in_the_source_are_joined_without_a_seam():
    src = source()
    out, rec = me.render(edit([{"bars": [0, 2]}, {"bars": [2, 4]}], peak_dbfs=0.0), src)
    assert rec["seams"] == []
    a = int(FIRST * RATE)
    want = src[a:a + 4 * BAR]
    assert np.allclose(out, want * (1.0 / np.abs(want).max()), atol=1e-9)


def test_same_edit_same_bytes_and_a_valid_wav():
    e = edit([{"bars": [0, 2]}, {"bars": [5, 7]}, {"ending": {"hit_s": [FIRST, FIRST + 0.3], "tail_s": 1.0}}])
    a, b = (me.wav_bytes(me.render(e, source())[0]) for _ in range(2))
    assert a == b
    with wave.open(io.BytesIO(a), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (2, 2, RATE)
        assert w.getnframes() * 4 + 44 == len(a)


def test_the_ending_lands_on_the_bar_line_and_rings_out_to_silence():
    at = FIRST + 6 * 2.0
    e = edit([{"bars": [0, 4]}, {"ending": {"hit_s": [at, at + 0.4], "tail_s": 2.0}}])
    out, rec = me.render(e, source())
    body = 4 * BAR
    assert rec["body_s"] == 8.0 and body < len(out) <= body + int(2.5 * RATE)
    hit = out[body + 480:body + int(0.2 * RATE), 0]
    spec = np.abs(np.fft.rfft(hit * np.hanning(len(hit))))
    assert abs(np.fft.rfftfreq(len(hit), 1.0 / RATE)[np.argmax(spec)] - tone(6)) < 10.0
    assert abs(int(np.argmax(np.abs(out[body - 300:body + 300, 0]))) - 300) <= 1  # the click of the hit, on the line
    tail = out[body + int(0.5 * RATE):]
    early, late = np.abs(tail[:RATE // 2]).max(), np.abs(tail[-RATE // 10:]).max()
    assert early > 0 and late < 0.05 * early and abs(out[-1, 0]) < 1e-3
    assert np.abs(out).max() <= 10 ** (-1.0 / 20.0) + 1e-9  # the default peak


def test_a_pickup_bar_before_the_source_starts_at_the_source_start():
    out, rec = me.render(edit([{"bars": [-1, 2]}]), source())
    line = int(FIRST * RATE)
    assert rec["first_bar_line"] == {"edit_bar": 1, "at_s": FIRST}
    assert len(out) == line + 2 * BAR
    assert int(np.argmax(np.abs(out[:line + 100, 0]))) == line


def test_fade_and_closing_filter():
    src = source(clicks=False)
    rng = np.random.default_rng(5)
    src = src + 0.05 * rng.standard_normal(src.shape)
    out, _rec = me.render(edit([{"bars": [0, 1]}, {"bars": [3, 5], "fade_out": True, "lowpass_hz": [9000, 300]}]),
                          src)

    def highs(seg):
        spec = np.abs(np.fft.rfft(seg)) ** 2
        f = np.fft.rfftfreq(len(seg), 1.0 / RATE)
        return spec[f > 3000].sum() / spec.sum()

    first, last = out[BAR + 2000:BAR + 20000, 0], out[3 * BAR - 40000:3 * BAR - 22000, 0]
    assert highs(last) < 0.2 * highs(first)
    assert np.abs(out[-200:]).max() < 0.01 * np.abs(out[BAR:BAR + 20000]).max()


@pytest.mark.parametrize("timeline, word", [
    ([], "empty"),
    ([{"bars": [10, 14]}], "after the source"),
    ([{"bars": [0, 1]}, {"bars": [-1, 1]}], "before the source"),
    ([{"bars": [2, 2]}], "b > a"),
    ([{"ending": {"hit_s": [0.0, 0.2], "tail_s": 1.0}}, {"bars": [0, 1]}], "last item"),
    ([{"bars": [0, 1]}, {"ending": {"hit_s": [5.0, 99.0], "tail_s": 1.0}}], "outside the source"),
])
def test_bad_edits_are_refused(timeline, word):
    with pytest.raises(me.EditError, match=word):
        me.render(edit(timeline), source())


def test_analyze_finds_the_tempo_and_the_bar_line(tmp_path):
    bpm, first = 150.0, 0.26
    beat = int(RATE * 60 / bpm)
    n = int(first * RATE) + 32 * 4 * beat + RATE // 2
    t = np.arange(n) / RATE
    rng = np.random.default_rng(3)
    x = np.zeros(n)
    env = np.exp(-np.arange(beat) / (0.04 * RATE))
    for b in range(32 * 4):
        a = int(first * RATE) + b * beat
        section = (b // 32) % 2  # the material changes every 8 bars
        if b % 4 == 0:
            x[a:a + beat] += 0.6 * env * np.sin(2 * np.pi * 60.0 * t[:beat])  # kick on the bar line
        x[a:a + beat] += 0.1 * env * rng.standard_normal(beat)  # a hat on every beat
        x[a:a + beat] += (0.15 if section else 0.03) * np.sin(2 * np.pi * (330.0 + 110 * section) * t[:beat])
    path = str(tmp_path / "click.wav")
    with open(path, "wb") as f:
        f.write(me.wav_bytes(np.stack([x, x], axis=1)))
    res = me.analyze(path, 140.0, 175.0)
    bar = 4 * 60.0 / bpm
    assert abs(res["bpm"] - bpm) < 0.1
    off = (res["first_downbeat_s"] - first) % bar
    assert min(off, bar - off) < 0.02, res["first_downbeat_s"]
    assert res["whole_bars"] in (31, 32)


def test_the_command_writes_the_record_and_refuses_a_changed_source(tmp_path):
    import hashlib
    import json
    src_path, out_path, edit_path = (str(tmp_path / n) for n in ("src.wav", "out.wav", "edit.json"))
    with open(src_path, "wb") as f:
        f.write(me.wav_bytes(source()))
    e = edit([{"bars": [0, 2]}, {"bars": [5, 7]}, {"bars": [7, 8]},
              {"ending": {"hit_s": [FIRST, FIRST + 0.3], "tail_s": 1.0}}])
    e["source"]["sha256"] = me.sha256_file(src_path)
    with open(edit_path, "w", encoding="utf-8") as f:
        json.dump(e, f)
    assert me.main(["render", edit_path, "--out", out_path, "--source", src_path]) == 0
    with open(out_path + ".edit.json", encoding="utf-8") as f:
        rec = json.load(f)
    with open(out_path, "rb") as f:
        assert rec["sha256"] == hashlib.sha256(f.read()).hexdigest()
    assert rec["source"]["sha256"] == e["source"]["sha256"]
    assert rec["source_bars"] == [0, 1, 5, 6, 7]
    assert [(s["from_bar"], s["to_bar"], s["as_composed"]) for s in rec["seams"]] == [(1, 5, False)]
    assert 0.0 <= rec["seams"][0]["evidence"] <= 1.0
    e["source"]["sha256"] = "0" * 64
    with open(edit_path, "w", encoding="utf-8") as f:
        json.dump(e, f)
    assert me.main(["render", edit_path, "--out", out_path, "--source", src_path]) == 2


def test_seam_evidence_is_one_for_a_bar_change_the_source_makes():
    sim = np.eye(6)
    sim[1, 4] = sim[4, 1] = 0.9  # bar 4 sounds like bar 1
    assert me.seam_evidence(sim, 2, 3) == (1.0, 2)
    score, like = me.seam_evidence(sim, 4, 2)  # like the source's own 1 -> 2
    assert (round(score, 2), like) == (0.9, 1)
    assert me.seam_evidence(sim, 0, 5)[0] == 0.0


def test_every_kept_edit_file_is_well_formed():
    """data/music/edits/ may be empty; whatever is kept there has a grid, a hash of its source and a timeline."""
    import glob
    import json
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
    for path in sorted(glob.glob(os.path.join(root, "data", "music", "edits", "*.json"))):
        with open(path, encoding="utf-8") as f:
            e = json.load(f)
        name = os.path.basename(path)
        assert e["source"].get("sha256"), "%s does not pin its source" % name
        grid = me.Grid(e["source"]["bpm"], e["source"]["beats_per_bar"], e["source"]["first_downbeat_s"])
        assert grid.bar_s > 0 and e["timeline"], name
        for i, item in enumerate(e["timeline"]):
            assert ("bars" in item) != ("ending" in item), "%s timeline[%d]" % (name, i)
            assert "ending" not in item or i == len(e["timeline"]) - 1, "%s: the ending must be last" % name
