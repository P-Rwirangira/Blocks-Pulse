import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
VERSIONS = ROOT / "migrations" / "versions"


def _revisions() -> dict[str, str | None]:
    """Map revision id -> down_revision for every migration file."""

    revisions: dict[str, str | None] = {}
    for path in sorted(VERSIONS.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        revision = re.search(r'^revision = "([^"]+)"', text, re.MULTILINE).group(1)
        down_match = re.search(r'^down_revision = "([^"]+)"', text, re.MULTILINE)
        revisions[revision] = down_match.group(1) if down_match else None
    return revisions


def test_revision_ids_fit_alembic_version_column() -> None:
    # Alembic stores version_num as VARCHAR(32); longer ids fail on Postgres
    # (StringDataRightTruncation) even though SQLite silently accepts them.
    for revision in _revisions():
        assert len(revision) <= 32, revision


def test_migration_chain_is_linear_and_complete() -> None:
    revisions = _revisions()
    assert revisions
    for down_revision in revisions.values():
        if down_revision is not None:
            assert down_revision in revisions
    referenced = {d for d in revisions.values() if d is not None}
    heads = set(revisions) - referenced
    assert len(heads) == 1  # exactly one head: no branches
    roots = [r for r, d in revisions.items() if d is None]
    assert len(roots) == 1  # exactly one root
