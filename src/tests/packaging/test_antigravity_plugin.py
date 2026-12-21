"""The Antigravity plugin ships a copy of the Remember skill."""

from pathlib import Path


def test_antigravity_plugin_skill_matches_the_canonical_skill() -> None:
    """Editing the skill without copying it into the plugin fails here."""
    root = Path(__file__).resolve().parents[3]
    bundled = root / "plugins/antigravity/skills/remember/SKILL.md"

    assert bundled.read_bytes() == (root / "skills/remember/SKILL.md").read_bytes()
