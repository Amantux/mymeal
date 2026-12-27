"""The single configuration contract for myMeal.

Every setting the application understands is declared exactly once, in
``FIELDS`` below. Nothing else in the codebase may read ``os.environ`` for a
``MYMEAL_`` value — the inventory, the docs, the ``config_check`` CLI and the
CI documentation test all derive from this one table, so they cannot drift
apart the way scattered ``os.environ.get`` calls did.

Precedence (highest wins)
-------------------------
1. **Explicit overrides** passed to ``load_settings(overrides=...)`` — used by
   ``create_app(SomeConfig)`` and by tests, which must be able to build several
   differently-configured apps in one process.
2. **Home Assistant add-on options** (``/data/options.json``), when present.
3. **Environment variables**.
4. **Declared defaults** in ``FIELDS``.

Why HA options outrank the environment — this is the one non-obvious choice.
Inside the add-on, options.json is the *only* surface an operator can edit; the
environment is baked into the image and Supervisor. If the environment won,
toggling "disable_auth" in the HA UI would silently do nothing, which is a
worse failure than the reverse. Outside HA the file does not exist, so the
environment is authoritative there. This makes the pre-existing entrypoint
behaviour explicit and testable rather than accidental.

Resolution is a pure function of its inputs: no import-time capture, no
``os.environ`` reads at class-definition time, and no directory creation as a
side effect of importing a module.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Callable

# Settings the operator must never see echoed back, in logs or diagnostics.
SECRET_FIELDS = frozenset({
    "SECRET_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OLLAMA_API_KEY",
    "OLLAMA_SEARCH_KEY", "MEALDB_KEY",
    "MCP_API_TOKEN", "MCP_SERVER_TOKEN", "POSTGRES_PROVISION_TOKEN",
})

PLACEHOLDER_SECRETS = frozenset({
    "change-me-in-production", "change-me", "changeme", "secret", "password",
    "test", "dev", "development", "please-change-me",
})

# Substrings that mark a value as an example rather than a real secret. Exact
# matching is not enough: the shipped compose file said
# "please-change-me-to-a-long-random-string", which is long enough to pass a
# length check and would otherwise have been accepted as a production secret.
PLACEHOLDER_MARKERS = ("change-me", "changeme", "change_me", "example",
                       "placeholder", "your-secret", "yoursecret", "insecure",
                       "replace-me", "notasecret", "not-a-secret")

MIN_SECRET_LENGTH = 32


def _is_placeholder(value: str) -> bool:
    v = value.strip().lower()
    return v in PLACEHOLDER_SECRETS or any(m in v for m in PLACEHOLDER_MARKERS)

REDACTED = "***redacted***"


class ConfigError(Exception):
    """Raised when configuration is invalid. Carries every problem at once.

    Reporting one error per run turns fixing a misconfigured deployment into a
    guessing game, so validation collects all of them before raising.
    """

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("Invalid configuration:\n" + "\n".join(f"  - {e}" for e in errors))


# --------------------------------------------------------------------------
# Parsers. Each raises ValueError with a message naming the accepted values —
# silently coercing an unknown value to a default is how a production system
# ends up with auth disabled because someone wrote "MYMEAL_DISABLE_AUTH=True ".
# --------------------------------------------------------------------------

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_bool(raw: str) -> bool:
    v = str(raw).strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise ValueError(
        f"expected a boolean, got {raw!r}. Accepted: "
        f"{', '.join(sorted(_TRUE))} (true) / {', '.join(sorted(_FALSE))} (false)"
    )


def int_between(low: int, high: int) -> Callable[[str], int]:
    def parse(raw: str) -> int:
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            raise ValueError(f"expected an integer, got {raw!r}")
        if not (low <= value <= high):
            raise ValueError(f"expected an integer between {low} and {high}, got {value}")
        return value
    return parse


def float_between(low: float, high: float) -> Callable[[str], float]:
    def parse_float(raw: str) -> float:
        try:
            value = float(str(raw).strip())
        except (TypeError, ValueError):
            raise ValueError(f"expected a number, got {raw!r}")
        if not (low <= value <= high):
            raise ValueError(f"expected a number between {low} and {high}, got {value}")
        return value
    return parse_float


def one_of(*allowed: str) -> Callable[[str], str]:
    def parse(raw: str) -> str:
        v = str(raw).strip()
        if v not in allowed:
            shown = ", ".join(repr(a) if a else "'' (disabled)" for a in allowed)
            raise ValueError(f"expected one of {shown}, got {v!r}")
        return v
    return parse


def http_url(raw: str) -> str:
    v = str(raw).strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+", v):
        raise ValueError(f"expected an http(s) URL, got {raw!r}")
    return v


def csv_list(raw: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in str(raw).split(",") if p.strip())


def normalize_db_url(url: str) -> str:
    """Validate a database URL's scheme+driver and normalize it.

    myMeal supports exactly two backends: SQLite and PostgreSQL via psycopg (v3,
    the installed driver). A bare ``postgresql://`` defaults to psycopg2 (NOT
    installed) and would crash with a cryptic ImportError at first query, so we
    normalize it to ``postgresql+psycopg://``. Any other scheme or Postgres
    driver raises ValueError — fail fast with a clear message rather than a
    confusing runtime error. Applied at the point of use, so it guards the env
    ``DATABASE_URL`` and the shared-Postgres DSN alike.
    """
    scheme = url.split("://", 1)[0].lower()
    base, _, driver = scheme.partition("+")
    if base == "sqlite":
        return url
    if base == "postgresql":
        if not driver:
            return "postgresql+psycopg" + url[len("postgresql"):]  # normalize
        if driver != "psycopg":
            raise ValueError(
                f"unsupported Postgres driver '+{driver}'. myMeal ships psycopg "
                "(v3); use postgresql+psycopg://…"
            )
        return url
    raise ValueError(
        f"unsupported database scheme {scheme!r}. Only sqlite:// and "
        "postgresql+psycopg:// are supported."
    )


PROVISIONED_DSN_FILENAME = ".database_url"


def provisioned_dsn_path(data_dir: str) -> str:
    return os.path.join(data_dir, PROVISIONED_DSN_FILENAME)


def read_provisioned_dsn(data_dir: str) -> str | None:
    """The DSN pg_provision persisted, or None if there isn't one.

    Absent/unreadable is NOT an error: it simply means "not provisioned yet",
    so callers fall back to SQLite. One reader shared by ``sqlalchemy_uri`` and
    startup validation, so the two can never disagree about what is on disk.
    """
    try:
        with open(provisioned_dsn_path(data_dir)) as fh:
            return fh.read().strip() or None
    except OSError:
        return None


def provisioned_dsn_error(data_dir: str, exc: Exception) -> str:
    """The one message for an unloadable provisioned DSN.

    Names the file, never the DSN (it embeds a password), and says how to
    recover: the entrypoint re-provisions when the file is missing, so deleting
    it is the fix rather than an act of desperation.
    """
    return (
        f"the provisioned database DSN in {provisioned_dsn_path(data_dir)}: {exc} "
        "Delete that file to re-provision on the next start."
    )


def as_str(raw: str) -> str:
    return str(raw)


@dataclass(frozen=True)
class Field:
    name: str                      # without the MYMEAL_ prefix
    parse: Callable[[str], Any]
    default: Any
    doc: str
    secret: bool = False
    ha_option: str | None = None   # matching key in options.json
    restart_required: bool = True
    supports_file: bool = False    # honours MYMEAL_<NAME>_FILE (Docker secrets)

    @property
    def env_var(self) -> str:
        return f"MYMEAL_{self.name}"


# --------------------------------------------------------------------------
# THE INVENTORY. Adding a setting anywhere else is a bug that CI will catch.
# --------------------------------------------------------------------------
FIELDS: tuple[Field, ...] = (
    # --- storage ---
    Field("DATA_DIR", as_str, "./data",
          "Directory for the SQLite database and uploaded images."),
    Field("DATABASE_URL", as_str, "",
          "Full SQLAlchemy URL. Blank = SQLite inside DATA_DIR. Postgres is "
          "supported: postgresql+psycopg://user:pass@host:5432/dbname.",
          secret=True, ha_option="database_url", supports_file=True),
    Field("USE_SHARED_POSTGRES", parse_bool, False,
          "Home Assistant only: discover the Shared PostgreSQL add-on and use a "
          "database it provisions for myMeal. Ignored when DATABASE_URL is set.",
          ha_option="use_shared_postgres"),
    Field("POSTGRES_PROVISION_TOKEN", as_str, "",
          "Token for the Shared PostgreSQL add-on's provisioning API. Leave blank "
          "to auto-obtain it via discovery; set it to the add-on's token if "
          "discovery can't supply it.",
          secret=True, ha_option="postgres_provision_token"),

    # --- security ---
    Field("SECRET_KEY", as_str, "",
          "JWT signing key. Blank = generated once and persisted in DATA_DIR.",
          secret=True, supports_file=True),
    Field("JWT_HOURS", int_between(1, 24 * 365), 168,
          "How long an issued token stays valid, in hours."),
    Field("DISABLE_AUTH", parse_bool, False,
          "Bind every request to a single local user. ONLY safe behind an "
          "authenticating proxy such as Home Assistant ingress.",
          ha_option="disable_auth"),
    Field("RATELIMIT_ENABLED", parse_bool, True,
          "Enable request rate limiting on sensitive endpoints (login, registration, AI chat and recipe import). Disabled automatically under tests. Behind HA ingress the limit is per-household."),
    Field("ALLOW_REGISTRATION", parse_bool, True,
          "Allow anyone who can reach the app to create an account.",
          ha_option="allow_registration"),

    # --- network / proxy ---
    Field("PORT", int_between(1, 65535), 7850, "HTTP port for the app."),
    Field("CORS_ORIGINS", csv_list, (),
          "Comma-separated origins allowed to make credentialed cross-origin "
          "requests. Empty = same-origin only (correct for normal deployments)."),
    Field("TRUSTED_PROXY_COUNT", int_between(0, 10), 0,
          "How many reverse proxies sit in front. 0 = do not trust "
          "X-Forwarded-* headers at all."),

    # --- AI ---
    Field("AI_PROVIDER", one_of("", "claude", "ollama", "ollama_cloud", "openai"), "",
          "Which AI backend to use. Blank disables AI features cleanly.",
          ha_option="ai_provider"),
    Field("ANTHROPIC_API_KEY", as_str, "", "API key for the claude provider.",
          secret=True, supports_file=True, ha_option="anthropic_api_key"),
    Field("CLAUDE_MODEL", as_str, "claude-opus-4-8", "Model for the claude provider.",
          ha_option="claude_model"),
    Field("OPENAI_API_KEY", as_str, "", "API key for the openai provider.",
          secret=True, supports_file=True, ha_option="openai_api_key"),
    Field("OPENAI_MODEL", as_str, "",
          "Model for the openai provider. Blank = gpt-6-luna at OpenAI, gpt-4o-mini at "
          "another OPENAI_BASE_URL.",
          ha_option="openai_model"),
    Field("OPENAI_BASE_URL", as_str, "",
          "Override the OpenAI API base URL (for compatible gateways / local SLM "
          "servers such as LM Studio, vLLM, llama.cpp).",
          ha_option="openai_base_url"),
    Field("OLLAMA_HOST", http_url, "http://localhost:11434",
          "Base URL of the Ollama server. A local server needs no key; set "
          "OLLAMA_API_KEY for Ollama Cloud or a secured/proxied instance.",
          ha_option="ollama_host"),
    Field("OLLAMA_MODEL", as_str, "llama3.1", "Model for the ollama provider.",
          ha_option="ollama_model"),
    Field("OLLAMA_API_KEY", as_str, "",
          "Optional bearer token for the ollama provider (Ollama Cloud or a "
          "secured instance). Blank for a plain local server.",
          secret=True, supports_file=True, ha_option="ollama_api_key"),
    Field("OLLAMA_SEARCH_KEY", as_str, "",
          "Ollama API key (ollama.com) for the hosted web search — used to import "
          "a recipe by name. Blank falls back to OLLAMA_API_KEY.",
          secret=True, supports_file=True, ha_option="ollama_search_key"),
    Field("MEALDB_KEY", as_str, "",
          "TheMealDB API key for import-by-name. Blank uses the public test key "
          "(fine for home use); a supporter key from themealdb.com removes its "
          "limits.",
          secret=True, supports_file=True, ha_option="mealdb_key"),
    Field("AI_TIMEOUT_SECONDS", int_between(1, 600), 60,
          "Per-request timeout for AI provider calls.",
          ha_option="ai_timeout_seconds"),
    Field("AI_CONFIDENCE_THRESHOLD", float_between(0.0, 1.0), 0.8,
          "Auto-tagging: a proposed tag at/above this model-reported confidence "
          "(and matching an existing tag) is applied automatically; below it, or a "
          "new tag, goes to the review queue."),

    # --- Edibl (sibling food-inventory app) ---
    Field("EDIBL_URL", as_str, "",
          "Base URL of a companion Edibl instance (e.g. http://edibl:7746). "
          "Blank disables the integration. When set, myMeal can pull real stock "
          "and push meal-plan ingredients. Can also be set in the UI (remembered).",
          ha_option="edibl_url"),
    Field("EDIBL_API_TOKEN", as_str, "",
          "API token myMeal presents to Edibl (Edibl tokens API). Sent as a "
          "Bearer token. Not needed when Edibl runs behind HA ingress with auth "
          "disabled.", secret=True, supports_file=True, ha_option="edibl_token"),

    # --- foodcore (shared food reference data) ---
    Field("FOODCORE_DATASET", as_str, "",
          "Path to your OWN foodcore reference dataset, overriding the one "
          "myMeal ships. Blank — the default — uses the bundled USDA SR Legacy "
          "release (7,793 foods), which is expanded into DATA_DIR on first use "
          "and needs no setup. Build your own with 'python3 -m foodcore.cli "
          "build-usda' to use a different release, or add Foundation Foods. "
          "Nothing is ever downloaded at runtime.",
          ha_option="foodcore_dataset"),
    Field("FOODCORE_ENABLED", parse_bool, True,
          "Use reference food data for volume-to-weight conversions. Turn off "
          "to ignore both the bundled dataset and any you configured, falling "
          "back to myMeal's built-in density table — which covers the common "
          "baking staples but not much else.",
          ha_option="enable_foodcore"),

    # --- MCP ---
    Field("MCP_ENABLED", parse_bool, True,
          "Run the MCP server so Home Assistant Assist can use myMeal as a tool.",
          ha_option="enable_mcp"),
    Field("MCP_HOST", as_str, "0.0.0.0", "Bind address for the MCP server."),
    Field("MCP_PORT", int_between(1, 65535), 7851, "Port for the MCP server (SSE)."),
    Field("MCP_API", as_str, "",
          "Backend API URL the MCP server calls. Blank = derived from PORT."),
    Field("MCP_API_TOKEN", as_str, "",
          "Token the MCP server uses when app auth is enabled.",
          secret=True, supports_file=True),
    Field("MCP_SERVER_TOKEN", as_str, "",
          "Bearer token Home Assistant must present to reach the MCP server. "
          "Blank leaves it unauthenticated (only safe on a trusted network).",
          ha_option="mcp_server_token", secret=True, supports_file=True),
    Field("MCP_EXPOSE_EXTERNAL", parse_bool, False,
          "Reach the MCP server from OUTSIDE Home Assistant. When on, every "
          "request must present a Full- or MCP-scoped API key, and the server "
          "refuses to start until such a key exists — so it is never open. You "
          "must also map port 7851 in the add-on's Network tab.",
          ha_option="mcp_expose_external"),
    Field("MCP_DEBUG_TOOLS", parse_bool, False,
          "Expose read-only debugging tools over MCP (recent logs, error "
          "summary, metrics, diagnostics) so an AI client can investigate a "
          "problem. Off by default. When on, those tools require an API key "
          "with the 'debug' scope — ALWAYS, including on the Home Assistant "
          "network, because logs contain sign-in emails and tracebacks that can "
          "carry a database password. No debug key exists = not served at all.",
          ha_option="mcp_debug_tools"),
    Field("MCP_REQUIRED", parse_bool, False,
          "Treat a dead MCP process as making the whole app UNREADY."),

    # --- serving ---
    Field("WORKERS", int_between(1, 32), 2,
          "Gunicorn worker processes. SQLite is single-writer: more workers "
          "raises write contention, it does not raise write throughput."),
    Field("THREADS", int_between(1, 64), 4, "Gunicorn threads per worker."),
    Field("WORKER_ENABLED", parse_bool, True,
          "Run the in-process background-job worker thread (async AI tooling, e.g. "
          "bulk nutrition estimation)."),
    Field("TIMEOUT", int_between(5, 3600), 120, "Gunicorn worker timeout (seconds)."),
    Field("GRACEFUL_TIMEOUT", int_between(1, 3600), 30,
          "Seconds to finish in-flight requests on shutdown."),
    Field("MAX_UPLOAD_MB", int_between(1, 1024), 50, "Maximum upload size in MB."),
    Field("HTTP_TIMEOUT_SECONDS", int_between(1, 300), 20,
          "Timeout for outbound HTTP (recipe import)."),
    Field("MAX_IMPORT_BYTES", int_between(1024, 100 * 1024 * 1024), 5 * 1024 * 1024,
          "Maximum bytes read from a page during recipe import."),

    # --- misc ---
    Field("FRONTEND_DIST", as_str, "",
          "Path to the built SPA. Blank = the location baked into the image."),
    Field("LOG_LEVEL", one_of("DEBUG", "INFO", "WARNING", "ERROR"), "INFO",
          "Application log level."),
    Field("SLOW_REQUEST_MS", int_between(0, 600000), 1000,
          "Log a line for any request slower than this many milliseconds. 0 "
          "logs every request, which fills the log on a busy instance — the "
          "gunicorn access log already covers the ordinary case."),
    Field("DEBUG", parse_bool, False,
          "Flask debug mode. NEVER enable in production — it exposes an "
          "interactive debugger that executes arbitrary code."),
)

FIELDS_BY_NAME = {f.name: f for f in FIELDS}


@dataclass(frozen=True)
class Settings:
    """Resolved, validated configuration. Immutable after startup."""

    values: dict[str, Any]
    warnings: tuple[str, ...] = ()
    sources: dict[str, str] = field(default_factory=dict)

    def __getattr__(self, item: str) -> Any:
        try:
            return object.__getattribute__(self, "values")[item]
        except KeyError:
            raise AttributeError(item)

    def __getitem__(self, item: str) -> Any:
        return self.values[item]

    # -- derived -----------------------------------------------------------
    @property
    def data_dir(self) -> str:
        return os.path.abspath(self.values["DATA_DIR"])

    @property
    def images_dir(self) -> str:
        return os.path.join(self.data_dir, "images")

    @property
    def videos_dir(self) -> str:
        """Uploaded how-to videos. A sibling of images/ rather than a mix, so
        the two can be reasoned about (and sized) separately — video is orders
        of magnitude larger than a recipe photo."""
        return os.path.join(self.data_dir, "videos")

    @property
    def sqlalchemy_uri(self) -> str:
        # Explicit URL always wins. Stripped first: a whitespace-only value is
        # "unset", not a URL whose scheme happens to be blank.
        explicit = (self.values["DATABASE_URL"] or "").strip()
        if explicit:
            # Wrapped: an unusable database URL is a configuration failure, so
            # callers see ConfigError whether the refusal came from startup
            # validation or from here. normalize_db_url names only the
            # scheme/driver, never the URL, so no credential is echoed.
            try:
                return normalize_db_url(explicit)
            except ValueError as exc:
                raise ConfigError([f"MYMEAL_DATABASE_URL: {exc}"]) from None
        # Shared PostgreSQL: the entrypoint's provisioning step (pg_provision)
        # writes the discovered DSN here; read it rather than routing a runtime
        # value through the env/options precedence chain. Absent = not
        # provisioned yet, so fall through to the SQLite default.
        if self.values["USE_SHARED_POSTGRES"]:
            url = read_provisioned_dsn(self.data_dir)
            if url:
                try:
                    return normalize_db_url(url)
                except ValueError as exc:
                    raise ConfigError([provisioned_dsn_error(self.data_dir, exc)]) from None
        return f"sqlite:///{os.path.join(self.data_dir, 'mymeal.db')}"

    @property
    def mcp_api(self) -> str:
        return self.values["MCP_API"] or f"http://127.0.0.1:{self.values['PORT']}/api/v1"

    @property
    def ai_enabled(self) -> bool:
        return bool(self.values["AI_PROVIDER"])

    @property
    def edibl_enabled(self) -> bool:
        return bool(self.values["EDIBL_URL"])

    def redacted(self) -> dict[str, Any]:
        """Effective settings with every secret replaced. Safe to print/log."""
        out: dict[str, Any] = {}
        for f in FIELDS:
            value = self.values[f.name]
            if f.secret and value:
                value = REDACTED
            elif isinstance(value, tuple):
                value = list(value)
            out[f.name] = value
        return out


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------

def load_ha_options(path: str = "/data/options.json") -> dict[str, Any]:
    """Read Home Assistant add-on options. Parsed ONCE, here, and nowhere else.

    A malformed file is reported rather than swallowed: an add-on that silently
    ignores its own options is indistinguishable from one that is broken.
    """
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError([f"{path} could not be read as JSON: {exc}"])
    if not isinstance(data, dict):
        raise ConfigError([f"{path} must contain a JSON object, got {type(data).__name__}"])
    return data


def _read_secret_file(path: str, name: str, errors: list[str]) -> str | None:
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError as exc:
        errors.append(f"{name}: cannot read secret file {path!r}: {exc}")
        return None


def load_settings(
    env: dict[str, str] | None = None,
    overrides: dict[str, Any] | None = None,
    ha_options: dict[str, Any] | None = None,
    ha_options_path: str = "/data/options.json",
    strict_secret: bool | None = None,
) -> Settings:
    """Resolve settings from all sources. Pure: no I/O beyond reading inputs.

    Raises ConfigError listing EVERY problem found, so a misconfigured deploy
    is fixed in one pass rather than one error at a time.
    """
    env = os.environ if env is None else env
    overrides = overrides or {}
    if ha_options is None:
        ha_options = load_ha_options(ha_options_path)
    in_ha = bool(ha_options)

    errors: list[str] = []
    warnings: list[str] = []
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}

    for f in FIELDS:
        raw: Any = None
        source = "default"

        # 4. defaults  <  3. environment  <  2. HA options  <  1. overrides
        if f.supports_file and env.get(f.env_var + "_FILE"):
            content = _read_secret_file(env[f.env_var + "_FILE"], f.env_var, errors)
            if content is not None:
                raw, source = content, "file"
        if raw is None and f.env_var in env and env[f.env_var] != "":
            raw, source = env[f.env_var], "env"
        if f.ha_option and f.ha_option in ha_options:
            ha_raw = ha_options[f.ha_option]
            # An empty string in options.json means "not set" (the HA UI writes
            # "" for a cleared optional field), so it must not beat a default.
            if ha_raw != "" or f.default == "":
                raw, source = ha_raw, "ha_option"
        if f.name in overrides:
            raw, source = overrides[f.name], "override"

        if raw is None:
            values[f.name] = f.default
            sources[f.name] = "default"
            continue

        # Overrides may pass already-typed values (a test passing DEBUG=True).
        if source == "override" and not isinstance(raw, str):
            values[f.name] = raw
            sources[f.name] = source
            continue
        # options.json is typed JSON: a real bool stays a bool.
        if source == "ha_option" and isinstance(raw, bool) and f.parse is parse_bool:
            values[f.name] = raw
            sources[f.name] = source
            continue

        try:
            values[f.name] = f.parse(raw)
            sources[f.name] = source
        except ValueError as exc:
            shown = REDACTED if f.secret else repr(raw)
            errors.append(f"{f.env_var} (from {source}, value {shown}): {exc}")
            values[f.name] = f.default
            sources[f.name] = "default"

    if errors:
        raise ConfigError(errors)

    _validate_semantics(values, sources, in_ha, errors, warnings, strict_secret)
    if errors:
        raise ConfigError(errors)

    return Settings(values=values, warnings=tuple(warnings), sources=sources)


def _validate_semantics(values, sources, in_ha, errors, warnings, strict_secret) -> None:
    """Cross-field rules. This is where unsafe COMBINATIONS are caught.

    Individually valid settings can combine into an unambiguously unsafe
    deployment; those fail closed. Suspicious-but-legitimate ones warn.
    """
    # --- the signing secret ---
    secret = values["SECRET_KEY"]
    # Default to strict whenever we are not obviously a throwaway/test app.
    strict = (not in_ha) if strict_secret is None else strict_secret
    if secret:
        if _is_placeholder(secret):
            errors.append(
                "MYMEAL_SECRET_KEY is a known placeholder value. Generate one with: "
                "python3 -c 'import secrets;print(secrets.token_urlsafe(32))'"
            )
        elif len(secret) < MIN_SECRET_LENGTH and strict and not values["DISABLE_AUTH"]:
            errors.append(
                f"MYMEAL_SECRET_KEY is only {len(secret)} characters; at least "
                f"{MIN_SECRET_LENGTH} are required when authentication is enabled."
            )

    # --- auth mode ---
    if values["DISABLE_AUTH"]:
        if values["ALLOW_REGISTRATION"]:
            warnings.append(
                "DISABLE_AUTH is on, so ALLOW_REGISTRATION has no effect "
                "(every request is already the same local user)."
            )
        if not in_ha and values["TRUSTED_PROXY_COUNT"] == 0:
            warnings.append(
                "DISABLE_AUTH is on outside Home Assistant with TRUSTED_PROXY_COUNT=0. "
                "Every request will be treated as an authenticated local user. This is "
                "only safe if something in front of myMeal authenticates callers — set "
                "MYMEAL_TRUSTED_PROXY_COUNT to confirm a proxy is present."
            )
        if values["CORS_ORIGINS"]:
            errors.append(
                "DISABLE_AUTH=true together with MYMEAL_CORS_ORIGINS is unsafe: it lets "
                "another website drive this API as the local user. Remove CORS_ORIGINS "
                "or enable authentication."
            )

    # --- debug ---
    if values["DEBUG"]:
        if in_ha:
            errors.append("MYMEAL_DEBUG cannot be enabled in the Home Assistant add-on.")
        else:
            warnings.append(
                "MYMEAL_DEBUG is on. The Werkzeug debugger executes arbitrary code — "
                "never expose this to an untrusted network."
            )

    # --- CORS ---
    if "*" in values["CORS_ORIGINS"]:
        errors.append(
            "MYMEAL_CORS_ORIGINS may not contain '*': credentialed requests from any "
            "origin would be permitted. List explicit origins instead."
        )
    for origin in values["CORS_ORIGINS"]:
        if not re.match(r"^https?://", origin):
            errors.append(f"MYMEAL_CORS_ORIGINS entry {origin!r} must start with http:// or https://")

    # --- AI provider coherence ---
    provider = values["AI_PROVIDER"]
    if provider == "claude" and not values["ANTHROPIC_API_KEY"]:
        warnings.append(
            "AI_PROVIDER=claude but MYMEAL_ANTHROPIC_API_KEY is not set. AI features "
            "will report as unavailable; the rest of the app is unaffected."
        )
    if provider == "openai" and not values["OPENAI_API_KEY"]:
        warnings.append(
            "AI_PROVIDER=openai but MYMEAL_OPENAI_API_KEY is not set. AI features "
            "will report as unavailable; the rest of the app is unaffected."
        )
    if provider == "ollama_cloud" and not values["OLLAMA_API_KEY"]:
        warnings.append(
            "AI_PROVIDER=ollama_cloud but MYMEAL_OLLAMA_API_KEY is not set. Ollama "
            "Cloud requires an API key; AI features will report as unavailable "
            "until one is configured (env or the Settings UI)."
        )

    # --- serving ---
    uri = (values["DATABASE_URL"] or "").strip()
    is_sqlite = (not uri) or uri.startswith("sqlite")
    if is_sqlite and values["WORKERS"] > 4:
        warnings.append(
            f"WORKERS={values['WORKERS']} with SQLite. SQLite serialises writes, so "
            "extra workers add lock contention rather than write throughput. "
            "Prefer raising THREADS."
        )
    if uri:
        try:
            normalize_db_url(uri)
        except ValueError as exc:
            errors.append(f"MYMEAL_DATABASE_URL: {exc}")
    elif values["USE_SHARED_POSTGRES"]:
        # The provisioned DSN is a config source like any other, so it is
        # validated HERE too and not only at the point of use — otherwise a DSN
        # written by an older/foreign provisioner surfaces as a bare ValueError
        # traceback from create_app instead of a named, collected ConfigError.
        # Absent file = not provisioned yet, which is normal, not an error.
        dsn = read_provisioned_dsn(os.path.abspath(values["DATA_DIR"]))
        if dsn:
            try:
                normalize_db_url(dsn)
            except ValueError as exc:
                errors.append(
                    provisioned_dsn_error(os.path.abspath(values["DATA_DIR"]), exc))

    edibl_url = values["EDIBL_URL"]
    if edibl_url and not re.match(r"^https?://", edibl_url):
        errors.append(
            f"MYMEAL_EDIBL_URL must start with http:// or https://, got {edibl_url!r}"
        )
    if values["EDIBL_API_TOKEN"] and not edibl_url:
        warnings.append(
            "MYMEAL_EDIBL_API_TOKEN is set but MYMEAL_EDIBL_URL is not, so the "
            "Edibl integration is inactive."
        )

    # A missing reference dataset is a WARNING, never fatal. It is an
    # enrichment layer: myMeal converts volumes from its built-in densities
    # without it, so refusing to start over a path typo (or a dataset the
    # operator has not built yet) would take the app down for a feature that
    # was off by default yesterday.
    foodcore_dataset = (values["FOODCORE_DATASET"] or "").strip()
    if foodcore_dataset and not os.path.isfile(foodcore_dataset):
        warnings.append(
            f"MYMEAL_FOODCORE_DATASET points at {foodcore_dataset!r}, which is not "
            "a file. myMeal will use its built-in density table. Build one with: "
            "python3 -m foodcore.cli build-usda --fdc-dir <FoodData_Central_csv> "
            f"--out {foodcore_dataset!r} --dataset-version '<release>' "
            "--retrieved <YYYY-MM-DD>"
        )
    elif foodcore_dataset and not os.access(foodcore_dataset, os.R_OK):
        # Existence is not enough: a dataset copied in as root through /share is
        # unreadable to the app user, and the only place an operator will see
        # that said so is here. Later it is one lazy log line in a render path.
        warnings.append(
            f"MYMEAL_FOODCORE_DATASET at {foodcore_dataset!r} exists but is not "
            "readable by the app user. myMeal will use its built-in density "
            "table. Check the file's ownership and mode."
        )
    if foodcore_dataset and not values["FOODCORE_ENABLED"]:
        warnings.append(
            "MYMEAL_FOODCORE_DATASET is set but MYMEAL_FOODCORE_ENABLED is off, so "
            "the reference dataset is ignored and the built-in densities are used."
        )

    if values["MCP_ENABLED"] and values["MCP_PORT"] == values["PORT"]:
        errors.append(
            f"MYMEAL_MCP_PORT and MYMEAL_PORT are both {values['PORT']}; "
            "the MCP server and the web app cannot share a port."
        )


# --------------------------------------------------------------------------
# Secret persistence
# --------------------------------------------------------------------------

def ensure_secret_key(settings_values: dict[str, Any], data_dir: str) -> tuple[str, bool]:
    """Return (secret, was_generated), persisting a generated one.

    A signing key regenerated on every restart logs every user out and voids
    every issued API token — a silent, confusing failure. If the operator does
    not supply one we generate it ONCE and persist it beside the database, so
    restarts are non-events.
    """
    if settings_values.get("SECRET_KEY"):
        return settings_values["SECRET_KEY"], False

    path = os.path.join(data_dir, ".secret_key")
    if os.path.isfile(path):
        with open(path) as fh:
            existing = fh.read().strip()
        if existing:
            return existing, False

    generated = secrets.token_urlsafe(48)
    os.makedirs(data_dir, exist_ok=True)
    # os.open with the mode, not open()+chmod: the latter creates the file
    # umask-permissioned and is briefly world-readable before the chmod lands.
    # Matches pg_provision.py and integration_token.py, which already do it
    # right — the signing key is the one secret that most needs it.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(generated)
    return generated, True
