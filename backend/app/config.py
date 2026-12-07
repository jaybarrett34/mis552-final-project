"""Typed settings. Reads the repo-root .env.local (local dev) and the process env (Vercel).

The Settings object is server-only: never return it (or any field of it) from a route.
"""

import re
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]  # repo root (holds .env.local)


def _split(v: str | None) -> list[str]:
    return [s for s in (v or "").replace("\n", ",").replace(" ", ",").split(",") if s]


def _valid_scrypt(h: str) -> bool:
    """scrypt$n$r$p$salt_hex$hash_hex exactly as app.security.passwords writes it (catches $-expansion damage)."""
    f = h.split("$")
    if len(f) != 6 or f[0] != "scrypt" or not all(x.isdigit() for x in f[1:4]):
        return False
    try:
        return len(bytes.fromhex(f[4])) == 16 and len(bytes.fromhex(f[5])) == 32
    except ValueError:
        return False


def parse_team_accounts(raw: str | None) -> tuple[list[tuple[str, str, str]], list[str]]:
    """TEAM_ACCOUNTS → ([(username, scrypt_hash, tier)], [skipped labels]). Tolerates how values get pasted into a
    dashboard: surrounding quotes, newlines/semicolons/spaces between entries, spaces around ':', upper-case names."""
    ok: list[tuple[str, str, str]] = []
    bad: list[str] = []
    raw = re.sub(r"\s*:\s*", ":", raw or "")  # "alex : hash : pro" → "alex:hash:pro" before splitting on spaces
    for chunk in raw.replace("\n", ",").replace(";", ",").replace(" ", ",").split(","):
        e = chunk.strip().strip("'\"`").strip()
        if not e:
            continue
        parts = [p.strip() for p in e.split(":")]
        name = parts[0][:24] if len(parts) > 1 and parts[0] else "(unparseable entry)"  # never log the hash itself
        if len(parts) != 3 or not parts[0]:
            bad.append(f"{name} (needs user:hash:tier)")
        elif parts[2].lower() not in ("free", "pro"):
            bad.append(f"{name} (tier must be free or pro)")
        elif not _valid_scrypt(parts[1]):
            bad.append(f"{name} (hash damaged: copy the whole scrypt$... value again)")
        else:
            ok.append((parts[0].lower(), parts[1], parts[2].lower()))
    return ok, bad


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT / ".env.local", ROOT / "backend" / ".env.local"),
        extra="ignore",
        case_sensitive=False,
    )

    # Runtime
    vercel_env: str = Field("development", alias="VERCEL_ENV")  # development|preview|production
    app_origin: str = "http://localhost:3000"  # public site origin (CORS + Origin checks)
    extra_origins: str = ""  # comma-separated extra allowed origins (e.g. preview URLs)

    # Gemini
    gemini_api_keys: str = ""
    gemini_keys_text: str = ""
    gemini_keys_embed: str = ""
    gemini_keys_live: str = ""
    gemini_key_strategy: str = "round_robin"
    gemini_key_cooldown_s: int = 60
    gemini_model_text: str = "gemini-3.6-flash"
    gemini_model_text_fallback: str = "gemini-3.5-flash,gemini-3.8-flash,gemini-3.5-flash-lite"
    gemini_model_fast: str = "gemini-3.5-flash-lite,gemini-flash-lite-latest"
    gemini_model_embed: str = "gemini-embedding-2"
    gemini_embed_dim: int = 768
    gemini_model_live: str = "gemini-3.8-live"
    gemini_model_live_fallback: str = "gemini-2.5-flash-native-audio-latest"

    # AI provider (see app/ai/llm.py). Voice always uses Gemini Live keys.
    llm_provider: str = "auto"  # auto|claude|gemini|replay
    embed_provider: str = "auto"  # auto|local|gemini
    llm_record: bool = False  # save every live result for cached demo mode
    agent_max_steps: int = 12  # hard cap on every agent loop
    claude_bin: str = "claude"
    claude_model_text: str = "sonnet"
    claude_model_fast: str = "haiku"
    claude_timeout_s: int = 120
    claude_max_concurrency: int = 4
    claude_use_api_key: bool = False  # False: drop ANTHROPIC_API_KEY so runs bill to the signed-in Claude account

    # Run mode: "demo" is set by scripts/demo.py; usage, accounts and tickets made then are tagged demo
    run_mode: str = Field("live", validation_alias=AliasChoices("VFJ_RUN_MODE", "RUN_MODE"))
    job_sources: str = "simplify"  # comma-separated: simplify, synthetic (demo uses synthetic only)

    # Data
    database_url: str = ""
    # Vercel Marketplace (Upstash) injects KV_REST_API_*; a manual Upstash setup uses UPSTASH_REDIS_REST_*.
    upstash_redis_rest_url: str = Field("", validation_alias=AliasChoices("UPSTASH_REDIS_REST_URL", "KV_REST_API_URL"))
    upstash_redis_rest_token: str = Field("", validation_alias=AliasChoices("UPSTASH_REDIS_REST_TOKEN", "KV_REST_API_TOKEN"))

    # Identity
    auth_google_id: str = ""
    auth_google_secret: str = ""
    # Stub "database" of accounts, created on startup: username:password:tier, comma-separated.
    # username:password:tier[:role], role = user|staff (staff sees the admin panel)
    seed_accounts: str = "free:123:free,demo:123:pro,staff:123:pro:staff"
    session_days: int = 30
    guest_days: int = 14

    # Integrations
    resend_api_key: str = ""
    email_from: str = "VFJ <noreply@localhost>"
    sentry_dsn: str = ""
    cron_secret: str = ""
    billing_provider: str = "disabled"  # disabled (checkout always errors) | auto (Stripe when keys set) | stripe | stub
    # Team accounts managed from the Vercel dashboard: "user:scrypt$...:pro,user2:scrypt$...:free".
    # Hashes only (make them with `python -m app.cli team-entry`); created/updated at startup, no HTTP surface.
    team_accounts: str = ""
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_id: str = ""
    stripe_portal_config_id: str = ""

    # Limits
    max_upload_mb: int = 4  # Vercel caps function request bodies at 4.5 MB
    max_jd_words: int = 8000

    @field_validator("gemini_key_strategy")
    @classmethod
    def _strategy(cls, v: str) -> str:
        return v if v in ("round_robin", "failover") else "round_robin"

    @model_validator(mode="after")
    def _guards(self) -> "Settings":
        if self.stripe_secret_key and not self.stripe_secret_key.startswith(("rk_test_", "sk_test_")):
            raise ValueError("Only Stripe TEST keys are allowed (prefer a restricted key, rk_test_...).")
        if not self.is_dev and not self.database_url:
            # Each Vercel instance has its own /tmp, so SQLite there would lose sessions between requests.
            raise ValueError("DATABASE_URL (Postgres/Neon) is required outside local development.")
        return self

    # ── derived ──
    @property
    def sources(self) -> list[str]:
        return _split(self.job_sources) or ["synthetic"]

    @property
    def payments_disabled(self) -> bool:
        return self.billing_provider == "disabled"

    @property
    def stripe_on(self) -> bool:
        if self.billing_provider in ("stub", "disabled"):
            return False
        return bool(self.stripe_secret_key and self.stripe_price_id)

    @property
    def is_prod(self) -> bool:
        return self.vercel_env == "production"

    @property
    def is_dev(self) -> bool:
        return self.vercel_env == "development"

    @property
    def db_url(self) -> str:
        url = self.database_url
        if not url:  # local dev only (validated above)
            return f"sqlite:///{ROOT / 'backend' / 'vfj.db'}"
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        return url

    @property
    def allowed_origins(self) -> list[str]:
        return [self.app_origin.rstrip("/"), *[o.rstrip("/") for o in _split(self.extra_origins)]]

    def models(self, tier: str = "text") -> list[str]:
        """Ordered model chain. tier: text (quality) | fast (cheap per-item steps)."""
        chain = _split(self.gemini_model_text) + _split(self.gemini_model_text_fallback)
        if tier == "fast":
            chain = _split(self.gemini_model_fast) + chain
        return list(dict.fromkeys(chain))

    def managed_usernames(self) -> set[str]:
        """Accounts whose plan/password are managed server-side (shared seeds + team)."""
        names = {x.split(":")[0] for x in self.seed_accounts.split(",") if x.count(":") in (2, 3)}
        return names | {u for u, _, _ in parse_team_accounts(self.team_accounts)[0]}

    def keys_for(self, purpose: str) -> list[str]:
        own = _split(getattr(self, f"gemini_keys_{purpose.lower()}", ""))
        return list(dict.fromkeys(own or _split(self.gemini_api_keys)))


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
