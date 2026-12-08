"""Configuration of the bridge.

Values come from environment variables and, for the ones that are not set, from
an optional env-style file in the configuration directory. The Telegram token and
the allowed account id are re-read from disk on every loop and kept in memory only.
"""
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

PREFIX = "ORCA_TELEGRAM_BRIDGE_"
DEFAULT_TOKEN_NAME = "TELEGRAM_BOT_TOKEN"
DEFAULT_LANGUAGE = "en"
LANGUAGES = ("en", "it")
DEFAULT_ORCA = "orca"
DEFAULT_API = "https://api.telegram.org"

CONFIG_FILE = PREFIX + "CONFIG_FILE"
BOT = PREFIX + "BOT"
SECRETS_FILE = PREFIX + "SECRETS_FILE"
TOKEN_NAME = PREFIX + "TOKEN_NAME"
ALLOWED_ID_FILE = PREFIX + "ALLOWED_ID_FILE"
LANGUAGE = PREFIX + "LANGUAGE"
ORCA = PREFIX + "ORCA"
STATE_DIR = PREFIX + "STATE_DIR"
WORKTREE = PREFIX + "WORKTREE"
ORCA_CHAT = PREFIX + "ORCA_CHAT"
API = PREFIX + "API"

# Key that may hold the allowed account id inside the secrets file.
ALLOWED_ID_KEY = PREFIX + "ALLOWED_ID"

SETTINGS = {
    BOT: "bot",
    SECRETS_FILE: "secrets_file",
    TOKEN_NAME: "token_name",
    ALLOWED_ID_FILE: "allowed_id_file",
    LANGUAGE: "language",
    ORCA: "orca",
    STATE_DIR: "state_dir",
    WORKTREE: "worktree",
    ORCA_CHAT: "orca_chat",
    API: "api",
}


class ConfigError(Exception):
    """A value is missing or invalid: the bridge cannot start."""


def _path(value, home):
    """A Path, with `~` resolved against `home` so tests and services agree."""
    text = str(value)
    if text == "~":
        return home
    if text.startswith("~/"):
        return home / text[2:]
    return Path(text).expanduser()


def _trusted_file(percorso):
    """True, False or None: whether the file is ours and closed to other writers, or missing."""
    try:
        info = os.stat(percorso)
    except FileNotFoundError:
        return None
    return info.st_uid == os.getuid() and not info.st_mode & 0o022


def _read_trusted(percorso):
    """The text of the file; "" if it is missing or must not be trusted.

    A read error of another kind propagates: the caller keeps the values it had.
    """
    if _trusted_file(percorso) is not True:
        return ""
    return Path(percorso).read_text(encoding="utf-8")


def _parse_env_file(text):
    """`export NAME='value'` lines, with or without `export`."""
    values = {}
    for piece in shlex.split(text, comments=True):
        name, equals, value = piece.partition("=")
        if equals:
            values[name] = value.strip()
    return values


def _number(text):
    text = (text or "").strip()
    return int(text) if text.isascii() and text.isdigit() and int(text) > 0 else None


def read_values(secrets_file, allowed_id_file, token_name=DEFAULT_TOKEN_NAME):
    """(token, allowed id), None for what is missing. Raises OSError or ValueError if unreadable.

    Values are `export NAME='value'` lines. The id, which is not a secret, may live in
    `allowed_id_file` too; if it is in both places the one in the secrets file wins.
    Values never enter the environment, so child processes do not receive them.
    """
    values = {}
    for piece in shlex.split(_read_trusted(secrets_file), comments=True):
        name, equals, value = piece.partition("=")
        if equals and name in (token_name, ALLOWED_ID_KEY):
            values[name] = value.strip()
    allowed = _number(values[ALLOWED_ID_KEY]) if values.get(ALLOWED_ID_KEY) else _number(_read_trusted(allowed_id_file))
    return values.get(token_name) or None, allowed


@dataclass
class Config:
    state_dir: Path
    worktree: str
    token: str = field(default=None, repr=False)
    allowed: object = None  # int, or None: in that case nobody is answered
    reload: object = None  # function returning updated (token, allowed)
    token_name: str = DEFAULT_TOKEN_NAME
    language: str = DEFAULT_LANGUAGE
    api: str = DEFAULT_API
    orca: str = DEFAULT_ORCA
    bot: str = ""  # required; validated by load()
    orca_chat: str = ""  # empty: the bot home chat
    max_wait: float = 600
    poll_step: float = 5
    media_days: float = 7


def reader(secrets_file, allowed_id_file, token_name=DEFAULT_TOKEN_NAME):
    """A function that re-reads the values and, if a file is unreadable, repeats the last good ones."""
    last = [(None, None)]

    def reload():
        try:
            last[0] = read_values(secrets_file, allowed_id_file, token_name)
        except (OSError, ValueError):
            pass
        return last[0]

    return reload


def load(env=None):
    """Build the configuration, or raise ConfigError with a message safe to print."""
    env = dict(os.environ if env is None else env)
    home = Path(env.get("HOME") or Path.home())
    config_dir = home / ".config/orca-telegram-bridge"
    config_file = _path(env.get(CONFIG_FILE) or config_dir / "config.env", home)

    values = {}
    trusted = _trusted_file(config_file)
    if trusted is False:
        raise ConfigError(f"{config_file} must be owned by you and not writable by others")
    if trusted:
        try:
            values.update({k: v for k, v in _parse_env_file(config_file.read_text(encoding="utf-8")).items()
                           if k in SETTINGS})
        except (OSError, UnicodeDecodeError, ValueError) as error:
            raise ConfigError(f"cannot read {config_file}: {type(error).__name__}") from None
    values.update({k: v for k, v in env.items() if k in SETTINGS and v != ""})

    bot = values.get(BOT, "").strip()
    if not bot:
        raise ConfigError(f"{BOT} is required: set it in {config_file} or in the environment")
    language = (values.get(LANGUAGE) or DEFAULT_LANGUAGE).strip().lower()
    if language not in LANGUAGES:
        raise ConfigError(f"{LANGUAGE}: unsupported language {language!r}; use one of {', '.join(LANGUAGES)}")
    token_name = (values.get(TOKEN_NAME) or DEFAULT_TOKEN_NAME).strip()
    if not re.fullmatch(r"[A-Z0-9_]+", token_name):
        raise ConfigError(f"{TOKEN_NAME}: {token_name!r} is not a valid key name")

    secrets_file = _path(values.get(SECRETS_FILE) or config_dir / "secrets.env", home)
    allowed_id_file = _path(values.get(ALLOWED_ID_FILE) or config_dir / "allowed_id", home)
    state_dir = _path(values.get(STATE_DIR) or home / ".local/state/orca-telegram-bridge", home)
    worktree = values.get(WORKTREE) or str(Path(__file__).resolve().parent.parent)
    return Config(
        state_dir=state_dir,
        worktree=str(_path(worktree, home)),
        token_name=token_name,
        language=language,
        api=(values.get(API) or DEFAULT_API).rstrip("/"),
        orca=values.get(ORCA) or DEFAULT_ORCA,
        bot=bot,
        orca_chat=values.get(ORCA_CHAT, ""),
        reload=reader(secrets_file, allowed_id_file, token_name),
    )
