"""Application configuration for ACE.

Runtime configuration is loaded from environment variables and, during
local development, from the project-level .env file.

Secrets must never be hard-coded into application source code.
"""

from functools import lru_cache
from zoneinfo import (
    ZoneInfo,
    ZoneInfoNotFoundError,
)

from pydantic import field_validator
from pydantic_settings import (
    BaseSettings,
    SettingsConfigDict,
)



# The scheduler's workers each hold a database connection while they
# write; the pool is twelve plus eight overflow, and maintenance and the
# loop itself need theirs.
SCHEDULER_MAX_WORKERS = 16


def parse_platform_limits(
    value: str,
) -> dict[str, int]:
    """Read "workday=5,oracle_recruiting=2" into a limit per platform."""

    limits: dict[str, int] = {}

    for part in value.split(","):
        part = part.strip()

        if not part:
            continue

        name, sep, number = part.partition("=")

        name = name.strip().lower()

        if (
            not sep
            or not name
            or not number.strip().isdigit()
            or int(number) < 1
        ):
            raise ValueError(
                (
                    "SCHEDULER_PLATFORM_LIMITS must read like "
                    "workday=5,oracle_recruiting=2."
                )
            )

        limits[name] = int(number)

    return limits


class Settings(BaseSettings):
    """Runtime configuration required by the ACE backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    database_url: str


    # ------------------------------------------------------------------
    # Alert freshness policy
    # ------------------------------------------------------------------
    #
    # ACE persists every discovered job. Freshness controls only whether
    # a newly observed job is worth interrupting the user about.
    #
    # A job that fails freshness remains in the database and remains
    # available to the web application.

    max_alert_posting_age_days: int = 10

    alert_on_unknown_posting_age: bool = False


    # ------------------------------------------------------------------
    # How dates are written for a person to read
    # ------------------------------------------------------------------
    #
    # Instants are stored in UTC and that does not change. This is only
    # for rendering a calendar date server-side, which is a different
    # question: "which day was this, where the user was standing".
    #
    # The web client never had this problem, because it formats from an
    # ISO string in the browser and picks up the reader's own zone. The
    # CSV export did: it wrote UTC directly, so an application marked at
    # 19:43 on a Tuesday in Seattle exported as Wednesday, because UTC
    # had already rolled over. The user saw one date in ACE and a
    # different one in the sheet ACE handed them.

    # Outbound mail for job alerts. ACE deleted its whole email
    # subsystem on 2026-09-06 because the web application was the only
    # surface being watched. This does not restore that: there is no
    # outbox, no delivery worker and no retries. It is one HTTPS call
    # per pull, because the reason changed -- alerts now exist so an
    # application can be started from a phone, away from the laptop.
    #
    # HTTPS rather than SMTP because cloud providers routinely block
    # outbound 25 and 587, which is where self-hosted SMTP dies.
    resend_api_key: str = ""

    # Must be an address on a domain verified with the provider.
    # Resend's onboarding@resend.dev works for testing and can only
    # deliver to the account owner's own address.
    mail_from: str = "ACE <onboarding@resend.dev>"

    # Where alerts go. Blank disables sending entirely.
    alert_email: str = ""

    # How ACE refers to itself in links inside an email. Without this
    # a link would have to be built from a request, and an alert is
    # sent by the scheduler where there is no request to build from.
    public_base_url: str = "http://localhost:3000"

    display_timezone: str = (
        "America/Los_Angeles"
    )

    # ------------------------------------------------------------------
    # Sign-in
    # ------------------------------------------------------------------
    #
    # required: every /api/ route except sign-in itself and /healthz
    # needs the owner's browser session or a paired extension token.
    #
    # disabled: the rollback switch, kept because the first attempt at
    # auth (September 2026) locked the extension out and had to be
    # reverted. It answers only requests from this computer or a
    # private network, never one forwarded from a public address, so
    # switching it on cannot expose a cloud deployment.
    ace_auth: str = "required"

    # First-run account creation in the browser is allowed from this
    # computer or a private network. On a server reached over the
    # internet, set this and type it on the setup page, so nobody who
    # finds the address first can claim the account.
    setup_token: str = ""

    # A browser session lasts this long, then the owner signs in again.
    session_days: int = 30

    # Fail closed when password sign-in cannot deliver its one-time email
    # code. Keep false only for local development without a mail provider.
    require_login_email_code: bool = False

    # Where the Next.js app is served for OAuth redirects and web links.
    web_base_url: str = "http://localhost:3000"

    # Optional owner-only Google OpenID Connect. The owner account must
    # already exist and Google's verified email must match it exactly.
    # The first successful sign-in binds the Google subject to that
    # owner; later sign-ins must present the same subject.
    google_client_id: str = ""

    google_client_secret: str = ""

    google_redirect_uri: str = ""

    # Separate opt-in Gmail read-only authorization. Reuse no sign-in grant.
    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_redirect_uri: str = ""
    # A Fernet key supplied privately by the owner, never committed.
    gmail_token_key: str = ""
    gmail_auto_outcomes_allowed: bool = False
    # A clear rejection matched to exactly one application is recorded
    # without a manual step (owner decision, 2026-10-26). False sends
    # every rejection back to review.
    gmail_auto_rejections: bool = True
    # A parser release must not implicitly authorize rewriting saved mail.
    # Enable only for an owner-approved historical reclassification operation.
    gmail_historical_rechecks_enabled: bool = False
    # Existing ready grants may check new mail while the website is closed.
    # New grants remain paused; the owner can pause/disconnect at any time.
    gmail_background_sync_enabled: bool = True

    # The scheduler's maintenance keeps the lead ledger and host verdicts
    # current.
    lead_ledger_enabled: bool = True
    # A lead whose board reads, is one employer's, and hires US engineers is
    # added at once instead of waiting for an approval no screen offers
    # (owner request, November 12, 2026). A board the catalog already holds,
    # switched off or not, is never touched.
    lead_auto_add_enabled: bool = True
    # False reports a refused host and keeps polling what already polls,
    # so the owner sees the first report before anything stops. New boards
    # and lead checks obey a refusal either way.
    host_policy_enforce: bool = False
    # Once a Pacific day the scheduler scores ACE against the two test lists
    # (REC-01), the only reads of them anywhere. Reports only: it never adds
    # a board or a job.
    recall_check_enabled: bool = True
    # Once a week, after the day's score, the boards FreeHire's public API
    # names for US software postings become leads; the lead check reads each
    # one itself before it adds it (DIS-02, owner, November 22, 2026).
    freehire_harvest_enabled: bool = True
    # ACE's Web Bot Auth key (adapters/web_bot_auth.py, owner, 2026-12-07):
    # the Ed25519 private key's PEM file, mounted read-only and never in Git
    # or .env, and the origin that lists its public half. Both unset: no
    # request is signed and the key list answers "not found".
    web_bot_auth_key_file: str | None = None
    web_bot_auth_agent: str | None = None
    yc_names_enabled: bool = True
    hn_hiring_enabled: bool = True

    # How many boards the scheduler reads at once, and how many of one
    # slow platform's boards may hold a worker together, as
    # "workday=5,oracle_recruiting=2". Workers stay below the database
    # pool of twelve plus eight overflow. Capacity is measured before and
    # after every change to either (OPS-05).
    scheduler_workers: int = 8
    scheduler_platform_limits: str = "workday=3,oracle_recruiting=2"

    # The most Workday requests a minute ACE's one steady pace may climb to,
    # and only while Workday answers (adapters/workday.WorkdayPace). With
    # newest-pages reading every Workday board on its plan needs about 140 a
    # minute (measured 2026-11-18), a fifth of what ACE sent before Workday
    # began refusing it; 120 kept ACE a little short of that.
    scheduler_workday_pace_max: float = 150.0

    # The interactive API docs list every route. Off unless asked for.
    api_docs: bool = False


    @field_validator(
        "max_alert_posting_age_days"
    )
    @classmethod
    def _validate_max_alert_posting_age_days(
        cls,
        value: int,
    ) -> int:
        """Require a strictly positive freshness threshold."""

        if value < 1:
            raise ValueError(
                (
                    "MAX_ALERT_POSTING_AGE_DAYS "
                    "must be at least 1."
                )
            )

        return value


    @field_validator(
        "display_timezone"
    )
    @classmethod
    def _validate_display_timezone(
        cls,
        value: str,
    ) -> str:
        """Require a zone the system can actually resolve.

        Refused at startup rather than at render time. A bad zone name
        would otherwise surface as a stack trace midway through writing
        a spreadsheet, or worse, be silently swallowed and fall back to
        UTC -- which is the bug this setting exists to fix.
        """

        try:
            ZoneInfo(
                value
            )
        except (
            ZoneInfoNotFoundError,
            ValueError,
        ) as error:
            raise ValueError(
                (
                    "DISPLAY_TIMEZONE must be "
                    "an IANA zone name such "
                    "as America/Los_Angeles."
                )
            ) from error

        return value


    @field_validator(
        "scheduler_workers"
    )
    @classmethod
    def _validate_scheduler_workers(
        cls,
        value: int,
    ) -> int:
        """Refuse a worker count the database pool cannot carry."""

        if not 1 <= value <= SCHEDULER_MAX_WORKERS:
            raise ValueError(
                (
                    "SCHEDULER_WORKERS must be between 1 "
                    f"and {SCHEDULER_MAX_WORKERS}."
                )
            )

        return value


    @field_validator(
        "scheduler_workday_pace_max"
    )
    @classmethod
    def _validate_scheduler_workday_pace_max(
        cls,
        value: float,
    ) -> float:
        """A top below the pace's floor of one a minute, or a burst, is a typo."""

        if not 1.0 <= value <= 600.0:
            raise ValueError(
                "SCHEDULER_WORKDAY_PACE_MAX must be between 1 and 600 requests a minute."
            )

        return value


    @field_validator(
        "scheduler_platform_limits"
    )
    @classmethod
    def _validate_scheduler_platform_limits(
        cls,
        value: str,
    ) -> str:
        """Refuse a typo at startup rather than poll without the limit."""

        parse_platform_limits(
            value
        )

        return value


    @property
    def scheduler_platform_limit_map(
        self,
    ) -> dict[str, int]:
        return parse_platform_limits(
            self.scheduler_platform_limits
        )


    @field_validator(
        "ace_auth"
    )
    @classmethod
    def _validate_ace_auth(
        cls,
        value: str,
    ) -> str:
        """Refuse a typo rather than guess which way it was meant."""

        value = value.strip().lower()

        if value not in ("required", "disabled"):
            raise ValueError(
                "ACE_AUTH must be required or disabled."
            )

        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached application-settings instance."""

    return Settings()
