"""The Help pages: every guide renders for any logged-in account, links between guides resolve, and no draft
notes are left in them."""
import re

import pytest

from conftest import login
from lims.views.help import GUIDES, HELP_DIR


def test_help_needs_a_login(client):
    r = client.get("/help/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


@pytest.mark.parametrize("user", ["alice", "vic"])
def test_every_guide_renders(client, user):
    login(client, user)
    index = client.get("/help/").get_data(as_text=True)
    for slug, _ in GUIDES:
        assert f'href="/help/{slug}"' in index
        r = client.get(f"/help/{slug}")
        assert r.status_code == 200, slug
        page = r.get_data(as_text=True)
        assert "<h1" in page and "<h2" in page, slug
    assert 'href="/help/"' in client.get("/").get_data(as_text=True)       # the menu links to Help


def test_unknown_guides_and_paths_are_404(alice):
    assert alice.get("/help/nonesuch").status_code == 404
    assert alice.get("/help/..%2Fviews%2Fhelp").status_code == 404
    assert alice.get("/help/img/../samples.md").status_code == 404


def test_links_between_guides_resolve_and_no_draft_notes_remain():
    slugs = {s for s, _ in GUIDES}
    for slug in slugs:
        text = (HELP_DIR / f"{slug}.md").read_text(encoding="utf-8")
        assert text.startswith("# "), slug
        assert "check:" not in text, f"{slug}.md still has a draft check note"
        for target in re.findall(r"\]\(/help/([^)#\s]*)", text):
            assert target.split("/")[0] in slugs or target.startswith("img/"), (slug, target)
        for name in re.findall(r"\]\(/help/img/([^)\s]+)\)", text):
            assert (HELP_DIR / "img" / name).is_file(), (slug, name)
