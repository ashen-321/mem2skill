"""Unit tests for configuration management."""

from pathlib import Path

import pytest

from mem2skills.config import Config, load_config


@pytest.mark.unit
def test_default_config():
    """Test default configuration values."""
    config = Config()

    # Check default paths exist
    assert config.get("paths.claude_projects") is not None
    assert config.get("paths.database") is not None
    assert config.get("extraction.incremental") is True
    assert config.get("privacy.redact_secrets") is True
    assert config.get("analysis.min_frequency") == 2


@pytest.mark.unit
def test_config_get_nested():
    """Test getting nested configuration values."""
    config = Config()

    # Get nested value
    assert config.get("paths.database") is not None
    assert isinstance(config.get("paths.database"), Path)

    # Get with default
    assert config.get("nonexistent.key", "default") == "default"


@pytest.mark.unit
def test_config_set():
    """Test setting configuration values."""
    config = Config()

    config.set("test.value", 42)
    assert config.get("test.value") == 42

    config.set("test.nested.value", "hello")
    assert config.get("test.nested.value") == "hello"


@pytest.mark.unit
def test_config_save_load(temp_dir):
    """Test saving and loading configuration."""
    config = Config()
    config.set("custom.setting", "test_value")

    # Save to file
    config_path = temp_dir / "config.yaml"
    config.save(config_path)

    assert config_path.exists()

    # Load from file
    loaded_config = Config(config_path)
    assert loaded_config.get("custom.setting") == "test_value"


@pytest.mark.unit
def test_config_path_expansion():
    """Test that paths are expanded correctly."""
    config = Config()

    # Paths should be expanded Path objects
    db_path = config.get("paths.database")
    assert isinstance(db_path, Path)
    assert not str(db_path).startswith("~")  # Should be expanded


@pytest.mark.unit
def test_load_config_with_defaults():
    """Test loading config uses defaults when file doesn't exist."""
    config = load_config(Path("/nonexistent/config.yaml"))

    # Should still have defaults
    assert config.get("paths.database") is not None
    assert config.get("extraction.incremental") is True


@pytest.mark.unit
def test_config_merge():
    """Test configuration merging from file."""
    # Create a config file with override
    import tempfile

    import yaml

    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(
            {
                "analysis": {
                    "min_frequency": 5,
                }
            },
            f,
        )
        temp_path = Path(f.name)

    try:
        # Load with override
        config_with_override = Config(temp_path)

        # Check override applied
        assert config_with_override.get("analysis.min_frequency") == 5

        # Check other defaults preserved
        assert config_with_override.get("extraction.incremental") is True
    finally:
        temp_path.unlink()


@pytest.mark.unit
def test_recall_defaults_are_off():
    """Recall ships disabled (falsifier G9) with the documented budget defaults."""
    config = Config()

    assert config.get("recall.enabled") is False
    assert config.get("recall.k") == 5
    assert config.get("recall.max_tokens") == 800
    assert config.get("recall.lambda_recency") == 0.0
    assert config.get("recall.half_life_days") == 14.0
    assert config.get("recall.lambda_usage") == 0.0
    assert config.get("recall.lambda_verified") == 0.0
    assert config.get("recall.mmr_lambda") == 0.0
    assert config.get("recall.rerank") is False
