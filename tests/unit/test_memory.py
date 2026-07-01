"""Tests for the MemoryDiscovery pipeline."""

import pytest

from mem2skills.core.memory import MemoryDiscovery


@pytest.fixture
def memory_disc(db_conn):
    """Create a MemoryDiscovery with test db."""
    return MemoryDiscovery(db_conn)


class TestDiscovery:
    def test_discovers_memory_md(self, memory_disc, temp_dir):
        # Create project with MEMORY.md
        proj = temp_dir / "projects" / "test-project"
        proj.mkdir(parents=True)
        mem = proj / "MEMORY.md"
        mem.write_text(
            "# Intro\n\n"
            "## Rules\n\n"
            "Always use type hints. Never skip tests. This is mandatory.\n\n"
            "## Preferences\n\n"
            "Prefer pytest for testing. Use ruff as the default linter.\n"
        )

        stats = memory_disc.discover(temp_dir / "projects")
        assert stats["files_scanned"] == 1
        assert stats["entries_new"] >= 2

    def test_discovers_memory_subdir(self, memory_disc, temp_dir):
        proj = temp_dir / "projects" / "proj2"
        mem_dir = proj / "memory"
        mem_dir.mkdir(parents=True)
        (mem_dir / "notes.md").write_text(
            "## Debugging Tips\n\n"
            "When debugging, always check the logs first. This pattern works.\n"
        )

        stats = memory_disc.discover(temp_dir / "projects")
        assert stats["files_scanned"] == 1
        assert stats["entries_new"] >= 1

    def test_deduplication(self, memory_disc, temp_dir):
        proj = temp_dir / "projects" / "proj3"
        proj.mkdir(parents=True)
        content = "## Rule Set\n\nAlways require type hints. This is mandatory.\n"
        (proj / "MEMORY.md").write_text(content)

        stats1 = memory_disc.discover(temp_dir / "projects")
        stats2 = memory_disc.discover(temp_dir / "projects")

        assert stats1["entries_new"] >= 1
        assert stats2["entries_new"] == 0
        assert stats2["entries_updated"] >= 1

    def test_cross_project_recurrence_promotes_pattern(self, memory_disc, temp_dir):
        content = (
            "## Flaky pytest workflow\n\n"
            "When stabilizing flaky pytest tests, first reproduce with pytest --maxfail=1, "
            "then patch deterministic polling and rerun the same test."
        )
        for name in ("proj-a", "proj-b"):
            proj = temp_dir / "projects" / name
            proj.mkdir(parents=True)
            (proj / "MEMORY.md").write_text(content)

        stats = memory_disc.discover(temp_dir / "projects")

        assert stats["entries_new"] == 2
        assert stats["patterns_promoted"] == 1
        row = memory_disc.db_conn.execute(
            "SELECT source_type, frequency, memory_entry_ids FROM patterns WHERE source_type = 'memory'"
        ).fetchone()
        assert row is not None
        assert row[0] == "memory"
        assert row[1] == 2

    def test_empty_projects_dir(self, memory_disc, temp_dir):
        stats = memory_disc.discover(temp_dir / "nonexistent")
        assert stats["files_scanned"] == 0

    def test_skips_tiny_sections(self, memory_disc, temp_dir):
        proj = temp_dir / "projects" / "proj4"
        proj.mkdir(parents=True)
        (proj / "MEMORY.md").write_text("## A\n\nHi\n\n## B\n\nThis is a longer section with enough content.\n")

        stats = memory_disc.discover(temp_dir / "projects")
        # "Hi" section should be skipped (< 10 chars), only "B" section stored
        assert stats["entries_new"] == 1


class TestClassification:
    def test_rule_classification(self, memory_disc):
        assert memory_disc._classify_entry("Always use type hints. Never skip tests.") == "rule"

    def test_preference_classification(self, memory_disc):
        assert memory_disc._classify_entry("Prefer pytest for testing. Use ruff.") == "preference"

    def test_pattern_classification(self, memory_disc):
        assert memory_disc._classify_entry("The debugging pattern is to check logs when errors occur.") == "pattern"

    def test_reference_fallback(self, memory_disc):
        assert memory_disc._classify_entry("The API endpoint returns JSON data.") == "reference"


class TestParsing:
    def test_parse_sections(self, memory_disc, fixtures_dir):
        mem_file = fixtures_dir / "memory" / "MEMORY.md"
        entries = memory_disc._parse_memory_file(mem_file)
        assert len(entries) >= 3  # At least: rules, preferences, workflow

    def test_entry_types(self, memory_disc, fixtures_dir):
        mem_file = fixtures_dir / "memory" / "MEMORY.md"
        entries = memory_disc._parse_memory_file(mem_file)
        types = {e[0] for e in entries}
        # Should have multiple types
        assert len(types) >= 2
