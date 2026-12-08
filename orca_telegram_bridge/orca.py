"""Talk to an Orca bot with public CLI commands only. See docs/orca-protocol.md."""
import json
import os
import subprocess

MAILBOX_TITLE = "orca-telegram-bridge-mailbox"
SUBJECT = "Message from Telegram"


class OrcaError(Exception):
    pass


class Orca:
    def __init__(self, executable, worktree, bot, chat="", secret=""):
        self.executable = executable
        self.worktree = worktree
        self.bot = bot
        self.chat = chat
        self.secret = secret

    def _call(self, *arguments, stdin=None, timeout=60):
        command = " ".join(arguments[:2])
        # Without the ORCA_* variables the bridge behaves the same even when started by an agent.
        # The Telegram token never reaches a child, not even when it was exported in the shell.
        environment = {k: v for k, v in os.environ.items()
                       if not k.startswith("ORCA_") and (not self.secret or v != self.secret)}
        try:
            process = subprocess.run(
                [self.executable, *arguments, "--json"],
                input=stdin, capture_output=True, encoding="utf-8", timeout=timeout, env=environment,
            )
            answer = json.loads(process.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise OrcaError(f"{command}: {type(error).__name__}") from None
        if not answer.get("ok"):
            raise OrcaError(f"{command}: {(answer.get('error') or {}).get('code', 'error')}")
        return answer.get("result") or {}

    def mailbox(self, previous=None):
        """The mailbox terminal handle: the previous one if still alive, otherwise a new one."""
        if previous:
            try:
                if self._call("terminal", "show", "--terminal", previous)["terminal"].get("connected"):
                    return previous
            except (OrcaError, KeyError):
                pass
        result = self._call(
            "terminal", "create", "--worktree", "path:" + self.worktree,
            "--title", MAILBOX_TITLE, "--command", "exec cat >/dev/null",
        )
        try:
            return result["terminal"]["handle"]
        except KeyError:
            raise OrcaError("terminal create: no handle") from None

    def ask(self, mailbox, content):
        """Send the question to the bot and return its id. Never retry: it could arrive twice."""
        arguments = ["orchestration", "send", "--from", mailbox, "--to", "bot:" + self.bot,
                     "--type", "question", "--subject", SUBJECT, "--body-file", "-"]
        if self.chat:
            arguments += ["--chat", self.chat]
        try:
            return self._call(*arguments, stdin=content)["messageId"]
        except KeyError:
            raise OrcaError("orchestration send: no messageId") from None

    def read(self, mailbox, wait=0):
        """The new mail of the mailbox; with `wait` > 0, wait up to those seconds."""
        arguments = ["orchestration", "check", "--terminal", mailbox, "--full"]
        if wait > 0:
            arguments += ["--wait", "--timeout-ms", str(max(1, int(wait * 1000)))]
        result = []
        for raw in self._call(*arguments, timeout=wait + 45).get("messages") or []:
            payload = raw.get("payload") or {}
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    payload = {}
            result.append({
                "request": payload.get("requestId"),
                "from_bot": (payload.get("botAnswer") or {}).get("from") == self.bot,
                "type": raw.get("type"),
                "text": raw.get("body") or "",
            })
        return result
