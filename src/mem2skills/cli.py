"""Command-line interface for mem2skills.

Entry point: m2s
"""

import logging
import sys
from pathlib import Path
from typing import Optional

import click

from mem2skills import __version__
from mem2skills.config import load_config
from mem2skills.db import get_database_stats, init_database

logger = logging.getLogger(__name__)


def _find_plugin_dir() -> Optional[Path]:
    """Locate the plugin/ directory from the package source."""
    # 1. Editable install: walk up from __file__  (src/mem2skills/cli.py → repo root)
    candidate = Path(__file__).resolve().parent.parent.parent / "plugin"
    if candidate.is_dir():
        return candidate

    # 2. importlib.metadata: find source via direct_url.json (editable or VCS installs)
    try:
        from importlib.metadata import distribution
        dist = distribution("mem2skills")
        if dist.origin and hasattr(dist.origin, "url"):
            import urllib.parse
            url = dist.origin.url
            if url.startswith("file://"):
                repo_root = Path(urllib.parse.unquote(url.removeprefix("file://")))
                candidate = repo_root / "plugin"
                if candidate.is_dir():
                    return candidate
    except Exception:
        pass

    return None


@click.group()
@click.version_option(version=__version__, prog_name="mem2skills")
@click.option(
    "--config",
    type=click.Path(exists=True, path_type=Path),
    help="Path to configuration file",
)
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose logging")
@click.pass_context
def cli(ctx: click.Context, config: Optional[Path], verbose: bool) -> None:
    """mem2skills: Continuous learning from agent sessions to dynamic skills.

    Extracts patterns from agent session logs and synthesizes reusable skills.
    """
    # Setup logging
    log_level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    # Load configuration
    ctx.ensure_object(dict)
    ctx.obj["config"] = load_config(config)


@cli.command()
@click.pass_context
def init(ctx: click.Context) -> None:
    """Initialize mem2skills directory structure and database."""
    config = ctx.obj["config"]

    # Create directories
    root = config.get("paths.mem2skills_root")
    staging = config.get("paths.staging")
    archive = config.get("paths.archive")

    for directory in [root, staging, archive]:
        directory.mkdir(parents=True, exist_ok=True)
        click.echo(f"✓ Created {directory}")

    # Initialize database
    db_path = config.get("paths.database")
    conn = init_database(db_path)
    conn.close()
    click.echo(f"✓ Initialized database at {db_path}")

    # Save default config
    config_path = root / "config.yaml"
    if not config_path.exists():
        config.save(config_path)
        click.echo(f"✓ Created config file at {config_path}")

    click.echo("\n✨ mem2skills initialized successfully!")
    click.echo(f"\nNext steps:")
    click.echo("  1. Run 'm2s extract' to process session logs")
    click.echo("  2. Run 'm2s analyze' to discover patterns")
    click.echo("  3. Run 'm2s synthesize' to generate skills")


@cli.command()
@click.option("--max-sessions", type=int, help="Maximum number of sessions to process")
@click.pass_context
def extract(ctx: click.Context, max_sessions: Optional[int]) -> None:
    """Extract and process agent session logs."""
    from mem2skills.core.extractor import SessionExtractor
    from mem2skills.privacy.redactor import Redactor

    config = ctx.obj["config"]
    click.echo("🔍 Extracting session data...")

    # Get paths from config
    projects_dir = config.get("paths.claude_projects")
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    # Create redactor with config settings
    redactor = Redactor(
        entropy_threshold=config.get("privacy.entropy_threshold", 3.5),
        anonymize_paths=config.get("privacy.anonymize_paths", True),
        redact_secrets=config.get("privacy.redact_secrets", True),
    )

    # Initialize extractor
    conn = init_database(db_path)
    extractor = SessionExtractor(
        db_conn=conn,
        redactor=redactor,
        incremental=config.get("extraction.incremental", True),
        batch_size=config.get("extraction.batch_size", 100),
    )

    try:
        # Extract sessions
        stats = extractor.extract_from_directory(projects_dir)

        # Display results
        click.echo(f"✓ Processed {stats['sessions_processed']} sessions")
        click.echo(f"  - Skipped {stats['sessions_skipped']} unchanged files")
        click.echo(f"  - Extracted {stats['messages_extracted']} messages")
        click.echo(f"  - Extracted {stats['tool_uses_extracted']} tool uses")

        if stats["errors"] > 0:
            click.echo(f"⚠ Encountered {stats['errors']} errors", err=True)

    finally:
        conn.close()


