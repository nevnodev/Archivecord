"""Settings read from the environment, or from a settings file named on the command line."""
import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass
class Config:
    discord_token: str
    google_client_id: str
    google_client_secret: str
    settings_key: str
    approved_servers: set
    state_dir: Path


def read_env_file(path):
    # utf-8-sig: Notepad may add a byte order mark at the start of the file.
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            os.environ.setdefault(name.strip(), value.strip().strip('"'))


def load():
    names = ("DISCORD_TOKEN", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "SETTINGS_KEY", "APPROVED_SERVERS")
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise ConfigError("These settings are missing: " + ", ".join(missing))
    try:
        approved = {int(x) for x in os.environ["APPROVED_SERVERS"].replace(",", " ").split()}
    except ValueError:
        raise ConfigError("APPROVED_SERVERS must be server ID numbers separated by commas.") from None
    state = os.environ.get("STATE_DIRECTORY") or os.environ.get("STATE_DIR") or "state"
    return Config(*(os.environ[n] for n in names[:4]), approved, Path(state))
