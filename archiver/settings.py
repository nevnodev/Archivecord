"""The only thing the bot keeps on disk: one encrypted file of per-server settings."""
import json
import os

from cryptography.fernet import Fernet, InvalidToken


class SettingsError(Exception):
    pass


class Settings:
    def __init__(self, directory, key):
        self.path = directory / "settings.enc"
        try:
            self.fernet = Fernet(key)
        except ValueError:
            raise SettingsError("SETTINGS_KEY is not a valid key. Make one with: python -m archiver.newkey") from None
        self.servers = {}
        directory.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                self.servers = json.loads(self.fernet.decrypt(self.path.read_bytes()))
            except InvalidToken:
                raise SettingsError("The saved settings cannot be opened with this SETTINGS_KEY.") from None

    def get(self, server_id):
        return self.servers.setdefault(str(server_id), {})

    def save(self):
        temp = self.path.with_suffix(".new")
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as f:
            f.write(self.fernet.encrypt(json.dumps(self.servers).encode()))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.path)
