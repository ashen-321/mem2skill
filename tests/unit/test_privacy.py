"""Unit tests for privacy module."""

import pytest

from mem2skills.privacy.patterns import (
    extract_username_from_path,
    is_potential_secret,
    is_secret_file,
)
from mem2skills.privacy.redactor import Redactor


@pytest.mark.unit
class TestPatterns:
    """Tests for secret detection patterns."""

    def test_detect_api_key(self):
        """Test API key detection."""
        text = "api_key = sk-ant-api03-abc123def456ghi789jkl012"
        assert is_potential_secret(text)

    def test_detect_github_token(self):
        """Test GitHub token detection."""
        text = "token: ghp_1234567890abcdefghijklmnopqrstuvwxyz"
        assert is_potential_secret(text)

    def test_detect_aws_key(self):
        """Test AWS access key detection."""
        text = "AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE"
        assert is_potential_secret(text)

    def test_detect_jwt(self):
        """Test JWT token detection."""
        text = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        assert is_potential_secret(text)

    def test_detect_email(self):
        """Test email address detection."""
        text = "Contact us at test@example.com"
        assert is_potential_secret(text)

    def test_no_false_positive_on_normal_text(self):
        """Test that normal text doesn't trigger false positives."""
        text = "This is just a normal sentence with no secrets."
        assert not is_potential_secret(text)

    def test_detect_secret_file_env(self):
        """Test .env file detection."""
        assert is_secret_file(".env")
        assert is_secret_file(".env.local")
        assert is_secret_file(".env.production")

    def test_detect_secret_file_credentials(self):
        """Test credentials file detection."""
        assert is_secret_file("credentials.json")
        assert is_secret_file("secrets.yaml")

    def test_detect_secret_file_keys(self):
        """Test key file detection."""
        assert is_secret_file("id_rsa")
        assert is_secret_file("private.key")
        assert is_secret_file("cert.pem")

    def test_not_secret_file_normal(self):
        """Test that normal files aren't flagged."""
        assert not is_secret_file("README.md")
        assert not is_secret_file("main.py")
        assert not is_secret_file("config.yaml")

    def test_extract_username_linux(self):
        """Test username extraction from Linux path."""
        path = "/home/johndoe/projects/myapp"
        assert extract_username_from_path(path) == "johndoe"

    def test_extract_username_macos(self):
        """Test username extraction from macOS path."""
        path = "/Users/janedoe/Documents/code"
        assert extract_username_from_path(path) == "janedoe"

    def test_extract_username_windows(self):
        """Test username extraction from Windows path."""
        path = "C:\\Users\\testuser\\AppData\\Local"
        assert extract_username_from_path(path) == "testuser"

    def test_no_username_in_path(self):
        """Test path without username."""
        path = "/opt/myapp/config"
        assert extract_username_from_path(path) is None


