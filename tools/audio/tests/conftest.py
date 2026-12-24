"""Shared fixtures of the audio tool tests (run: python -m pytest tools/audio/tests -q). Nothing here writes into the
real frontend/ or data/ trees: tests that install or register anything work in a throwaway repo root (tmp_path).
Session fixtures only render in memory, so they are safe under pytest-xdist (each worker renders its own copy)."""
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import sfx_render  # noqa: E402
import sfx_sources  # noqa: E402

DATA_FILES = ("config.json", "allowlist.json", "pilot.json")


@pytest.fixture(scope="session")
def fresh_render():
    """Every family rendered in memory once per test session: {path under the output folder: bytes}."""
    return sfx_render.render_all(sfx_render.load_families(), ctx=sfx_render.make_ctx())


@pytest.fixture(scope="session")
def config():
    return sfx_render.load_config()


ALWAYS_ON = ("own_synth", "kenney")  # the sources every fixture repo has on


def make_repo(tmp_path, enable=()):
    """A throwaway repo root: the real config, allowlist and pilot recipes, an empty registry. The state only the
    developer owns is set to a known baseline, so no test depends on today's switches: own synth and Kenney on, every
    other source off unless named in enable, no vetted uploader, no pinned weights, no disclosure date. Licences,
    banned lists and tier rules stay the shipped ones."""
    root = tmp_path / "repo"
    (root / "data" / "sfx").mkdir(parents=True)
    for name in DATA_FILES:
        shutil.copyfile(os.path.join(sfx_render.ROOT, "data", "sfx", name), root / "data" / "sfx" / name)
    (root / "data" / "sfx" / "sources.json").write_text('{"sources": {}}', encoding="utf-8")
    import sfx_add_source
    path = os.path.join(root, "data", "sfx", "allowlist.json")
    allow = sfx_sources.load_allowlist(path)
    for name, conf in allow["sources"].items():
        conf["enabled"] = name in ALWAYS_ON or name in enable
    allow["sources"]["freesound"]["vetted_uploaders"] = []
    allow["sources"][sfx_sources.MOSS_SOURCE]["weights_sha256"] = {}
    allow["sources"][sfx_sources.MOSS_SOURCE]["disclosure_date"] = None
    sfx_add_source.write_json(path, allow)
    return root


@pytest.fixture()
def new_repo(tmp_path):
    """make_repo bound to this test's tmp_path: new_repo(enable=()) -> root."""
    return lambda enable=(): make_repo(tmp_path, enable)


@pytest.fixture()
def repo(tmp_path):
    """(root, downloads folder) with every source switched on, so each licence rule can be tested on its own."""
    root = make_repo(tmp_path, enable=("sonniss_gdc", "freesound", "moss_v2"))
    dl = tmp_path / "downloads"
    dl.mkdir()
    return root, dl


@pytest.fixture()
def shipped_repo(tmp_path):
    """(root, downloads folder) with the allowlist exactly as shipped."""
    root = make_repo(tmp_path)
    dl = tmp_path / "downloads"
    dl.mkdir()
    return root, dl
