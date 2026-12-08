"""One bridge round: Telegram -> Orca bot -> Telegram, one message at a time.

Logs contain only types, lengths, timings and technical ids: never message text,
never the token.
"""
import json
import logging
import os
import re
import time

from . import messages
from .orca import Orca, OrcaError
from .telegram import MAX_FILE, Telegram, TelegramError

log = logging.getLogger("orca-telegram-bridge")

REQUEST_TTL = 24 * 3600  # how long late or follow-up answers are still forwarded


class Bridge:
    def __init__(self, config):
        self.config = config
        self.telegram = Telegram(config.token, config.api)
        self.orca = Orca(config.orca, config.worktree, config.bot, config.orca_chat, config.token)
        self.media = config.state_dir / "media"
        self.state_file = config.state_dir / "state.json"
        for folder in (config.state_dir, self.media):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            folder.chmod(0o700)
        self.state = {"offset": 0, "mailbox": None, "requests": {}}
        if self.state_file.exists():
            # Unreadable state stops the bridge: starting from zero would resend old messages to the bot.
            self.state.update(json.loads(self.state_file.read_text()))
        self._adopt_bot(config.token.partition(":")[0])
        self._announced = False

    def _adopt_bot(self, bot):
        """A different bot has its own update ids: the old offset is meaningless."""
        if self.state.get("bot") not in (None, bot):
            self.state.update(offset=0, requests={})
        self.state["bot"] = bot
        self.save()

    def adopt(self, allowed):
        """Take the allowed id, possibly changed while running. The value never goes to the log."""
        changed = self.state.get("allowed") != allowed
        if changed:
            # Answers owed to the previous account must not go to the new one.
            self.state.update(allowed=allowed, requests={})
            self.save()
        if changed or not self._announced:
            log.info("allowed account set" if allowed is not None else
                     "no allowed account: not replying to anyone and logging private senders")
        self._announced = True
        self.config.allowed = allowed

    def save(self):
        new = self.state_file.with_suffix(".new")
        with open(new, "w") as output:
            json.dump(self.state, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(new, self.state_file)

    # ---- one round ----

    def refresh_allowed(self):
        self.adopt(self.config.reload()[1] if self.config.reload else self.config.allowed)

    def cycle(self):
        self.refresh_allowed()
        self.clean()
        if self.state["requests"]:
            self.forward_late()
        recent = any(time.time() - r["when"] < 900 for r in self.state["requests"].values())
        arrived = self.telegram.updates(self.state["offset"], 10 if recent else 50)
        if arrived:
            self.refresh_allowed()  # it may have changed during the wait
        for update in arrived:
            # Advance the offset before working: losing a message in a crash is better
            # than running it twice on an agent.
            self.state["offset"] = update["update_id"] + 1
            self.save()
            self.handle(update)

    def clean(self):
        now = time.time()
        expired = [i for i, r in self.state["requests"].items() if now - r["when"] > REQUEST_TTL]
        for request in expired:
            del self.state["requests"][request]
        if expired:
            self.save()
        limit = now - self.config.media_days * 86400
        for file in self.media.iterdir():
            if file.stat().st_mtime < limit:
                file.unlink(missing_ok=True)

    def is_allowed(self, message):
        """True only for the private chat of the allowed account. Groups and channels leave no trace."""
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        number = sender.get("id")
        if chat.get("type") != "private" or not isinstance(number, int) or chat.get("id") != number:
            return False
        if self.config.allowed is None:
            # The user name is chosen by the sender: keep only the characters Telegram allows.
            name = re.sub(r"[^A-Za-z0-9_]", "", str(sender.get("username") or ""))[:32]
            log.info("private sender: from.id=%d username=%s chat=private", number, name or "-")
            return False
        if number != self.config.allowed:
            log.info("private message discarded: account not allowed")
            return False
        return True

    def handle(self, update):
        message = update.get("message")
        if not message or not self.is_allowed(message):
            return
        try:
            content = self.prepare(update["update_id"], message)
            if content:
                self.ask(content)
        except OrcaError as error:
            log.error("Orca: %s", error)
            self.notify(messages.text(self.config.language, "orca_error"))
        except TelegramError as error:
            log.error("Telegram: %s", error)
            self.notify(messages.text(self.config.language, "telegram_error"))

    def prepare(self, number, message):
        """The text for the bot, downloading the attachment if there is one. None if there is nothing to send."""
        attachment = messages.attachment(message)
        if attachment is None:
            if not message.get("text"):
                self.notify(messages.text(self.config.language, "unsupported_type"))
                return None
            log.info("text received, %d characters", len(message["text"]))
            return messages.compose(message, self.config.language)
        kind, file_id, extension, size = attachment
        log.info("%s received, %d bytes", kind, size)
        if not extension:
            self.notify(messages.text(self.config.language, "unsupported_format"))
            return None
        if size > MAX_FILE:
            self.notify(messages.text(self.config.language, "file_too_large"))
            return None
        destination = self.media / f"{time.strftime('%Y%m%d-%H%M%S')}-{int(number)}.{extension}"
        self.telegram.download(file_id, destination)
        destination.chmod(0o600)
        return messages.compose(message, self.config.language, kind, destination)

    def ask(self, content):
        mailbox = self.orca.mailbox(self.state["mailbox"])
        if mailbox != self.state["mailbox"]:
            # Answers still owed to the old mailbox will never arrive.
            self.state["mailbox"], self.state["requests"] = mailbox, {}
            self.save()
            log.info("new Orca mailbox %s", mailbox)
        request = self.orca.ask(mailbox, content)
        started = time.monotonic()
        self.state["requests"][request] = {"when": time.time(), "answered": False}
        self.save()
        log.info("question %s sent to the bot", request)

        while (elapsed := time.monotonic() - started) < self.config.max_wait:
            self.telegram.typing(self.config.allowed)
            wait = min(self.config.poll_step, self.config.max_wait - elapsed)
            self.deliver(self.orca.read(mailbox, wait), request)
            if self.state["requests"].get(request, {}).get("answered"):
                log.info("question %s answered in %.1f s", request, time.monotonic() - started)
                return
        log.warning("question %s not answered within the time limit", request)
        self.notify(messages.text(self.config.language, "no_reply"))

    def forward_late(self):
        try:
            self.deliver(self.orca.read(self.state["mailbox"]), None)
        except OrcaError as error:
            log.warning("late mail not readable: %s", error)

    def deliver(self, mail, current):
        for letter in mail:
            request = letter["request"]
            entry = self.state["requests"].get(request)
            if entry is None or not (letter["from_bot"] or letter["type"] == "escalation"):
                log.info("mailbox message ignored, type %s", letter["type"])
                continue
            if not letter["from_bot"]:
                log.warning("Orca reports a problem with question %s", request)
                self.notify(messages.text(self.config.language, "escalation"))
                continue
            content = letter["text"].strip() or messages.text(self.config.language, "empty_reply")
            if request != current:
                content = messages.text(self.config.language, "follow_up") + content
            log.info("answer from the bot to %s, %d characters", request, len(letter["text"]))
            entry["answered"] = True
            self.save()
            try:
                self.telegram.send(self.config.allowed, content)
            except TelegramError as error:
                log.error("answer not delivered, it stays in the bot chat: %s", error)

    def notify(self, content):
        try:
            self.telegram.send(self.config.allowed, content)
        except TelegramError as error:
            log.error("notice not sent: %s", error)
