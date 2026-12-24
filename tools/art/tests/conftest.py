"""Path setup for the art and board tool tests: the tools are scripts, not a package."""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
for folder in (HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(os.path.dirname(HERE)), "board")):
    if folder not in sys.path:
        sys.path.insert(0, folder)


FAKE = r'''
import sys, os
from PIL import Image
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 9.9.9-test"); sys.exit(0)
prompt = sys.stdin.read()
assert args[0] == "exec" and args[-1] == "-", args
wd = args[args.index("--cd") + 1]
assert all(os.path.isfile(args[i + 1]) for i, x in enumerate(args) if x == "-i")
assert "concept_out.png" in prompt and "ART BRIEF" in prompt
Image.new("RGB", (800, 1200), (90, 100, 95)).save(os.path.join(wd, "concept_out.png"))
'''


@pytest.fixture
def fake_codex(tmp_path):
    p = tmp_path / "fake_codex.py"
    p.write_text(FAKE)
    return [sys.executable, str(p)]
