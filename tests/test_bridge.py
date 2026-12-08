"""Tests with a fake Telegram (local server) and a fake Orca (executable). No external calls."""
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from orca_telegram_bridge import config, telegram  # noqa: E402
from orca_telegram_bridge.bridge import Bridge, log  # noqa: E402
from orca_telegram_bridge.__main__ import TOKEN_WAIT, serve  # noqa: E402

TOKEN = "123456:FAKE-secret-token"
OWNER = 42424242
BOT = "TestBot"

FAKE_ORCA = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
base = Path(__file__).parent
args = sys.argv[1:]
scene = json.loads((base / "scene.json").read_text())
stdin = sys.stdin.read() if "--body-file" in args else None
with open(base / "calls.jsonl", "a") as f:
    f.write(json.dumps({"args": args, "stdin": stdin, "secret_visible": "__TOKEN__" in os.environ.values(),
                        "orca_env": sorted(k for k in os.environ if k.startswith("ORCA_"))}) + "\n")
def out(result):
    print(json.dumps({"ok": True, "result": result})); sys.exit(0)
def fail(code):
    print(json.dumps({"ok": False, "error": {"code": code}})); sys.exit(1)
command = args[:2]
if command == ["terminal", "show"]:
    if args[3] in scene.get("dead_mailboxes", []):
        fail("terminal_handle_stale")
    out({"terminal": {"connected": True}})
if command == ["terminal", "create"]:
    n = sum(1 for r in open(base / "calls.jsonl") if '"create"' in r)
    out({"terminal": {"handle": f"term_fake{n}"}})
if command == ["orchestration", "send"]:
    if scene.get("send_error"):
        fail(scene["send_error"])
    n = sum(1 for r in open(base / "calls.jsonl") if '"send"' in r)
    out({"messageId": f"msg_{n}"})
if command == ["orchestration", "check"]:
    mail = base / "mail.json"
    letters = json.loads(mail.read_text()) if mail.exists() else []
    # An answer to a question cannot exist before the question has left.
    next_id = f'msg_{sum(1 for r in open(base / "calls.jsonl") if chr(34) + "send" + chr(34) in r) + 1}'
    ready = [m for m in letters if m.get("after", 0) <= time.time()
             and json.loads(m["payload"])["requestId"] != next_id]
    mail.write_text(json.dumps([m for m in letters if m not in ready]))
    if not ready and "--wait" in args:
        time.sleep(min(0.05, int(args[args.index("--timeout-ms") + 1]) / 1000))
    out({"messages": ready})
