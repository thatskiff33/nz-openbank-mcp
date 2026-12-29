"""Environment-driven configuration for the Akahu MCP server.

See https://developers.akahu.nz/docs/personal-apps for the dual-header auth model:
- Authorization: Bearer <user_token>
- X-Akahu-Id: <app_token>

Settings come from process environment variables. An env file is read only when
AKAHU_ENV_FILE names an absolute path; the working directory is never searched.
The Akahu API host is pinned unless AKAHU_ALLOW_CUSTOM_BASE_URL=true is set in
the process environment (an env file cannot set it).
"""

from __future__ import annotations

import os
import re
import sys
from functools import cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

ENV_FILE_VAR = "AKAHU_ENV_FILE"
ALLOW_CUSTOM_BASE_URL_VAR = "AKAHU_ALLOW_CUSTOM_BASE_URL"
AKAHU_API_HOST = "api.akahu.io"
MIN_BEARER_TOKEN_LENGTH = 32
MIN_JWT_SIGNING_KEY_BYTES = 32
DEFAULT_SESSION_DAYS = 30
MIN_SESSION_DAYS = 1
MAX_SESSION_DAYS = 90
# A random hex or base64 secret of the minimum length has far more distinct
# characters than this; a repeated or patterned one does not.
MIN_SECRET_DISTINCT_CHARS = 10
KEYGEN_HINT = "Generate one with `openssl rand -base64 48`."
# Each host takes credentials differently; see "Packaging" in AGENTS.md.
AKAHU_CREDENTIALS_HELP = (
    "Set AKAHU_APP_TOKEN and AKAHU_USER_TOKEN in the plugin settings (Claude Code, "
    "Cursor), the extension settings (Claude Desktop) or the environment that "
    "launches the server (Codex, Grok Build, uvx), then restart the server."
)
DEFAULT_ALLOWED_REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://cursor.com/agents/mcp/oauth/callback",
    "https://www.cursor.com/agents/mcp/oauth/callback",
    "http://localhost:*",
    "http://127.0.0.1:*",
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# host or host:port; a bracketed IPv6 address is allowed. No scheme, path or wildcard.
# ASCII only: \d would also match full-width and other Unicode digits.
_HOST_ENTRY = re.compile(r"(?:\[[0-9a-f:.]+\]|[a-z0-9._-]+)(?::([0-9]{1,5}))?", re.ASCII)
_MAX_PORT = 65535

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class EnvFileError(ValueError):
    """AKAHU_ENV_FILE names a path that cannot be used."""