@pytest.mark.unit
class TestRedactor:
    """Tests for redactor functionality."""

    def test_redact_api_key(self):
        """Test API key redaction."""
        redactor = Redactor()
        text = "api_key = sk-ant-api03-abc123def456ghi789jkl012"
        result = redactor.redact(text)
        assert "sk-ant-api03" not in result
        assert "[REDACTED]" in result

    def test_redact_github_token(self):
        """Test GitHub token redaction."""
        redactor = Redactor()
        text = "token: ghp_1234567890abcdefghijklmnopqrstuvwxyz"
        result = redactor.redact(text)
        assert "ghp_" not in result
        assert "[REDACTED]" in result

    def test_redact_email(self):
        """Test email redaction."""
        redactor = Redactor()
        text = "Contact: user@example.com"
        result = redactor.redact(text)
        assert "@example.com" not in result
        assert "[REDACTED]" in result

    def test_no_redaction_normal_text(self):
        """Test that normal text isn't redacted."""
        redactor = Redactor()
        text = "This is a normal sentence."
        result = redactor.redact(text)
        assert result == text

    def test_anonymize_linux_path(self):
        """Test Linux path anonymization."""
        redactor = Redactor()
        path = "/home/johndoe/projects/myapp/main.py"
        result = redactor.anonymize_path(path)
        assert "johndoe" not in result
        assert "user-" in result
        assert "/home/" in result

    def test_anonymize_macos_path(self):
        """Test macOS path anonymization."""
        redactor = Redactor()
        path = "/Users/janedoe/Documents/code"
        result = redactor.anonymize_path(path)
        assert "janedoe" not in result
        assert "user-" in result
        assert "/Users/" in result

    def test_anonymize_windows_path(self):
        """Test Windows path anonymization."""
        redactor = Redactor()
        path = "C:\\Users\\testuser\\AppData\\Local"
        result = redactor.anonymize_path(path)
        assert "testuser" not in result
        assert "user-" in result

    def test_consistent_username_hashing(self):
        """Test that same username always gets same hash."""
        redactor = Redactor()
        path1 = "/home/johndoe/file1.py"
        path2 = "/home/johndoe/file2.py"
        result1 = redactor.anonymize_path(path1)
        result2 = redactor.anonymize_path(path2)

        # Extract the hash from both results
        hash1 = result1.split("user-")[1].split("/")[0]
        hash2 = result2.split("user-")[1].split("/")[0]

        assert hash1 == hash2

    def test_redact_tool_use_read_secret_file(self):
        """Test redacting Read tool output for secret files."""
        redactor = Redactor()
        input_params = '{"file_path": "/home/user/.env"}'
        output = "API_KEY=secret123\nPASSWORD=pass456"

        redacted_input, redacted_output = redactor.redact_tool_use("Read", input_params, output)

        assert redacted_output == "[REDACTED - Secret file content]"

    def test_redact_tool_use_normal_file(self):
        """Test that normal file output isn't fully redacted."""
        redactor = Redactor()
        input_params = '{"file_path": "/home/user/README.md"}'
        output = "# My Project\nThis is a normal file."

        redacted_input, redacted_output = redactor.redact_tool_use("Read", input_params, output)

        assert redacted_output == output  # Should be unchanged

    def test_high_entropy_detection(self):
        """Test high-entropy string detection (40+ chars per design)."""
        redactor = Redactor(entropy_threshold=3.5)

        # High entropy string (40+ chars, random-looking)
        token = "aB3dEf7gHi9jKl1mNo5pQr8sTuVwXyZ0a2B4cD6eF"
        text = f"token: {token}"
        result = redactor.redact(text)
        assert token not in result

    def test_entropy_calculation(self):
        """Test Shannon entropy calculation."""
        redactor = Redactor()

        # Low entropy (repeated characters)
        assert redactor._calculate_entropy("aaaaaaaaaa") < 1.0

        # High entropy (random-looking)
        assert redactor._calculate_entropy("aB3dEf7gHi9jKl1mNo5pQr8sT") > 3.0

    def test_disable_redaction(self):
        """Test disabling redaction."""
        redactor = Redactor(redact_secrets=False)
        text = "api_key = secret123456"
        result = redactor.redact(text)
        assert result == text

    def test_disable_path_anonymization(self):
        """Test disabling path anonymization."""
        redactor = Redactor(anonymize_paths=False)
        path = "/home/johndoe/file.py"
        result = redactor.anonymize_path(path)
        assert result == path


@pytest.mark.unit
class TestUsernameFreeTextScrub:
    """The username must be scrubbed from free text, not just path prefixes.

    Regression: `ls -la` output ("rw-r--r-- alfred alfred ...") leaked the
    username into stored episodes even though /home/<user> paths were handled.
    """

    def test_scrub_username_after_seeing_path(self):
        redactor = Redactor()
        # Seeing the path teaches the redactor the username.
        redactor.anonymize_path("/home/alfred/project/main.py")
        out = redactor.redact("-rw-r--r--. 1 alfred alfred 379531 paper.pdf")
        assert "alfred" not in out

    def test_scrub_is_idempotent_and_consistent(self):
        redactor = Redactor()
        redactor.anonymize_path("/home/alfred/x")
        first = redactor.redact("owned by alfred")
        second = redactor.redact("owned by alfred")
        assert "alfred" not in first
        assert first == second

    def test_no_overscrub_of_substrings(self):
        """A username must not be scrubbed out of unrelated longer words."""
        redactor = Redactor()
        redactor.anonymize_path("/home/al/x")  # short username 'al'
        out = redactor.redact("the algorithm balances all values")
        # 'al' should not nuke 'algorithm'/'balances'/'all'
        assert "algorithm" in out and "balances" in out

    def test_scrub_username_glued_to_marker(self):
        """Username merged onto an anonymization marker must still be stripped.

        Mirrors the `ls -la` column-collapse artifact `user-<hash>alfred`.
        """
        redactor = Redactor()
        redactor.anonymize_path("/home/alfred/x")
        out = redactor.redact("-rw-r--r--. 1 user-8bb893afalfred  4096 May 19 f")
        assert "alfred" not in out


@pytest.mark.unit
class TestProjectRootAnonymization:
    """Optional anonymization of non-home project roots (e.g. /codes)."""

    def test_project_root_anonymized_when_configured(self):
        redactor = Redactor(project_roots=["/codes"])
        out = redactor.anonymize_path("/codes/agents/stem-agent/paper.tex")
        assert "/codes/agents" not in out
        assert "stem-agent" not in out

    def test_project_root_off_by_default(self):
        redactor = Redactor()
        path = "/codes/agents/stem-agent/paper.tex"
        assert redactor.anonymize_path(path) == path