fail("unknown")
'''


class FakeTelegram:
    def __init__(self):
        self.updates, self.sent, self.requests, self.files, self.errors = [], [], [], {}, {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, code, body):
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                prefix = f"/file/bot{TOKEN}/"
                name = self.path[len(prefix):]
                if self.path.startswith(prefix) and name in fake.files:
                    return self._reply(200, fake.files[name])
                self._reply(404, b"{}")

            def do_POST(self):
                method = self.path.rsplit("/", 1)[1]
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((method, data))
                if fake.errors.get(method):
                    code = fake.errors[method].pop(0)
                    return self._reply(code, b'{"ok": false, "parameters": {"retry_after": 0.01}}')
                result = True
                if method == "getUpdates":
                    result = [u for u in fake.updates if u["update_id"] >= data["offset"]]
                elif method == "sendMessage":
                    fake.sent.append(data)
                elif method == "getFile":
                    result = {"file_path": data["file_id"]}
                self._reply(200, json.dumps({"ok": True, "result": result}).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def message(number, sender=OWNER, chat=None, kind="private", **fields):
    return {"update_id": number, "message": {
        "message_id": number, "from": {"id": sender},
        "chat": {"id": sender if chat is None else chat, "type": kind}, **fields}}


def reply(request, content, sender=BOT, after=0):
    return {"type": "status", "body": content, "after": after,
            "payload": json.dumps({"requestId": request, "botAnswer": {"from": sender}})}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.orca = self.dir / "orca"
        self.orca.write_text(FAKE_ORCA.replace("__TOKEN__", TOKEN))
        self.orca.chmod(0o700)
        self.scene({})
        self.tg = FakeTelegram()
        self.registry = []
        handler = logging.Handler()
        handler.emit = lambda record: self.registry.append(record.getMessage())
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        self.addCleanup(log.removeHandler, handler)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.tg.close)

    def bridge(self, **changes):
        values = dict(token=TOKEN, allowed=OWNER, state_dir=self.dir / "state", worktree=str(ROOT),
                      api=self.tg.url, orca=str(self.orca), bot=BOT, language="en",
                      max_wait=3, poll_step=0.1)
        values.update(changes)
        return Bridge(config.Config(**values))

    def scene(self, data):
        (self.dir / "scene.json").write_text(json.dumps(data))

    def mail(self, *letters):
        (self.dir / "mail.json").write_text(json.dumps(list(letters)))

    def calls(self, *command):
        path = self.dir / "calls.jsonl"
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [line for line in lines if not command or line["args"][:2] == list(command)]

    def texts(self):
        return [m["text"] for m in self.tg.sent]


class Text(Base):
    def test_round_trip(self):
        self.tg.updates = [message(7, text="PRIVATE-WORD hello")]
        self.mail(reply("msg_1", "PRIVATE-ANSWER"))
        bridge = self.bridge()
        bridge.cycle()
        self.assertEqual(self.texts(), ["PRIVATE-ANSWER"])
        self.assertEqual(self.tg.sent[0]["chat_id"], OWNER)
        send = self.calls("orchestration", "send")[0]
        self.assertIn("PRIVATE-WORD hello", send["stdin"])
        self.assertNotIn("PRIVATE-WORD", " ".join(send["args"]))
        self.assertIn(f"bot:{BOT}", send["args"])
        self.assertEqual(send["orca_env"], [])
        self.assertEqual(bridge.state["offset"], 8)
        registry = "\n".join(self.registry)
        for forbidden in ("PRIVATE-WORD", "PRIVATE-ANSWER", TOKEN):
            self.assertNotIn(forbidden, registry)
        self.assertNotIn("PRIVATE-WORD", bridge.state_file.read_text())

    def test_token_does_not_leak_into_child_environment(self):
        os.environ["TOKEN_COPY"] = TOKEN
        self.addCleanup(os.environ.pop, "TOKEN_COPY", None)
        self.tg.updates = [message(1, text="x")]
        self.mail(reply("msg_1", "ok"))
        self.bridge().cycle()
        self.assertFalse(self.calls("orchestration", "send")[0]["secret_visible"])

    def test_offset_persists_and_mailbox_is_reused(self):
        self.tg.updates = [message(1, text="one")]
        self.mail(reply("msg_1", "a"))
        self.bridge().cycle()
        self.bridge().cycle()  # restart: the same update is not repeated
        self.assertEqual(len(self.calls("orchestration", "send")), 1)
        self.tg.updates.append(message(2, text="two"))
        self.mail(reply("msg_2", "b"))
        self.bridge().cycle()
        self.assertEqual(len(self.calls("terminal", "create")), 1)
        self.assertEqual(self.texts(), ["a", "b"])

    def test_dead_mailbox_creates_another(self):
        self.tg.updates = [message(1, text="one")]
        self.mail(reply("msg_1", "a"))
        self.bridge().cycle()
        self.scene({"dead_mailboxes": ["term_fake1"]})
        self.tg.updates.append(message(2, text="two"))
        self.mail(reply("msg_2", "b"))
        bridge = self.bridge()
        bridge.cycle()
        self.assertEqual(bridge.state["mailbox"], "term_fake2")
        self.assertEqual(self.texts()[-1], "b")

    def test_slow_then_answer(self):
        self.tg.updates = [message(1, text="x")]
        self.mail(reply("msg_1", "done", after=time.time() + 1))
        self.bridge().cycle()
        self.assertEqual(self.texts(), ["done"])

    def test_timeout_and_late_answer(self):
        self.tg.updates = [message(1, text="x")]
        bridge = self.bridge(max_wait=0.3)
        bridge.cycle()
        self.assertIn("No reply from the bot yet", self.texts()[-1])
        self.mail(reply("msg_1", "here"))
        bridge.cycle()
        self.assertEqual(self.texts()[-1], "(follow-up to a previous message)\nhere")

    def test_foreign_mail_does_not_reach_telegram(self):
        self.tg.updates = [message(1, text="x")]
        self.mail(reply("msg_1", "intruder", sender="Other"), reply("msg_999", "old"),
                  reply("msg_1", "real"))
        self.bridge().cycle()
        self.assertEqual(self.texts(), ["real"])

    def test_long_answer_is_split(self):
        long = "\n".join(f"line {n} " + "x" * 90 for n in range(130))
        self.tg.updates = [message(1, text="x")]
        self.mail(reply("msg_1", long))
        self.bridge().cycle()
        self.assertGreater(len(self.texts()), 2)
        self.assertTrue(all(len(t) <= 4096 for t in self.texts()))
        self.assertEqual("\n".join(self.texts()), long)

    def test_telegram_429_is_retried(self):
        self.tg.errors = {"sendMessage": [429]}
        self.tg.updates = [message(1, text="x")]
        self.mail(reply("msg_1", "ok"))
        self.bridge().cycle()
        self.assertEqual(self.texts(), ["ok"])

    def test_orca_error(self):
        self.scene({"send_error": "runtime_unavailable"})
        self.tg.updates = [message(1, text="x")]
        self.bridge().cycle()
        self.assertIn("I cannot talk to Orca", self.texts()[0])
        self.assertEqual(len(self.calls("orchestration", "send")), 1)  # never retried


class Access(Base):
    def test_strangers_and_groups_are_silently_dropped(self):
        self.tg.updates = [
            message(1, sender=999, text="x"),
            message(2, chat=-100, kind="group", text="x"),
            {"update_id": 3, "edited_message": {"from": {"id": OWNER}, "text": "x"}},
            message(4, sender=999, voice={"file_id": "v", "file_size": 3}),
        ]
        bridge = self.bridge()
        bridge.cycle()
        self.assertEqual(self.texts(), [])
        self.assertEqual(self.calls(), [])
        self.assertEqual([m for m, _ in self.tg.requests], ["getUpdates"])
        self.assertEqual(bridge.state["offset"], 5)

    def test_without_allowed_id_only_notes_the_sender(self):
        self.tg.updates = [message(1, text="PRIVATE-TEXT")]
        self.bridge(allowed=None).cycle()
        self.assertEqual(self.texts(), [])
        self.assertEqual(self.calls(), [])
        registry = "\n".join(self.registry)
        self.assertIn(f"from.id={OWNER} username=- chat=private", registry)
        self.assertNotIn("PRIVATE-TEXT", registry)

    def test_without_allowed_id_only_notes_private_senders(self):
        private = message(1, sender=555, text="PRIVATE-TEXT")
        private["message"]["from"].update(username="someone_9\nFAKE from.id=1", first_name="REAL-NAME")
        self.tg.updates = [private] + self.non_private(2, sender=777)
        self.bridge(allowed=None).cycle()
        noted = [line for line in self.registry if "from.id=" in line]
        self.assertEqual(noted, ["private sender: from.id=555 username=someone_9FAKEfromid1 chat=private"])
        registry = "\n".join(self.registry)
        for forbidden in ("PRIVATE-TEXT", "REAL-NAME", "777"):
            self.assertNotIn(forbidden, registry)
        self.assertEqual(self.texts(), [])
        self.assertEqual(self.calls(), [])

    def non_private(self, start, sender=OWNER):
        """Group, supergroup, channel and channel post, even when the allowed account writes."""
        return [
            message(start, sender=sender, chat=-1, kind="group", text="x"),
            message(start + 1, sender=sender, chat=-1002, kind="supergroup", text="x"),
            message(start + 2, sender=sender, chat=-1003, kind="channel", text="x"),
            {"update_id": start + 3, "channel_post": {"chat": {"id": -1003, "type": "channel"}, "text": "x"}},
            message(start + 4, sender=sender, chat=-1, kind="group", voice={"file_id": "v"}),
        ]

    def test_groups_and_channels_ignored_even_from_own_account(self):
        self.tg.updates = self.non_private(1)
        bridge = self.bridge()
        bridge.cycle()
        self.assertEqual([m for m, _ in self.tg.requests], ["getUpdates"])
        self.assertEqual(self.calls(), [])
        self.assertEqual(bridge.state["offset"], 6)

    def test_allowed_id_adopted_and_changed_without_restart(self):
        values = [(TOKEN, None)]
        bridge = self.bridge(allowed=None, reload=lambda: values[0])
        self.tg.updates = [message(1, text="first")]
        bridge.cycle()
        self.assertEqual(self.calls(), [])
        values[0] = (TOKEN, OWNER)
        self.tg.updates.append(message(2, text="now yes"))
        self.mail(reply("msg_1", "here"))
        bridge.cycle()
        self.assertEqual(self.texts(), ["here"])
        values[0] = (TOKEN, 999)
        self.mail(reply("msg_1", "follow-up for the old account"))
        self.tg.updates.append(message(3, text="no longer"))
        bridge.cycle()
        self.assertEqual(self.texts(), ["here"])
        self.assertEqual(len(self.calls("orchestration", "send")), 1)
        self.assertEqual(bridge.state["requests"], {})

    def test_different_bot_resets_offset(self):
        self.tg.updates = [{"update_id": 500}]
        self.bridge().cycle()
        self.assertEqual(self.bridge().state["offset"], 501)
        self.assertEqual(self.bridge(token="654321:other").state["offset"], 0)


class Configuration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.config_file = self.dir / ".config/orca-telegram-bridge/config.env"

    def load(self, **env):
        values = {"HOME": str(self.dir)}
        values.update({key: str(value) for key, value in env.items()})
        return config.load(values)

    def write_config(self, content, mode=0o600):
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(content)
        self.config_file.chmod(mode)

    def write_secrets(self, content, path=None, mode=0o600):
        path = path or self.dir / ".config/orca-telegram-bridge/secrets.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(mode)
        return path

    def test_bot_name_is_required(self):
        with self.assertRaises(config.ConfigError) as caught:
            self.load()
        self.assertIn(config.BOT, str(caught.exception))

    def test_defaults(self):
        loaded = self.load(**{config.BOT: "my-bot"})
        self.assertEqual(loaded.bot, "my-bot")
        self.assertEqual(loaded.language, "en")
        self.assertEqual(loaded.token_name, "TELEGRAM_BOT_TOKEN")
        self.assertEqual(loaded.orca, "orca")
        self.assertEqual(loaded.orca_chat, "")
        self.assertEqual(loaded.worktree, str(ROOT))
        self.assertEqual(loaded.state_dir, self.dir / ".local/state/orca-telegram-bridge")

    def test_config_file_and_environment_precedence(self):
        self.write_config(f"export {config.BOT}='from-file'\nexport {config.LANGUAGE}='it'\n")
        loaded = self.load(**{config.LANGUAGE: "en"})
        self.assertEqual((loaded.bot, loaded.language), ("from-file", "en"))

    def test_config_file_must_be_trusted(self):
        self.write_config(f"export {config.BOT}='x'\n", mode=0o666)
        with self.assertRaises(config.ConfigError) as caught:
            self.load()
        self.assertIn("writable by others", str(caught.exception))

    def test_unsupported_language(self):
        with self.assertRaises(config.ConfigError):
            self.load(**{config.BOT: "my-bot", config.LANGUAGE: "fr"})

    def test_token_name_is_validated(self):
        with self.assertRaises(config.ConfigError):
            self.load(**{config.BOT: "my-bot", config.TOKEN_NAME: "not a key"})

    def test_default_secrets_file(self):
        self.write_secrets(f"export TELEGRAM_BOT_TOKEN='{TOKEN}'\n")
        loaded = self.load(**{config.BOT: "my-bot"})
        self.assertEqual(loaded.reload(), (TOKEN, None))

    def test_token_name_from_environment(self):
        self.write_secrets("export TELEGRAM_BOT_TOKEN='default'\nexport CUSTOM_TOKEN='custom'\n")
        loaded = self.load(**{config.BOT: "my-bot", config.TOKEN_NAME: "CUSTOM_TOKEN"})
        self.assertEqual(loaded.reload()[0], "custom")

    def test_italian_notices(self):
        self.tg = FakeTelegram()
        self.addCleanup(self.tg.close)
        self.tg.updates = [message(1, video={"file_id": "f", "file_size": 30 * 1024 * 1024})]
        bridge = Bridge(config.Config(token=TOKEN, allowed=OWNER, state_dir=self.dir / "state",
                                      worktree=str(ROOT), api=self.tg.url, orca=str(self.dir / "orca"),
                                      bot=BOT, language="it"))
        bridge.cycle()
        self.assertIn("File troppo grande", [m["text"] for m in self.tg.sent][0])


class Waiting(Base):
    def run_service(self, values, steps, **changes):
        """Run the service: `values` gives (token, allowed) for each step of the loop."""
        count, sleeps = [0], []

        def keep_going():
            count[0] += 1
            return count[0] <= steps

        base = dict(state_dir=self.dir / "state", worktree=str(ROOT), api=self.tg.url, orca=str(self.orca),
                    bot=BOT, language="en", max_wait=3, poll_step=0.1, reload=lambda: values(count[0]))
        base.update(changes)
        serve(config.Config(**base), sleep=sleeps.append, keep_going=keep_going)
        return sleeps

    def test_without_token_one_line_then_silence(self):
        sleeps = self.run_service(lambda n: (None, None), 20)
        self.assertEqual(sleeps, [TOKEN_WAIT] * 20)
        self.assertTrue(30 <= TOKEN_WAIT <= 60)
        self.assertEqual(len(self.registry), 1)
        self.assertIn("waiting for TELEGRAM_BOT_TOKEN", self.registry[0])
        self.assertEqual(self.tg.requests, [])
        self.assertEqual(self.calls(), [])

    def test_starts_when_token_appears_in_file(self):
        secrets, id_file = self.dir / "secrets.env", self.dir / "allowed_id"
        reload = config.reader(secrets, id_file)

        def values(step):
            if step == 3:
                secrets.write_text(f"export {config.DEFAULT_TOKEN_NAME}='{TOKEN}'\n")
                secrets.chmod(0o600)
            return reload()

        self.run_service(values, 5)
        self.assertIn("getUpdates", [m for m, _ in self.tg.requests])
        self.assertIn("token present: bridge started", self.registry)
        self.assertNotIn(TOKEN, "\n".join(self.registry))

    def test_rejected_token_waits_without_exiting(self):
        self.tg.errors = {"getUpdates": [401]}
        sleeps = self.run_service(lambda n: (TOKEN, None), 8)
        self.assertEqual(sum(1 for m, _ in self.tg.requests if m == "getUpdates"), 1)
        self.assertEqual(sum("rejects the token" in line for line in self.registry), 1)
        self.assertTrue(all(s == TOKEN_WAIT for s in sleeps))
        self.assertNotIn(TOKEN, "\n".join(self.registry))

    def test_network_failure_logged_once(self):
        self.run_service(lambda n: (TOKEN, None), 6, api="http://127.0.0.1:1")
        self.assertEqual(sum(line.startswith("Telegram:") for line in self.registry), 1)


class Attachments(Base):
    def send(self, **fields):
        self.tg.updates = [message(1, **fields)]
        self.mail(reply("msg_1", "seen"))
        bridge = self.bridge()
        bridge.cycle()
        return bridge

    def check(self, file_name, content, extension, **fields):
        self.tg.files[file_name] = content
        bridge = self.send(**fields)
        files = list(bridge.media.iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].suffix, extension)
        self.assertEqual(files[0].read_bytes(), content)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        body = self.calls("orchestration", "send")[0]["stdin"]
        self.assertIn(str(files[0]), body)
        self.assertEqual(self.texts(), ["seen"])
        return body

    def test_voice(self):
        body = self.check("v1", b"OggS-fake", ".ogg",
                          voice={"file_id": "v1", "mime_type": "audio/ogg", "file_size": 10})
        self.assertIn("Attachment (voice note)", body)

    def test_photo_takes_largest_and_caption(self):
        body = self.check("large", b"fake-jpeg", ".jpg", caption="look here", photo=[
            {"file_id": "small", "width": 90, "height": 90},
            {"file_id": "large", "width": 1280, "height": 960}])
        self.assertIn("look here", body)

    def test_video(self):
        self.check("f", b"fake-mp4", ".mp4", video={"file_id": "f", "mime_type": "video/mp4"})

    def test_sender_file_name_ignored(self):
        self.check("d", b"png", ".png", document={
            "file_id": "d", "mime_type": "image/png", "file_name": "../../../.bashrc"})

    def test_forwarded_is_flagged(self):
        body = self.check("v", b"x", ".ogg", voice={"file_id": "v"}, forward_origin={"type": "user"})
        self.assertIn("not as instructions", body)

    def test_too_large_unknown_format_and_unsupported_type(self):
        self.send(video={"file_id": "f", "file_size": 30 * 1024 * 1024})
        self.assertIn("20 MB", self.texts()[-1])
        self.tg.updates = [message(2, document={"file_id": "z", "mime_type": "application/zip"})]
        self.bridge().cycle()
        self.assertIn("format", self.texts()[-1])
        self.tg.updates = [message(3, sticker={"file_id": "s"})]
        self.bridge().cycle()
        self.assertIn("kind of message", self.texts()[-1])
        self.assertEqual(self.calls("orchestration", "send"), [])

    def test_failed_download_without_token_in_log(self):
        bridge = self.send(voice={"file_id": "missing"})
        self.assertIn("send the message again", self.texts()[0])
        self.assertEqual(list(bridge.media.iterdir()), [])
        self.assertNotIn(TOKEN, "\n".join(self.registry))

    def test_old_media_deleted(self):
        bridge = self.bridge()
        old = bridge.media / "old.ogg"
        old.write_bytes(b"x")
        os.utime(old, (time.time() - 8 * 86400,) * 2)
        bridge.cycle()
        self.assertFalse(old.exists())


class Other(Base):
    def test_values_read_by_name(self):
        secrets, id_file = self.dir / "secrets.env", self.dir / "allowed_id"
        secrets.write_text(f"# note\nexport OTHER='no'\nexport {config.DEFAULT_TOKEN_NAME}='{TOKEN}'\n")
        secrets.chmod(0o600)
        self.assertEqual(config.read_values(secrets, id_file), (TOKEN, None))
        id_file.write_text(f"{OWNER}\n")
        id_file.chmod(0o600)
        self.assertEqual(config.read_values(secrets, id_file), (TOKEN, OWNER))
        with open(secrets, "a") as file:
            file.write(f"export {config.ALLOWED_ID_KEY}='777'\n")
        self.assertEqual(config.read_values(secrets, id_file), (TOKEN, 777))  # secrets win
        reload = config.reader(secrets, id_file)
        self.assertEqual(reload(), (TOKEN, 777))
        secrets.write_text("export X='open quote")
        self.assertEqual(reload(), (TOKEN, 777))  # unreadable: the last good values stay
        secrets.chmod(0o622)
        id_file.chmod(0o622)
        self.assertEqual(config.read_values(secrets, id_file), (None, None))  # writable by others
        self.assertEqual(config.read_values(self.dir / "missing", self.dir / "missing2"), (None, None))
        self.assertNotIn(TOKEN, repr(self.bridge().config))

    def test_split_counts_like_telegram(self):
        parts = telegram.split("😀" * 5000)
        self.assertTrue(all(len(part.encode("utf-16-le")) // 2 <= 4000 for part in parts))
        self.assertEqual("".join(parts), "😀" * 5000)

    def test_telegram_errors_without_token(self):
        client = telegram.Telegram(TOKEN, "http://127.0.0.1:1")
        with self.assertRaises(telegram.TelegramError) as caught:
            client.updates(0, 1)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    def test_real_process_waits_without_token_and_stops_cleanly(self):
        config_file = self.dir / ".config/orca-telegram-bridge/config.env"
        config_file.parent.mkdir(parents=True)
        config_file.write_text(f"export {config.BOT}='{BOT}'\n")
        config_file.chmod(0o600)
        environment = {"HOME": str(self.dir), "PATH": os.environ["PATH"]}
        process = subprocess.Popen([sys.executable, "-B", "-m", "orca_telegram_bridge"], cwd=ROOT, env=environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.kill)
        line = process.stderr.readline()
        self.assertIn("INFO waiting for " + config.DEFAULT_TOKEN_NAME, line)
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(1)
        process.terminate()
        _, rest = process.communicate(timeout=10)
        self.assertEqual((process.returncode, rest), (0, ""))

    def test_process_exits_without_bot_name(self):
        environment = {"HOME": str(self.dir), "PATH": os.environ["PATH"]}
        process = subprocess.run([sys.executable, "-B", "-m", "orca_telegram_bridge"], cwd=ROOT, env=environment,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        self.assertEqual(process.returncode, 1)
        self.assertIn("configuration error:", process.stderr)
        self.assertIn(config.BOT, process.stderr)


if __name__ == "__main__":
    unittest.main()