def explicit_env_file() -> Path | None:
    """The env file named by AKAHU_ENV_FILE, or None when unset."""
    raw = os.environ.get(ENV_FILE_VAR, "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        raise EnvFileError(f"{ENV_FILE_VAR} must be an absolute path")
    if not path.is_file():
        raise EnvFileError(f"{ENV_FILE_VAR} does not name a file: {path}")
    # Windows reports every file as group/other writable, so the mode check is
    # POSIX only. A literal sys.platform test lets mypy skip os.getuid on Windows.
    if sys.platform != "win32":
        st = path.stat()
        if st.st_mode & 0o022:
            raise EnvFileError(f"{ENV_FILE_VAR} must not be writable by group or others: {path}")
        if st.st_uid not in (0, os.getuid()):
            raise EnvFileError(f"{ENV_FILE_VAR} must be owned by root or the current user: {path}")
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        raise EnvFileError(f"{ENV_FILE_VAR} cannot be read: {path}") from None
    try:
        raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        # The decode error quotes the offending bytes, which may be part of a token.
        raise EnvFileError(f"{ENV_FILE_VAR} is not valid UTF-8: {path}") from None
    return path


def custom_base_url_allowed() -> bool:
    """True only when the process environment opts in to a non-Akahu host."""
    return os.environ.get(ALLOW_CUSTOM_BASE_URL_VAR, "").strip().lower() in {"1", "true", "yes"}


class _Settings(BaseSettings):
    """Process environment first, then the explicit env file if one is named."""

    # Model-level validation errors otherwise echo the raw input, tokens included.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        env_file = explicit_env_file()
        if env_file is None:
            return (init_settings, env_settings)
        return (
            init_settings,
            env_settings,
            DotEnvSettingsSource(settings_cls, env_file=env_file, env_file_encoding="utf-8"),
        )


class AkahuConfig(_Settings):
    """All Akahu credentials and safety flags."""

    model_config = SettingsConfigDict(
        env_prefix="AKAHU_",
        extra="ignore",
        case_sensitive=False,
    )

    app_token: SecretStr = Field(
        default=SecretStr(""), description="Akahu App Token (X-Akahu-Id header)"
    )
    user_token: SecretStr = Field(
        default=SecretStr(""), description="Akahu User Token (Authorization Bearer)"
    )
    base_url: str = Field(default=f"https://{AKAHU_API_HOST}/v1")
    read_only: bool = Field(default=True, description="Refuse all write tools when true")
    automation_bypass: bool = Field(
        default=False,
        description="Skip elicit() for automatable writes (only when read_only is false)",
    )
    mask_accounts: bool = Field(
        default=False,
        description="Mask account numbers to bank code, last four digits and suffix",
    )
    mark_bank_text: bool = Field(
        default=False,
        description="Warn the model that bank text is not proof and show other_account",
    )
    request_timeout: int = Field(default=10, ge=1, le=120)
    log_level: LogLevel = Field(default="INFO")

    @field_validator("mask_accounts", "mark_bank_text", mode="before")
    @classmethod
    def _unset_is_off(cls, value: object) -> object:
        # A host install from before one of these existed may pass an empty
        # value or the unresolved placeholder; both mean the default.
        if isinstance(value, str) and (
            not value.strip() or re.fullmatch(r"\$\{[^}]*\}", value.strip())
        ):
            return False
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        """Require HTTPS to the Akahu API host unless a custom host is opted in."""
        value = value.strip()
        if any(ch.isspace() or not ch.isprintable() for ch in value):
            raise ValueError("AKAHU_BASE_URL must not contain whitespace or control characters")
        if "?" in value:
            raise ValueError("AKAHU_BASE_URL must not include a query string")
        if "#" in value:
            raise ValueError("AKAHU_BASE_URL must not include a fragment")
        parsed = urlsplit(value)
        if parsed.scheme != "https":
            raise ValueError("AKAHU_BASE_URL must use https")
        if not parsed.hostname:
            raise ValueError("AKAHU_BASE_URL must include a host")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("AKAHU_BASE_URL must not include credentials")
        on_akahu = parsed.hostname == AKAHU_API_HOST and parsed.port in (None, 443)
        if not on_akahu and not custom_base_url_allowed():
            raise ValueError(
                f"AKAHU_BASE_URL must be on https://{AKAHU_API_HOST}; set "
                f"{ALLOW_CUSTOM_BASE_URL_VAR}=true in the process environment "
                "to use another host"
            )
        return value.rstrip("/")

    @model_validator(mode="after")
    def _reject_incoherent_bypass(self) -> Self:
        """Reject AKAHU_READ_ONLY=true combined with AKAHU_AUTOMATION_BYPASS=true."""
        if self.automation_bypass and self.read_only:
            raise ValueError(
                "AKAHU_AUTOMATION_BYPASS=true requires AKAHU_READ_ONLY=false. Either set "
                "AKAHU_READ_ONLY=false to enable writes, or "
                "AKAHU_AUTOMATION_BYPASS=false to silence this error."
            )
        return self

    @property
    def missing_tokens(self) -> list[str]:
        """The token variables that are unset or empty, by name."""
        return [
            var
            for var, token in (
                ("AKAHU_APP_TOKEN", self.app_token),
                ("AKAHU_USER_TOKEN", self.user_token),
            )
            if not token.get_secret_value()
        ]

    @property
    def is_configured(self) -> bool:
        """True iff both tokens are present (non-empty)."""
        return bool(self.app_token.get_secret_value()) and bool(self.user_token.get_secret_value())

    @property
    def auth_headers(self) -> dict[str, str]:
        """The two headers every Akahu request needs."""
        return {
            "Authorization": f"Bearer {self.user_token.get_secret_value()}",
            "X-Akahu-Id": self.app_token.get_secret_value(),
        }


def _one_line(message: str) -> str:
    # Messages can quote a path or list entry from the environment; a newline or
    # terminal escape in it must not split the line or reach the terminal raw.
    return "".join(ch if ch.isprintable() else "?" for ch in " ".join(message.split()))


def missing_tokens_phrase(missing: list[str]) -> str:
    """Name the unset token variables, for example "AKAHU_APP_TOKEN is not set"."""
    if len(missing) == 1:
        return f"{missing[0]} is not set"
    return f"{' and '.join(missing)} are not set"


def settings_error_lines(exc: ValidationError | EnvFileError) -> list[str]:
    """One line per problem, naming the variable to fix and never its value."""
    if isinstance(exc, EnvFileError):
        return [_one_line(str(exc))]
    lines = []
    for error in exc.errors(include_url=False, include_context=False, include_input=False):
        message = _one_line(error["msg"].removeprefix("Value error, "))
        if error["loc"]:
            # Fields with an alias report the alias; AkahuConfig fields report the
            # bare field name, which takes the AKAHU_ prefix.
            field = str(error["loc"][0])
            var = f"AKAHU_{field}".upper() if field in AkahuConfig.model_fields else field
            if var not in message:
                message = f"{var}: {message}"
        lines.append(message)
    return lines


@cache
def get_config() -> AkahuConfig:
    """The process's AkahuConfig, read once so safety flags cannot change before restart."""
    return AkahuConfig()


class McpHttpConfig(_Settings):
    """HTTP transport settings for the public HTTPS reverse-proxy deployment."""

    model_config = SettingsConfigDict(
        env_prefix="AKAHU_",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    auth_mode: Literal["bearer", "oauth"] = Field(
        default="bearer",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_AUTH_MODE",
            "OPENBANK_MCP_AUTH_MODE",
        ),
        description="Inbound MCP auth mode for HTTP clients: bearer or oauth",
    )
    bearer_token: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_BEARER_TOKEN",
            "OPENBANK_MCP_BEARER_TOKEN",
        ),
        description="Required inbound MCP bearer token for HTTP clients",
    )
    host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_HTTP_HOST",
            "OPENBANK_MCP_HTTP_HOST",
        ),
    )
    port: int = Field(
        default=8091,
        ge=1,
        le=65535,
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_HTTP_PORT",
            "OPENBANK_MCP_HTTP_PORT",
        ),
    )
    path: str = Field(
        default="/mcp",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_HTTP_PATH",
            "OPENBANK_MCP_HTTP_PATH",
        ),
    )
    allowed_hosts: str = Field(
        default="",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_ALLOWED_HOSTS",
            "OPENBANK_MCP_ALLOWED_HOSTS",
        ),
        description="Comma-separated host[:port] values accepted as Host besides loopback",
    )

    @field_validator("auth_mode", mode="before")
    @classmethod
    def _normalise_auth_mode(cls, value: object) -> object:
        """Accept uppercase env values while preserving the Literal contract."""
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("bearer_token", mode="before")
    @classmethod
    def _strip_bearer_token(cls, value: object) -> object:
        """Normalize bearer token input without requiring it for OAuth mode."""
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        """Require FastMCP's internal HTTP path to be absolute."""
        if not value.startswith("/"):
            raise ValueError("NZ_OPENBANK_MCP_HTTP_PATH must start with /")
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def _validate_allowed_hosts(cls, value: str) -> str:
        """Accept only plain host or host:port entries."""
        for entry in _split_csv_lower(value):
            match = _HOST_ENTRY.fullmatch(entry)
            if match is None or (match.group(1) and not 1 <= int(match.group(1)) <= _MAX_PORT):
                raise ValueError(
                    "NZ_OPENBANK_MCP_ALLOWED_HOSTS entries must be host or host:port, "
                    "without scheme, path or "
                    f"wildcard (use the punycode form of an international name): {entry}"
                )
        return value

    @property
    def allowed_host_list(self) -> list[str]:
        """Hosts accepted in the Host header besides loopback, lowercased."""
        return list(_split_csv_lower(self.allowed_hosts))

    @model_validator(mode="after")
    def _require_bearer_token(self) -> Self:
        """Require a strong bearer token when HTTP runs in bearer mode."""
        if self.auth_mode != "bearer":
            return self
        token = self.bearer_token.get_secret_value()
        if not token:
            raise ValueError("NZ_OPENBANK_MCP_BEARER_TOKEN is required for HTTP bearer mode")
        if len(token) < MIN_BEARER_TOKEN_LENGTH:
            raise ValueError(
                "NZ_OPENBANK_MCP_BEARER_TOKEN must be at least "
                f"{MIN_BEARER_TOKEN_LENGTH} characters"
            )
        if not all("!" <= ch <= "~" for ch in token):
            raise ValueError("NZ_OPENBANK_MCP_BEARER_TOKEN must be visible ASCII with no spaces")
        if _low_diversity(token):
            raise ValueError(f"NZ_OPENBANK_MCP_BEARER_TOKEN looks low-entropy. {KEYGEN_HINT}")
        return self


