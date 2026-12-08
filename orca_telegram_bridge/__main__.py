"""Entry point: python3 -m orca_telegram_bridge"""
import fcntl
import logging
import logging.handlers
import os
import signal
import sys
import time
import traceback

from . import config as configuration
from .bridge import Bridge, log
from .telegram import TelegramError

DUPLICATE_EXIT = 78  # another bridge is already running: the service should not restart
TOKEN_WAIT = 30


def prepare_log(folder):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    to_file = logging.handlers.RotatingFileHandler(folder / "bridge.log", maxBytes=1_000_000, backupCount=3)
    for handler in (to_file, logging.StreamHandler()):
        handler.setFormatter(formatter)
        log.addHandler(handler)
    log.setLevel(logging.INFO)


def where(error):
    """Type and code lines of an error, without its text, which could contain data."""
    lines = " <- ".join(f"{os.path.basename(frame.filename)}:{frame.lineno}"
                        for frame in reversed(traceback.extract_tb(error.__traceback__)))
    return f"{type(error).__name__} in {lines}"


def serve(config, sleep=time.sleep, keep_going=lambda: True):
    """Wait silently for the token, start when it appears, wait again if it disappears or is rejected."""
    bridge = rejected = None
    waiting = failed = False
    pause = 1
    while keep_going():
        token, _ = config.reload()
        if not token or token == rejected:
            if not token and not waiting:
                log.info("waiting for %s: checking again every %d s", config.token_name, TOKEN_WAIT)
            bridge, waiting = None, True
            sleep(TOKEN_WAIT)
            continue
        try:
            if bridge is None or config.token != token:
                config.token, waiting = token, False
                bridge = Bridge(config)
                log.info("token present: bridge started")
            bridge.cycle()
            if failed:
                log.info("connection restored")
            failed, pause = False, 1
            continue
        except TelegramError as error:
            if error.code in (401, 404):
                log.warning("Telegram rejects the token (%s): waiting for it to be replaced", error)
                rejected = token
                continue
            if not failed:  # a network failure is logged once, not on every attempt
                log.warning("Telegram: %s", error)
        except Exception as error:
            if not failed:
                log.error("unexpected error: %s", where(error))
        failed = True
        sleep(pause)
        pause = min(pause * 2, 60)


def main():
    os.umask(0o077)
    try:
        config = configuration.load()
    except configuration.ConfigError as error:
        print("configuration error:", error, file=sys.stderr)
        return 1
    prepare_log(config.state_dir)
    config.state_dir.chmod(0o700)
    lock = open(config.state_dir / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error("another bridge is already running")
        return DUPLICATE_EXIT
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    serve(config)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print("startup failed:", where(error), file=sys.stderr)
        sys.exit(1)
