"""The docs bundle FabricGym's docs site mounts under this plugin's catalog page."""

from importlib.metadata import entry_points
from importlib.resources import files

BUNDLE = "fabricgym_kaidcb.docs"


def test_the_docs_entry_point_names_the_bundle_package():
    # Every plugin names its docs entry point "docs"; a venv with several
    # plugins installed has one per plugin, so pick this distribution's.
    (ep,) = [
        e
        for e in entry_points(group="fabricgym.docs", name="docs")
        if e.dist is not None and e.dist.name == "fabricgym-kaidcb"
    ]
    assert ep.value == BUNDLE
    assert hasattr(ep.load(), "__path__"), "the bundle must be a package"


def test_the_bundle_declares_itself_public():
    """The docs site reads front matter strictly: `public` must be a bare
    `true` between an opening `---` on line 1 and a closing `---` line."""
    lines = files(BUNDLE).joinpath("index.md").read_text().splitlines()
    assert lines[0] == "---"
    front = lines[1 : lines.index("---", 1)]
    assert "public: true" in front


def test_every_page_has_a_title():
    """A page's first `# ` heading is the title the catalog lists it by."""
    pages = [p for p in files(BUNDLE).iterdir() if p.name.endswith(".md")]
    assert {p.name for p in pages} >= {"index.md", "usage.md", "params-reference.md"}
    for page in pages:
        assert any(line.startswith("# ") for line in page.read_text().splitlines()), page.name