class McpOAuthConfig(_Settings):
    """Google-backed OAuth proxy settings for the HTTP transport."""

    model_config = SettingsConfigDict(
        env_prefix="AKAHU_",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    google_client_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_GOOGLE_CLIENT_ID",
            "OPENBANK_MCP_GOOGLE_CLIENT_ID",
        ),
        description="Google OAuth client ID used by the inbound OAuth proxy",
    )
    google_client_secret: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET",
            "OPENBANK_MCP_GOOGLE_CLIENT_SECRET",
        ),
        description="Google OAuth client secret used by the inbound OAuth proxy",
    )
    public_base_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_PUBLIC_BASE_URL",
            "OPENBANK_MCP_PUBLIC_BASE_URL",
        ),
        description="Public URL prefix where OAuth endpoints are reachable",
    )
    allowed_users: str = Field(
        default="",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_ALLOWED_USERS",
            "OPENBANK_MCP_ALLOWED_USERS",
        ),
        description="Comma-separated allowlist of Google email addresses",
    )
    allowed_domains: str = Field(
        default="",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_ALLOWED_DOMAINS",
            "OPENBANK_MCP_ALLOWED_DOMAINS",
        ),
        description="Comma-separated allowlist of primary Google Workspace domains (hd claim)",
    )
    jwt_signing_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_JWT_SIGNING_KEY",
            "OPENBANK_MCP_JWT_SIGNING_KEY",
        ),
        description="Key that signs FastMCP-issued tokens",
    )
    state_encryption_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY",
            "OPENBANK_MCP_STATE_ENCRYPTION_KEY",
        ),
        description="Key that encrypts the state directory",
    )
    state_encryption_key_previous: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS",
            "OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS",
        ),
        description="Former state encryption key, still accepted for reads during rotation",
    )
    state_dir: str = Field(
        default="",
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_STATE_DIR",
            "OPENBANK_MCP_STATE_DIR",
        ),
        description="Absolute directory for durable OAuth client registrations",
    )
    allowed_redirect_uris: str = Field(
        default=",".join(DEFAULT_ALLOWED_REDIRECT_URIS),
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_ALLOWED_REDIRECT_URIS",
            "OPENBANK_MCP_ALLOWED_REDIRECT_URIS",
        ),
        description="Comma-separated client redirect URI patterns accepted at registration",
    )
    session_days: int = Field(
        default=DEFAULT_SESSION_DAYS,
        validation_alias=AliasChoices(
            "NZ_OPENBANK_MCP_SESSION_DAYS",
            "OPENBANK_MCP_SESSION_DAYS",
        ),
        description="Days a connector session lasts from Google sign-in",
    )

    @field_validator(
        "google_client_id",
        "public_base_url",
        "allowed_users",
        "allowed_domains",
        "state_dir",
        "allowed_redirect_uris",
    )
    @classmethod
    def _strip_string(cls, value: str) -> str:
        """Normalize whitespace-heavy env values."""
        return value.strip()

    @field_validator("session_days", mode="before")
    @classmethod
    def _validate_session_days(cls, value: object) -> int:
        """Accept only a whole number of days within the supported range."""
        days: int | None = None
        if isinstance(value, int) and not isinstance(value, bool):
            days = value
        elif isinstance(value, str):
            text = value.strip()
            # Checking the length first keeps a huge value on the range message
            # instead of Python's integer digit-limit error.
            if text.isascii() and text.isdigit() and len(text) <= len(str(MAX_SESSION_DAYS)):
                days = int(text)
        if days is None or not MIN_SESSION_DAYS <= days <= MAX_SESSION_DAYS:
            raise ValueError(
                f"NZ_OPENBANK_MCP_SESSION_DAYS must be a whole number from "
                f"{MIN_SESSION_DAYS} to {MAX_SESSION_DAYS}"
            )
        return days

    @field_validator("public_base_url")
    @classmethod
    def _validate_public_base_url(cls, value: str) -> str:
        """Require the externally reachable OAuth URL prefix to be HTTPS."""
        if not value:
            return value
        parsed = urlsplit(value)
        if parsed.scheme != "https":
            raise ValueError("NZ_OPENBANK_MCP_PUBLIC_BASE_URL must use https")
        if not parsed.netloc:
            raise ValueError("NZ_OPENBANK_MCP_PUBLIC_BASE_URL must include a host")
        match = _HOST_ENTRY.fullmatch(parsed.netloc.lower())
        if match is None:
            raise ValueError(
                "NZ_OPENBANK_MCP_PUBLIC_BASE_URL must have a plain host or host:port, without "
                "credentials or wildcards"
            )
        if match.group(1) and not 1 <= int(match.group(1)) <= _MAX_PORT:
            raise ValueError(
                f"NZ_OPENBANK_MCP_PUBLIC_BASE_URL port must be 1 to {_MAX_PORT}: {match.group(1)}"
            )
        if parsed.query:
            raise ValueError("NZ_OPENBANK_MCP_PUBLIC_BASE_URL must not include a query string")
        if parsed.fragment:
            raise ValueError("NZ_OPENBANK_MCP_PUBLIC_BASE_URL must not include a fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _require_oauth_fields(self) -> Self:
        """Reject OAuth startup without Google credentials and an allowlist."""
        if not self.google_client_id:
            raise ValueError("NZ_OPENBANK_MCP_GOOGLE_CLIENT_ID is required for HTTP oauth mode")
        if not self.google_client_secret.get_secret_value().strip():
            raise ValueError("NZ_OPENBANK_MCP_GOOGLE_CLIENT_SECRET is required for HTTP oauth mode")
        if not self.public_base_url:
            raise ValueError("NZ_OPENBANK_MCP_PUBLIC_BASE_URL is required for HTTP oauth mode")
        for email in self.allowed_user_set:
            if "@" not in email or email.startswith("@") or email.endswith("@"):
                raise ValueError("NZ_OPENBANK_MCP_ALLOWED_USERS must list email addresses")
        for domain in self.allowed_domain_set:
            if not domain or "@" in domain or "/" in domain:
                raise ValueError("NZ_OPENBANK_MCP_ALLOWED_DOMAINS must list bare domains")
        if not self.allowed_user_set and not self.allowed_domain_set:
            raise ValueError(
                "NZ_OPENBANK_MCP_ALLOWED_USERS or NZ_OPENBANK_MCP_ALLOWED_DOMAINS "
                "is required for HTTP oauth mode"
            )
        signing_key = self.jwt_signing_key.get_secret_value().strip()
        _check_key("NZ_OPENBANK_MCP_JWT_SIGNING_KEY", signing_key)
        self._check_state_encryption_keys(signing_key)
        if not self.state_dir or not Path(self.state_dir).is_absolute():
            raise ValueError(
                "NZ_OPENBANK_MCP_STATE_DIR must be an absolute path for HTTP oauth mode"
            )
        if not self.allowed_redirect_uri_list:
            raise ValueError("NZ_OPENBANK_MCP_ALLOWED_REDIRECT_URIS must not be empty")
        for pattern in self.allowed_redirect_uri_list:
            _validate_redirect_pattern(pattern)
        return self

    def _check_state_encryption_keys(self, signing_key: str) -> None:
        current = self.state_encryption_key.get_secret_value().strip()
        previous = self.state_encryption_key_previous.get_secret_value().strip()
        if not current:
            raise ValueError(
                "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY is required for HTTP oauth mode. "
                f"{KEYGEN_HINT} To keep existing sign-ins when upgrading, also set "
                "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS to the current "
                "NZ_OPENBANK_MCP_JWT_SIGNING_KEY; see Upgrading in CHANGELOG.md."
            )
        _check_key("NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY", current)
        if current == signing_key:
            raise ValueError(
                "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY must differ from "
                f"NZ_OPENBANK_MCP_JWT_SIGNING_KEY. {KEYGEN_HINT}"
            )
        if previous:
            _check_key("NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS", previous)
            if previous == current:
                raise ValueError(
                    "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY_PREVIOUS must differ from "
                    "NZ_OPENBANK_MCP_STATE_ENCRYPTION_KEY"
                )

    @property
    def state_encryption_keys(self) -> list[str]:
        """State encryption keys, newest first: writes use the first, reads try each."""
        keys = [
            self.state_encryption_key.get_secret_value().strip(),
            self.state_encryption_key_previous.get_secret_value().strip(),
        ]
        return [key for key in keys if key]

    @property
    def allowed_redirect_uri_list(self) -> list[str]:
        """Client redirect URI patterns accepted at dynamic client registration."""
        return [part.strip() for part in self.allowed_redirect_uris.split(",") if part.strip()]

    @property
    def allowed_user_set(self) -> frozenset[str]:
        """Normalized allowed Google account email addresses."""
        return frozenset(_split_csv_lower(self.allowed_users))

    @property
    def allowed_domain_set(self) -> frozenset[str]:
        """Normalized allowed Google account domains."""
        return frozenset(
            _normalise_domain(value) for value in _split_csv_lower(self.allowed_domains)
        )

    @property
    def google_redirect_uri(self) -> str:
        """Google Cloud Console redirect URI for the OAuth proxy callback."""
        return f"{self.public_base_url}/auth/callback"


def _split_csv_lower(value: str) -> tuple[str, ...]:
    """Split comma-separated config into lowercase non-empty entries."""
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


def _low_diversity(secret: str) -> bool:
    return len(set(secret)) < MIN_SECRET_DISTINCT_CHARS


def _check_key(setting: str, key: str) -> None:
    if len(key.encode("utf-8")) < MIN_JWT_SIGNING_KEY_BYTES:
        raise ValueError(
            f"{setting} of at least {MIN_JWT_SIGNING_KEY_BYTES} "
            "bytes is required for HTTP oauth mode"
        )
    if _low_diversity(key):
        raise ValueError(f"{setting} looks low-entropy. {KEYGEN_HINT}")


def _validate_redirect_pattern(pattern: str) -> None:
    """Allow https patterns, or plain http only on a loopback host."""
    parsed = urlsplit(pattern)
    netloc = parsed.netloc
    if netloc.startswith("["):
        host = netloc[1 : netloc.find("]")].lower()
    else:
        host = netloc.rsplit(":", 1)[0].lower()
    if "@" in netloc or not host or parsed.query or parsed.fragment:
        raise ValueError(
            f"NZ_OPENBANK_MCP_ALLOWED_REDIRECT_URIS entry is not a plain URL: {pattern}"
        )
    if "*" in host:
        raise ValueError(
            f"NZ_OPENBANK_MCP_ALLOWED_REDIRECT_URIS entry must not wildcard the host: {pattern}"
        )
    if parsed.scheme == "https":
        # FastMCP treats an empty or "/" pattern path as "any path on this host",
        # and its fnmatch "*" crosses "/", so https entries must be exact paths.
        if parsed.path in ("", "/"):
            raise ValueError(
                f"NZ_OPENBANK_MCP_ALLOWED_REDIRECT_URIS entry must include a path: {pattern}"
            )
        if "*" in parsed.path:
            raise ValueError(
                f"NZ_OPENBANK_MCP_ALLOWED_REDIRECT_URIS entry must not wildcard the path: {pattern}"
            )
        return
    if parsed.scheme == "http" and host in _LOOPBACK_HOSTS:
        return
    raise ValueError(
        f"NZ_OPENBANK_MCP_ALLOWED_REDIRECT_URIS entry must be https or http loopback: {pattern}"
    )


def _normalise_domain(value: str) -> str:
    """Normalize email-domain allowlist entries."""
    return value.removeprefix("@")