@cli.command()
@click.option("--include-memory", is_flag=True, help="Include memory file analysis")
@click.pass_context
def analyze(ctx: click.Context, include_memory: bool) -> None:
    """Analyze sessions and discover patterns."""
    from mem2skills.core.analyzer import PatternAnalyzer

    config = ctx.obj["config"]
    click.echo("🔬 Analyzing patterns...")

    # Get paths
    db_path = Path(config.get("paths.database", "~/.claude/mem2skills/mem2skills.db")).expanduser()

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' and 'm2s extract' first.")
        sys.exit(1)

    # Create analyzer with config settings
    analyzer = PatternAnalyzer(
        db_path=db_path,
        min_frequency=config.get("analysis.min_frequency", 3),
        min_score=config.get("analysis.min_score", 0.5),
        sequence_length=config.get("analysis.sequence_length", 3),
        recency_days=config.get("analysis.recency_days", 30),
    )

    # Discover patterns
    try:
        patterns = analyzer.analyze(include_memory=include_memory)

        if not patterns:
            click.echo("⚠ No patterns discovered (none met minimum frequency or score)")
            return

        # Store patterns
        stored = analyzer.store_patterns(patterns)

        # Display summary
        click.echo(f"\n✓ Discovered {len(patterns)} patterns")
        click.echo(f"✓ Stored {stored} patterns to database")

        # Show top patterns
        click.echo("\n📊 Top Patterns:")
        for i, pattern in enumerate(patterns[:5], 1):
            click.echo(f"\n{i}. {pattern.description}")
            click.echo(f"   Score: {pattern.score:.3f} | Frequency: {pattern.frequency}")
            click.echo(f"   Type: {pattern.pattern_type.value}")
            if pattern.context_tags:
                click.echo(f"   Projects: {', '.join(pattern.context_tags[:3])}")

        if len(patterns) > 5:
            click.echo(f"\n... and {len(patterns) - 5} more patterns")

    except Exception as e:
        click.echo(f"✗ Analysis failed: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--min-score", type=float, default=0.0, help="Minimum pattern score to synthesize")
@click.pass_context
def synthesize(ctx: click.Context, min_score: float) -> None:
    """Generate SKILL.md files from patterns."""
    from mem2skills.core.synthesizer import SkillSynthesizer

    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' and 'm2s extract' first.")
        sys.exit(1)

    click.echo("⚗️  Synthesizing skills...")

    synthesizer = SkillSynthesizer(
        db_path=db_path,
        staging_dir=config.get("paths.staging"),
        skills_dir=config.get("paths.claude_skills"),
        config=config,
    )

    stats = synthesizer.synthesize(min_score=min_score)

    click.echo(f"✓ Created {stats['created']} skills in staging")
    if stats["auto_promoted"]:
        click.echo(f"✓ Auto-promoted {stats['auto_promoted']} high-scoring skills")
    if stats["skipped"]:
        click.echo(f"  Skipped {stats['skipped']} (already have skills)")
    if stats["errors"]:
        click.echo(f"⚠ {stats['errors']} errors during synthesis", err=True)


@cli.command()
@click.argument("skill_name")
@click.pass_context
def promote(ctx: click.Context, skill_name: str) -> None:
    """Promote a staged skill to active."""
    from mem2skills.core.synthesizer import SkillSynthesizer

    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    click.echo(f"📦 Promoting skill: {skill_name}")

    synthesizer = SkillSynthesizer(
        db_path=db_path,
        staging_dir=config.get("paths.staging"),
        skills_dir=config.get("paths.claude_skills"),
        config=config,
    )

    try:
        install_path = synthesizer.promote(skill_name)
        click.echo(f"✓ Installed to {install_path}")
    except (FileNotFoundError, ValueError) as e:
        click.echo(f"✗ {e}", err=True)
        sys.exit(1)


@cli.command()
@click.argument("skill_name")
@click.pass_context
def retire(ctx: click.Context, skill_name: str) -> None:
    """Retire an active skill and archive it."""
    config = ctx.obj["config"]
    click.echo(f"🗄️  Retiring skill: {skill_name}")

    # TODO: Implement retirement logic (Phase 5)
    click.echo("⚠ Retirement not yet implemented (Phase 5)")


@cli.command()
@click.pass_context
def update(ctx: click.Context) -> None:
    """Update skill lifecycle (decay, refresh, merge)."""
    config = ctx.obj["config"]
    click.echo("🔄 Updating skill lifecycle...")

    # TODO: Implement update logic (Phase 5)
    click.echo("⚠ Update not yet implemented (Phase 5)")


@cli.command()
@click.option("--patterns", is_flag=True, help="Show discovered patterns")
@click.option("--stale", is_flag=True, help="Show stale skills")
@click.pass_context
def status(ctx: click.Context, patterns: bool, stale: bool) -> None:
    """Show system status and statistics."""
    config = ctx.obj["config"]
    db_path = config.get("paths.database")

    if not db_path.exists():
        click.echo("⚠ Database not initialized. Run 'm2s init' first.")
        sys.exit(1)

    conn = init_database(db_path)
    stats = get_database_stats(conn)
    conn.close()

    # Display stats
    click.echo("📊 mem2skills Status\n")
    click.echo(f"Sessions processed: {stats['sessions']}")
    click.echo(f"Messages extracted: {stats['messages']}")
    click.echo(f"Tool uses recorded: {stats['tool_uses']}")
    click.echo(f"Patterns discovered: {stats['patterns']}")

    skills_by_state = stats.get("skills_by_state", {})
    click.echo(f"\nSkills:")
    click.echo(f"  Staged: {skills_by_state.get('staged', 0)}")
    click.echo(f"  Active: {skills_by_state.get('active', 0)}")
    click.echo(f"  Retired: {skills_by_state.get('retired', 0)}")

    if stats.get("last_run"):
        last_run = stats["last_run"]
        status_emoji = "✓" if last_run["success"] else "✗"
        click.echo(f"\nLast run: {status_emoji} {last_run['type']} at {last_run['started_at']}")

    if stats["sessions"] == 0:
        click.echo("\n💡 No sessions processed yet. Run 'm2s extract' to get started.")


