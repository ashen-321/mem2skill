"""Secret detection patterns for privacy protection.

Comprehensive regex patterns for detecting secrets, credentials, tokens, and PII.
"""

import re
from typing import List, Pattern

# Compile all patterns for performance
SECRET_PATTERNS: List[Pattern] = [
    # API Keys and Tokens
    re.compile(r"(api[_-]?key|apikey)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-]{20,})", re.IGNORECASE),
    re.compile(r"(?i)(access[_-]?token|accesstoken)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-]{20,})"),
    re.compile(r"(?i)(secret[_-]?key|secretkey)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-]{20,})"),
    re.compile(r"(?i)(auth[_-]?token|authtoken)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-]{20,})"),
    re.compile(r"(?i)(bearer\s+)([a-zA-Z0-9_\-\.]{20,})"),

    # AWS Credentials
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS Access Key ID
    re.compile(r"(?i)aws[_-]?secret[_-]?access[_-]?key['\"]?\s*[:=]\s*['\"]?([a-zA-Z0-9/+=]{40})"),

    # GitHub Tokens
    re.compile(r"ghp_[a-zA-Z0-9]{36}"),  # GitHub Personal Access Token
    re.compile(r"gho_[a-zA-Z0-9]{36}"),  # GitHub OAuth Token
    re.compile(r"ghu_[a-zA-Z0-9]{36}"),  # GitHub User-to-Server Token
    re.compile(r"ghs_[a-zA-Z0-9]{36}"),  # GitHub Server-to-Server Token
    re.compile(r"ghr_[a-zA-Z0-9]{36}"),  # GitHub Refresh Token

    # Anthropic API Keys
    re.compile(r"sk-ant-api03-[a-zA-Z0-9_\-]{95}"),

    # OpenAI API Keys (classic sk-... and newer sk-proj-... formats)
    re.compile(r"sk-(?:proj-)?[a-zA-Z0-9_\-]{20,}"),

    # Google API Keys
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),

    # Slack Tokens
    re.compile(r"xox[baprs]-[0-9]{10,13}-[0-9]{10,13}-[a-zA-Z0-9]{24,}"),

    # Private Keys
    re.compile(r"-----BEGIN\s+(RSA\s+)?PRIVATE\s+KEY-----"),
    re.compile(r"-----BEGIN\s+OPENSSH\s+PRIVATE\s+KEY-----"),
    re.compile(r"-----BEGIN\s+PGP\s+PRIVATE\s+KEY\s+BLOCK-----"),

    # JWT Tokens
    re.compile(r"eyJ[a-zA-Z0-9_\-]{10,}\.eyJ[a-zA-Z0-9_\-]{10,}\.[a-zA-Z0-9_\-]{10,}"),

    # Database Connection Strings
    re.compile(r"(?i)(postgres|mysql|mongodb|redis)://[^:]+:[^@]+@[^/]+"),
    re.compile(r"(?i)Server=.*;Database=.*;User\s+Id=.*;Password=.*;"),

    # Email Addresses (PII)
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),

    # Credit Card Numbers (require separator groups to reduce false positives)
    # Matches: 4111-1111-1111-1111 or 4111 1111 1111 1111 (not bare 16-digit numbers)
    re.compile(r"\b[3-6]\d{3}[- ]\d{4}[- ]\d{4}[- ]\d{4}\b"),

    # SSH URLs with credentials
    re.compile(r"(?i)ssh://[^:]+:[^@]+@"),

    # Generic password patterns (match quoted or unquoted values)
    re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*(['\"])(.{8,}?)\2"),  # quoted
    re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*(\S{8,})"),  # unquoted

    # OAuth Client Secrets
    re.compile(r"(?i)(client[_-]?secret|clientsecret)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-]{20,})"),

    # Stripe API Keys
    re.compile(r"(sk|pk)_(test|live)_[0-9a-zA-Z]{24,}"),

    # Twilio Auth Token
    re.compile(r"SK[0-9a-f]{32}"),

    # Square Access Token
    re.compile(r"sq0atp-[0-9A-Za-z\-_]{22}"),

    # SendGrid API Key
    re.compile(r"SG\.[a-zA-Z0-9_\-]{22}\.[a-zA-Z0-9_\-]{43}"),

    # NPM Token
    re.compile(r"npm_[a-zA-Z0-9]{36}"),

    # PyPI Token
    re.compile(r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9\-_]{50,}"),
]

# Paths that commonly contain secrets
SECRET_FILE_PATTERNS: List[Pattern] = [
    re.compile(r"\.env$", re.IGNORECASE),
    re.compile(r"\.env\.\w+$", re.IGNORECASE),
    re.compile(r"credentials?\.json$", re.IGNORECASE),
    re.compile(r"secrets?\.ya?ml$", re.IGNORECASE),
    re.compile(r"\.npmrc$"),
    re.compile(r"\.pypirc$"),
    re.compile(r"id_rsa$"),
    re.compile(r"id_ecdsa$"),
    re.compile(r"id_ed25519$"),
    re.compile(r"\.pem$"),
    re.compile(r"\.key$"),
    re.compile(r"\.pgp$"),
]

# Username patterns for hashing
USERNAME_PATTERNS: List[Pattern] = [
    re.compile(r"/home/([^/]+)"),
    re.compile(r"/Users/([^/]+)"),
    re.compile(r"C:\\Users\\([^\\]+)"),
]


def is_potential_secret(text: str) -> bool:
    """Check if text matches any secret pattern.

    Args:
        text: String to check

    Returns:
        True if text contains potential secret
    """
    if not text:
        return False

    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return True

    return False


def is_secret_file(path: str) -> bool:
    """Check if file path is commonly used for secrets.

    Args:
        path: File path to check

    Returns:
        True if path matches secret file pattern
    """
    if not path:
        return False

    for pattern in SECRET_FILE_PATTERNS:
        if pattern.search(path):
            return True

    return False


def extract_username_from_path(path: str) -> str | None:
    """Extract username from file path.

    Args:
        path: File path

    Returns:
        Username if found, None otherwise
    """
    for pattern in USERNAME_PATTERNS:
        match = pattern.search(path)
        if match:
            return match.group(1)

    return None
