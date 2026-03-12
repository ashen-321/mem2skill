"""Privacy redaction module.

Redacts secrets, anonymizes paths, and filters high-entropy strings before storage.
"""

import hashlib
import math
import re
from collections import Counter
from typing import Dict

from .patterns import (
    SECRET_PATTERNS,
    extract_username_from_path,
    is_secret_file,
)


class Redactor:
    """Privacy-first redaction for session data."""

    def __init__(
        self,
        entropy_threshold: float = 3.5,
        anonymize_paths: bool = True,
        redact_secrets: bool = True,
    ):
        """Initialize redactor.

        Args:
            entropy_threshold: Shannon entropy threshold for flagging high-entropy strings
            anonymize_paths: Whether to anonymize file paths
            redact_secrets: Whether to redact secrets
        """
        self.entropy_threshold = entropy_threshold
        self.anonymize_paths = anonymize_paths
        self.redact_secrets = redact_secrets
        self.username_cache: Dict[str, str] = {}

    def redact(self, text: str | None) -> str | None:
        """Redact secrets from text.

        Args:
            text: Input text

        Returns:
            Redacted text
        """
        if not text or not self.redact_secrets:
            return text

        result = text

        # Apply all secret patterns
        for pattern in SECRET_PATTERNS:
            result = pattern.sub("[REDACTED]", result)

        # Check for high-entropy strings (potential secrets)
        result = self._redact_high_entropy(result)

        return result

    def anonymize_path(self, path: str | None) -> str | None:
        """Anonymize file path by replacing username with hash.

        Args:
            path: File path

        Returns:
            Anonymized path
        """
        if not path or not self.anonymize_paths:
            return path

        username = extract_username_from_path(path)
        if not username:
            return path

        # Use cached hash or create new one
        if username not in self.username_cache:
            username_hash = hashlib.sha256(username.encode()).hexdigest()[:8]
            self.username_cache[username] = username_hash

        username_hash = self.username_cache[username]

        # Replace username with hash in path
        result = path.replace(f"/home/{username}", f"/home/user-{username_hash}")
        result = result.replace(f"/Users/{username}", f"/Users/user-{username_hash}")
        result = result.replace(f"C:\\Users\\{username}", f"C:\\Users\\user-{username_hash}")

        return result

    def redact_tool_use(self, tool_name: str, input_params: str | None, output: str | None) -> tuple[str | None, str | None]:
        """Redact tool use data.

        Args:
            tool_name: Name of the tool
            input_params: Tool input parameters (JSON string)
            output: Tool output

        Returns:
            Tuple of (redacted_input, redacted_output)
        """
        import json as json_module

        redacted_input = input_params
        redacted_output = output

        # Parse input params to check for secret files
        file_path = None
        if input_params:
            try:
                params_dict = json_module.loads(input_params)
                file_path = params_dict.get("file_path")
            except (json_module.JSONDecodeError, AttributeError):
                # If not JSON, try to find file_path in string
                pass

            # Anonymize paths first (before redaction destroys username patterns).
            # Check for home-directory patterns rather than specific JSON keys,
            # so paths in "command" and other fields are also anonymized.
            if "/home/" in input_params or "/Users/" in input_params or "C:\\Users\\" in input_params:
                redacted_input = self.anonymize_path(input_params)

            # Then redact secrets
            redacted_input = self.redact(redacted_input)

        # Redact secrets in output
        if output:
            # Don't store large file contents if potentially secret
            if tool_name in ("Read", "Write") and file_path and is_secret_file(file_path):
                redacted_output = "[REDACTED - Secret file content]"
            else:
                # Anonymize paths in output (e.g., Glob/Bash results with usernames)
                anonymized = self.anonymize_path(output)
                redacted_output = anonymized if anonymized is not None else output
                redacted_output = self.redact(redacted_output)

        return redacted_input, redacted_output

    def _redact_high_entropy(self, text: str) -> str:
        """Redact high-entropy strings that might be secrets.

        Args:
            text: Input text

        Returns:
            Text with high-entropy strings redacted
        """
        # Find potential tokens (alphanumeric strings of 32+ chars).
        # 32 catches most API keys/tokens while avoiding common function/variable names.
        token_pattern = re.compile(r"\b[a-zA-Z0-9_\-]{32,}\b")

        def replace_if_high_entropy(match: re.Match) -> str:
            token = match.group(0)
            if self._calculate_entropy(token) >= self.entropy_threshold:
                return "[REDACTED]"
            return token

        return token_pattern.sub(replace_if_high_entropy, text)

    def _calculate_entropy(self, text: str) -> float:
        """Calculate Shannon entropy of a string.

        Args:
            text: Input string

        Returns:
            Shannon entropy value
        """
        if not text:
            return 0.0

        # Count character frequencies
        counts = Counter(text)
        length = len(text)

        # Calculate Shannon entropy
        entropy = 0.0
        for count in counts.values():
            probability = count / length
            entropy -= probability * math.log2(probability)

        return entropy

    def should_redact_file(self, file_path: str) -> bool:
        """Check if file should be completely redacted.

        Args:
            file_path: Path to file

        Returns:
            True if file should be redacted
        """
        return is_secret_file(file_path)


def create_redactor(
    entropy_threshold: float = 3.5,
    anonymize_paths: bool = True,
    redact_secrets: bool = True,
) -> Redactor:
    """Factory function to create a Redactor instance.

    Args:
        entropy_threshold: Shannon entropy threshold
        anonymize_paths: Whether to anonymize paths
        redact_secrets: Whether to redact secrets

    Returns:
        Configured Redactor instance
    """
    return Redactor(
        entropy_threshold=entropy_threshold,
        anonymize_paths=anonymize_paths,
        redact_secrets=redact_secrets,
    )