@cli.command()
@click.option("--all", "list_all", is_flag=True, help="List all skills (including retired)")
@click.pass_context
def list(ctx: click.Context, list_all: bool) -> None:
    """List skills."""
    config = ctx.obj["config"]
    click.echo("📋 Listing skills...")

    # TODO: Implement list logic (Phase 7)
    click.echo("⚠ List not yet implemented (Phase 7)")


@cli.command()
@click.option(
    "--target",
    type=click.Choice(["claude-code", "cursor", "copilot", "windsurf", "aider", "all"]),
    default="all",
    help="Target platform for export",
)
@click.option("--dry-run", is_flag=True, help="Preview export without writing files")
@click.pass_context
def export(ctx: click.Context, target: str, dry_run: bool) -> None:
    """Export skills to other agent frameworks."""
    config = ctx.obj["config"]
    click.echo(f"📤 Exporting skills to {target}...")

    # TODO: Implement export logic (Phase 6)
    click.echo("⚠ Export not yet implemented (Phase 6)")


@cli.command("install-plugin")
@click.option("--source", type=click.Path(exists=True, path_type=Path), default=None,
              help="Path to mem2skills repo root (auto-detected from install location)")
@click.pass_context
def install_plugin(ctx: click.Context, source: Optional[Path]) -> None:
    """Install mem2skills as a Claude Code plugin via marketplace."""
    import shutil
    import subprocess

    # Find the marketplace directory (sibling of plugin/)
    plugin_dir = source or _find_plugin_dir()
    if plugin_dir is None or not plugin_dir.is_dir():
        click.echo("✗ Plugin directory not found.", err=True)
        click.echo("  Pass --source /path/to/mem2skills/plugin explicitly.", err=True)
        sys.exit(1)

    # Marketplace manifest lives at the repo root (.claude-plugin/marketplace.json)
    marketplace_dir = plugin_dir.parent
    if not (marketplace_dir / ".claude-plugin" / "marketplace.json").is_file():
        click.echo(f"✗ Marketplace manifest not found at {marketplace_dir}", err=True)
        sys.exit(1)

    if not shutil.which("claude"):
        click.echo("✗ 'claude' CLI not found on PATH.", err=True)
        click.echo("  Install Claude Code first: https://docs.anthropic.com/en/docs/claude-code", err=True)
        sys.exit(1)

    # Step 1: Add local marketplace
    click.echo(f"Adding marketplace from {marketplace_dir}...")
    result = subprocess.run(
        ["claude", "plugin", "marketplace", "add", str(marketplace_dir)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        # May already be added — check if it's a real error
        stderr = result.stderr.strip()
        if stderr and "already" not in stderr.lower():
            click.echo(f"✗ Failed to add marketplace: {stderr}", err=True)
            sys.exit(1)
    click.echo("✓ Marketplace registered")

    # Step 2: Install plugin from marketplace
    click.echo("Installing mem2skills plugin...")
    result = subprocess.run(
        ["claude", "plugin", "install", "mem2skills@mem2skills-local"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip()
        if stderr and "already" not in stderr.lower():
            click.echo(f"✗ Failed to install plugin: {stderr}", err=True)
            click.echo(f"  stdout: {result.stdout.strip()}", err=True)
            sys.exit(1)
    click.echo("✓ Plugin installed")

    # Clean up old symlink if it exists
    old_symlink = Path.home() / ".claude" / "plugins" / "mem2skills"
    if old_symlink.is_symlink():
        old_symlink.unlink()
        click.echo("✓ Removed old symlink")

    click.echo("\nPlugin installed. Restart Claude Code to pick up the new plugin.")


@cli.command()
@click.pass_context
def run(ctx: click.Context) -> None:
    """Run full pipeline (extract → analyze → synthesize → update)."""
    config = ctx.obj["config"]
    click.echo("🚀 Running full mem2skills pipeline...\n")

    # Run each phase in sequence
    ctx.invoke(extract)
    click.echo()
    ctx.invoke(analyze)
    click.echo()
    ctx.invoke(synthesize)
    click.echo()
    ctx.invoke(update)

    click.echo("\n✨ Pipeline complete!")


if __name__ == "__main__":
    cli()
