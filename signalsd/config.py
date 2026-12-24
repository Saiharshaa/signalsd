"""All settings come from the environment (systemd EnvironmentFile on Linux, shell on a dev box)."""

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: Path = Path(".env")) -> None:
    """Load ./.env KEY=VALUE lines (real env vars win). Dev boxes only; systemd uses EnvironmentFile."""
    if path.is_file():
        for line in path.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and not line.lstrip().startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


@dataclass(frozen=True)
class Config:
    db: Path
    sec_user_agent: str
    model: str
    telegram_token: str
    telegram_chat: str
    alert_min_materiality: int

    @classmethod
    def load(cls) -> "Config":
        ua = os.environ.get("SEC_USER_AGENT", "")
        return cls(
            db=Path(os.environ.get("SIGNALSD_DB", "data/signalsd.db")),
            sec_user_agent=ua,
            model=os.environ.get("SIGNALSD_MODEL", "claude-haiku-5-5"),
            telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat=os.environ.get("TELEGRAM_CHAT_ID", ""),
            alert_min_materiality=int(os.environ.get("SIGNALSD_ALERT_MIN", "4")),
        )

    def require_sec(self) -> None:
        # SEC fair-access policy: automated clients must identify themselves ("Name contact@example.com").
        # "you@example.com" is the placeholder in the README and install.sh; it must not reach the SEC.
        if "@" not in self.sec_user_agent or "example.com" in self.sec_user_agent.lower():
            raise SystemExit("set SEC_USER_AGENT to 'Your Name you@example.com' (SEC requires a contact)")
