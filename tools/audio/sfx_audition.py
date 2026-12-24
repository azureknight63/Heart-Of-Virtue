#!/usr/bin/env python3
"""Local audition page for the rendered SFX (docs/audio/sfx-pipeline.md#audition). Reads the audition renders in
reports/sfx/ (sfx_render.py) and writes reports/sfx-audition/ (git-ignored): index.html with a player for every take
of every rendered cue beside the file the game has installed for that cue now, if any
(frontend/public/assets/sounds/sfx/<cue>.wav), pick buttons and notes (kept in the browser; "Copy picks" puts them on
the clipboard as JSON), a spectrogram per file and spectrograms.png (a contact sheet).

Spectrograms are drawn ONLY for cues with no third-party sample layer: the hard rule is that Sonniss or Freesound
sample audio, or a spectrogram or any other picture of it, never goes to any AI model or service, and agents read
these sheets. Cues with any sample layer (Kenney too, to keep the rule simple) get numbers only. The installed file is
only copied for listening; no picture of it is drawn (it may hold sample audio).

Usage (repo root): python tools/audio/sfx_audition.py [--family pilot] [--src reports/sfx] [--out reports/sfx-audition]
"""
import argparse
import glob
import html
import json
import os
import shutil
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sfx_render as rnd  # noqa: E402
import sfx_sources as srcs  # noqa: E402

ROOT = rnd.ROOT


def load_wav(path):
    with wave.open(path, "rb") as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768.0
        return x, w.getframerate()


