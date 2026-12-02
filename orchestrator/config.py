"""Settings loaded from environment (.env is loaded by the runner, not here)."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str = ""
    messenger: str = "console"  # telegram | console
    tg_bot_token: str = ""
    # Dev's Telegram user id = id of their private chat with the bot; only it can give commands
    tg_chat_id: int = 0
    db_path: str = "data/agency.db"
    dry_run: bool = True
    llm_backend: str = "cli"
    claude_bin: str = "claude"
    repos_file: str = "config/repos.yaml"
    data_dir: str = "data"
    poll_minutes: float = 5

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
            messenger=os.environ.get("MESSENGER", "console").lower(),
            tg_bot_token=os.environ.get("TG_BOT_TOKEN", ""),
            tg_chat_id=int(os.environ.get("TG_CHAT_ID") or 0),
            db_path=os.environ.get("DB_PATH", "data/agency.db"),
            dry_run=os.environ.get("DRY_RUN", "true").lower() == "true",
            llm_backend=os.environ.get("LLM_BACKEND", "cli"),
            claude_bin=os.environ.get("CLAUDE_BIN", "claude"),
            repos_file=os.environ.get("REPOS_FILE", "config/repos.yaml"),
            data_dir=os.environ.get("DATA_DIR", "data"),
            poll_minutes=float(os.environ.get("POLL_MINUTES") or 5),
        )
