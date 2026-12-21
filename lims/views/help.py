"""Help: the user guides, written in Markdown under lims/help/ and shown inside the LIMS, so the guide that people read
is the one for the version that is running. Every logged-in account can read them."""
import re
from functools import lru_cache
from pathlib import Path

import markdown
from flask import Blueprint, abort, render_template, send_from_directory

from ..auth import login_required

bp = Blueprint("help", __name__, url_prefix="/help")
HELP_DIR = Path(__file__).resolve().parent.parent / "help"
# The guides, in reading order: (slug, one-line summary). The title is each file's first "# " heading.
GUIDES = [
    ("samples", "Participants, collections and tubes: registering, deriving, scanning and printing labels."),
    ("deliveries", "Sequencing data arriving: confirming a delivery, top-ups, and files that belong to no library."),
    ("queue", "The Task Queue: what each task means and how to clear it."),
    ("runs", "Workflow runs and their results: QC verdicts, launching, retrying and cancelling, and pVACview."),
]
SLUG = re.compile(r"[a-z][a-z0-9-]{0,40}")


@lru_cache(maxsize=None)
def _page(slug):
    """(title, html) of lims/help/<slug>.md."""
    text = (HELP_DIR / f"{slug}.md").read_text(encoding="utf-8")
    first = text.split("\n", 1)[0]
    title = first[2:].strip() if first.startswith("# ") else slug
    html = markdown.markdown(text, extensions=["tables", "toc", "sane_lists", "attr_list"],
                             extension_configs={"toc": {"permalink": False}}, output_format="html")
    return title, html


@bp.route("/")
@login_required
def index():
    return render_template("help/index.html", guides=[(s, _page(s)[0], summary) for s, summary in GUIDES])


@bp.route("/<slug>")
@login_required
def page(slug):
    if not SLUG.fullmatch(slug) or slug not in dict(GUIDES):
        abort(404)
    title, html = _page(slug)
    return render_template("help/page.html", title=title, html=html, slug=slug,
                           guides=[(s, _page(s)[0]) for s, _ in GUIDES])


@bp.route("/img/<path:name>")
@login_required
def img(name):
    return send_from_directory(HELP_DIR / "img", name)