def spectrogram(x, sr, width=320, height=110, fmin=40.0):
    from PIL import Image
    n = 512
    hop = max(1, (len(x) - n) // width) if len(x) > n else 1
    win = np.hanning(n)
    cols = []
    for i in range(width):
        seg = x[i * hop:i * hop + n]
        seg = np.pad(seg, (0, n - len(seg)))
        cols.append(np.abs(np.fft.rfft(seg * win)))
    s = 20 * np.log10(np.array(cols).T + 1e-6)
    f = np.fft.rfftfreq(n, 1.0 / sr)
    ly = np.geomspace(fmin, sr / 2, height)[::-1]
    idx = np.clip(np.searchsorted(f, ly), 0, len(f) - 1)
    s = s - s.max()
    img = (np.clip((s[idx] + 60) / 60, 0, 1) * 255).astype(np.uint8)
    rgb = np.stack([img, (img * 0.85).astype(np.uint8), (255 - img) // 3], axis=-1)
    return Image.fromarray(rgb, "RGB")


def tile(im, label):
    from PIL import Image, ImageDraw
    t = Image.new("RGB", (im.width, im.height + 16), "black")
    t.paste(im, (0, 16))
    ImageDraw.Draw(t).text((3, 2), label, fill="yellow")
    return t


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def may_draw(prov, wav_path):
    """A picture of a take is allowed only when its record says, in so many words, that it holds no third-party and
    no AI-restricted audio, and the record is this file's (same sha256). A record that lacks a flag, or that
    describes other audio, gets no picture (the hard rule fails closed)."""
    return (prov.get("third_party_audio") is False and prov.get("ai_restricted_audio") is False
            and prov.get("sha256") == srcs.sha256_file(wav_path))


def _esc(value):
    return html.escape(str(value), quote=True)


def collect(family=None, src=None, root=ROOT):
    """Every recipe cue that has audition renders under src -> rows for the page."""
    src = src or os.path.join(root, rnd.OUT_REL)
    cues = rnd.load_config(root).get("cues", {})
    fams = rnd.load_families(root)
    rows = []
    for name, fam in sorted(fams.items()):
        if family and name != family:
            continue
        for cue, rec in fam["cues"].items():
            if cue.startswith("_"):
                continue
            provs = sorted(glob.glob(os.path.join(src, cue, "%s_v*.wav.provenance.json" % cue)))
            if not provs:
                continue
            installed = os.path.join(root, rnd.INSTALL_REL, cue + ".wav")
            has_record = os.path.exists(os.path.join(root, rnd.PROV_REL, cue + ".json"))
            rows.append({"cue": cue, "family": name, "tier": cues.get(cue, {}).get("tier"),
                         "note": rec.get("_comment", ""), "src": os.path.join(src, cue),
                         "installed": installed if os.path.exists(installed) else None,
                         "installed_by": "this pipeline" if has_record else "legacy synth, no provenance record",
                         "vars": [_load_json(p) for p in provs]})
    return rows


PAGE_CSS = """
:root{--bg:#14161a;--fg:#e6e6e6;--mut:#9aa0a6;--card:#1d2026;--acc:#ffb347;--line:#2c3038}
body{background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;margin:0;padding:16px}
h1{font-size:20px;margin:0 0 4px}p.lead{color:var(--mut);margin:0 0 16px;max-width:70em}
.cue{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;margin:0 0 14px}
.cue h2{font-size:16px;margin:0 0 4px}.cue .note{color:var(--mut);margin:0 0 8px;max-width:70em}
.row{display:flex;flex-wrap:wrap;gap:10px}.cell{border:1px solid var(--line);border-radius:6px;padding:8px;width:340px}
.cell.ph{border-style:dashed}.cell b{color:var(--acc)}.m{color:var(--mut);font-size:12px}
.cell img{display:block;width:320px;image-rendering:pixelated;margin:4px 0}audio{width:320px}
label{margin-right:10px}textarea{width:100%;max-width:700px;background:#111;color:var(--fg);border:1px solid var(--line)}
button{background:var(--acc);border:0;border-radius:4px;padding:6px 12px;font-weight:600;cursor:pointer}
"""

PAGE_JS = """
const KEY='hov-sfx-audition-picks';
function load(){try{return JSON.parse(localStorage.getItem(KEY)||'{}')}catch(e){return {}}}
function save(p){try{localStorage.setItem(KEY,JSON.stringify(p))}catch(e){}}
const picks=load();
document.querySelectorAll('[data-cue]').forEach(el=>{
  const cue=el.dataset.cue;const p=picks[cue]||{};
  el.querySelectorAll('input[type=radio]').forEach(r=>{if(r.value===p.pick)r.checked=true;
    r.addEventListener('change',()=>{const q=load();q[cue]=Object.assign(q[cue]||{},{pick:r.value});save(q)})});
  const t=el.querySelector('textarea');if(p.note)t.value=p.note;
  t.addEventListener('input',()=>{const q=load();q[cue]=Object.assign(q[cue]||{},{note:t.value});save(q)});
});
document.getElementById('copy').addEventListener('click',async()=>{
  const txt=JSON.stringify(load(),null,1);
  try{await navigator.clipboard.writeText(txt);document.getElementById('st').textContent='Copied.'}
  catch(e){document.getElementById('dump').value=txt;document.getElementById('st').textContent='Copy from the box below.'}
});
"""


def build(out_dir, family=None, src=None, root=ROOT):
    from PIL import Image
    rows = collect(family, src, root)
    files_dir = os.path.join(out_dir, "files")
    os.makedirs(files_dir, exist_ok=True)
    tiles = []
    parts = []
    for r in rows:
        cue = r["cue"]
        cells = []
        if r["installed"]:
            ph_name = "installed_%s.wav" % cue
            shutil.copyfile(r["installed"], os.path.join(files_dir, ph_name))
            cells.append('<div class="cell ph"><b>installed now</b><div class="m">%s/%s.wav (%s)</div>'
                         '<audio controls preload="none" src="files/%s"></audio></div>'
                         % (rnd.INSTALL_REL, _esc(cue), r["installed_by"], _esc(ph_name)))
        for v in r["vars"]:
            name = os.path.basename(v["file"])
            src = os.path.join(r["src"], name)
            if not os.path.isfile(src):
                continue  # the record outlived its render
            shutil.copyfile(src, os.path.join(files_dir, name))
            m = v["metrics"]
            img = ""
            if may_draw(v, src):
                x, sr = load_wav(src)
                im = spectrogram(x, sr)
                png = name.replace(".wav", ".png")
                im.save(os.path.join(files_dir, png))
                img = '<img alt="spectrogram 40 Hz to %d kHz, log" src="files/%s">' % (sr // 2000, _esc(png))
                tiles.append(tile(im, "%s  %.2fs  40Hz-%dkHz log" % (name, m["len_s"], sr // 2000)))
            cells.append('<div class="cell"><b>v%d</b> <span class="m">seed %d, pitch x%s, time x%s</span>%s'
                         '<audio controls preload="none" src="files/%s"></audio><div class="m">%.2f s, peak %.1f dBFS, '
                         'level %.1f dBFS, onset %.1f ms, warning band %d%%</div></div>'
                         % (v["variation"], v["seed"], _esc(v["jitter"].get("pitch", 1)),
                            _esc(v["jitter"].get("tscale", 1)), img, _esc(name), m["len_s"], m["peak_dbfs"], m["level_dbfs"], m["onset_ms"],
                            round(100 * m["warning_band_share"])))
        radios = "".join('<label><input type="radio" name="pick_%s" value="%s"> %s</label>' % (_esc(cue), val, lab) for val, lab in
                         [("v%d" % v["variation"], "v%d" % v["variation"]) for v in r["vars"]]
                         + [("installed", "keep the installed file"), ("redo", "redo")])
        derived = r["vars"][0].get("derived_from")
        parts.append('<section class="cue" data-cue="%s"><h2>%s <span class="m">tier %s, family %s%s</span></h2>'
                     '<p class="note">%s</p><div class="row">%s</div><p>%s</p><textarea rows="2" '
                     'placeholder="What to change (brighter, punchier, heavier, shorter...)"></textarea></section>'
                     % (_esc(cue), _esc(cue), _esc(r["tier"]), _esc(r["family"]),
                        ", derived from %s" % _esc(derived) if derived else "", _esc(r["note"]), "".join(cells), radios))
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1"><title>SFX Audition</title><style>%s</style></head><body>'
            '<h1>SFX audition: %s</h1><p class="lead">Each cue: the file the game has installed now, if any (dashed), '
            'and the new rendered takes. The game plays one file per cue, so pick one take per cue and add a note, then '
            '<button id="copy">Copy picks</button> <span id="st"></span>. A picked take is installed with '
            '<code>python tools/audio/sfx_render.py --install CUE --take N</code>. Picks stay in this browser only.</p><textarea id="dump" rows="3" placeholder="(picks appear here if the clipboard is '
            'blocked)"></textarea>%s<script>%s</script></body></html>'
            % (PAGE_CSS, _esc(family or "all families"), "".join(parts), PAGE_JS))
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(page)
    if tiles:
        cols = 3
        rows_n = (len(tiles) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * (tiles[0].width + 2), rows_n * (tiles[0].height + 2)), "gray")
        for i, t in enumerate(tiles):
            sheet.paste(t, ((i % cols) * (t.width + 2), (i // cols) * (t.height + 2)))
        sheet.save(os.path.join(out_dir, "spectrograms.png"))
    return os.path.join(out_dir, "index.html"), len(rows), len(tiles)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--family")
    ap.add_argument("--src", help="folder of audition renders (default %s/)" % rnd.OUT_REL)
    ap.add_argument("--out", default=os.path.join(ROOT, "reports", "sfx-audition"))
    args = ap.parse_args(argv)
    page, n, t = build(args.out, args.family, args.src)
    print("audition page: %s (%d cues, %d spectrograms)" % (page, n, t))
    return 0


if __name__ == "__main__":
    sys.exit(main())
