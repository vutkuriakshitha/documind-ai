"""Checks on the static site: nothing missing, nothing loaded from elsewhere, demos match the product."""

import json
import re

import pytest

from documind.api.pages import PAGES, _build
from documind.tools import TOOLS, Tools
from tests.conftest import ROOT

FRONTEND = ROOT / "frontend"
SOURCES = [p for p in FRONTEND.rglob("*") if p.suffix in {".html", ".css", ".js"}]


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_every_referenced_file_exists(path):
    text = path.read_text(encoding="utf-8")
    refs = set(re.findall(r"/static/([\w./-]+\.(?:css|json|js|svg|webp|woff2))", text))
    missing = [r for r in refs if not (FRONTEND / r).is_file()]
    if path.suffix == ".js":
        missing += [r for r in re.findall(r'from "\./([\w-]+\.js)"', text) if not (path.parent / r).is_file()]
    if path.suffix == ".css":
        missing += [r for r in re.findall(r'url\("(\.\./[^"]+)"\)', text) if not (path.parent / r).resolve().is_file()]
    assert not missing


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_nothing_is_loaded_from_other_sites(path):
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"""(?:src=|url\(|import |fetch\()\s*["']?https?://""", text)


def test_every_icon_exists():
    icons = set(re.findall(r'<symbol id="([\w-]+)"', (FRONTEND / "img" / "icons.svg").read_text()))
    used = set()
    for path in SOURCES:
        text = path.read_text(encoding="utf-8")
        used |= set(re.findall(r"icons\.svg#([\w-]+)", text)) | set(re.findall(r'\bicon\("([\w-]+)"\)', text))
    assert used and used <= icons


def test_landing_page_demos_are_real_answers(indexed):
    demo = json.loads((FRONTEND / "demo.json").read_text(encoding="utf-8"))
    ids = {d["filename"]: d["id"] for d in indexed.visible()}
    assert set(demo["answers"]) == {"education", "healthcare", "research", "enterprise"}
    for item in [i for items in demo["answers"].values() for i in items]:
        live = indexed.ask(item["question"], [ids[item["filename"]]])
        assert live["answer"] == item["answer"], "Run scripts/record_demo.py again"
    for doc in demo["docs"].values():
        assert all((FRONTEND / "img" / "pages" / name).is_file() for name in doc["images"])


def test_landing_page_tool_results_are_real(indexed):
    tools = json.loads((FRONTEND / "demo.json").read_text(encoding="utf-8"))["tools"]
    assert set(tools) == set(TOOLS)
    docs = {d["filename"]: d for d in indexed.visible()}
    for name in ("brief", "timeline", "flashcards"):
        *_, last = Tools(indexed).run(name, [docs[f] for f in tools[name]["documents"]], {})
        live = {k: v for k, v in last["result"].items() if k != "sources"}
        assert live == {k: v for k, v in tools[name].items() if k != "sources"}, "Run scripts/record_demo.py again"


@pytest.mark.parametrize("path", sorted((FRONTEND / "pages").glob("*.html")), ids=lambda p: p.name)
def test_page_basics(path):
    html = _build(path.name)
    assert "<!-- part:" not in html
    assert html.count("<h1") == 1 or path.name in ("login.html", "app.html")
    assert re.search(r"<title>.+</title>", html) and 'name="viewport"' in html and '<html lang="en">' in html
    ids = re.findall(r'\sid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), "ids are used once"
    for target in re.findall(r'aria-controls="([^"]+)"', html):
        assert target in ids
    inner = {"/", "/s/", *PAGES, "/docs"}
    for link in re.findall(r'href="(/[^"#?]*)', html):
        assert link in inner or link.startswith(("/static/", "/api/")), f"{link} leads nowhere"
    # Links to a part of the landing page
    landing = set(re.findall(r'\sid="([^"]+)"', _build("index.html")))
    assert set(re.findall(r'href="/#([\w-]+)"', html)) <= landing
