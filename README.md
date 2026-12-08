# orca-telegram-bridge

*Italiano: [README.it.md](README.it.md)*

Talk to an Orca bot from Telegram. You send a message to your
Telegram bot; the bridge forwards it to a bot inside Orca; the bot's answer comes back
to Telegram. Voice notes, photos and videos reach the bot as files, with no transcription.

The bridge is a single Python package, standard library only, running as a user service.

## What it does

- Asks Telegram for new messages with long polling. No open port, no webhook.
- Answers only in the private chat of the account you allow. Groups, channels and other
  accounts are ignored, even if the bot is added to a group.
- Forwards text, voice notes, audio files, photos, videos and video notes. It also accepts
  images, audio and video sent as documents.
- Downloads attachments to the state directory and gives the bot their path. Files older
  than seven days are deleted.
- Waits for the answer showing "typing", stops waiting after ten minutes and tells you
  so; an answer that arrives later is forwarded anyway (within 24 hours).
- Splits long answers under Telegram's message limit.
- Keeps logs free of message content and of the token.

## Requirements

- Linux with a systemd user session (`systemctl --user`).
- Python 3.10 or newer.
- Orca installed, with a bot that can receive orchestration questions.
- A Telegram bot token from [@BotFather](https://t.me/BotFather).

## Install

The sample service unit expects the checkout in `~/orca-telegram-bridge`; use another
directory only if you edit `WorkingDirectory` in `deploy/orca-telegram-bridge.service`.

```sh
git clone https://github.com/matteopasseri407/orca-telegram-bridge.git ~/orca-telegram-bridge
cd ~/orca-telegram-bridge

# Required: add the checkout to Orca as a project. The bridge opens its mailbox
# terminal there; without it Orca answers selector_not_found.
orca repo add --path ~/orca-telegram-bridge --kind git

# Optional: check that the tests pass.
python3 -m unittest discover -s tests

# Required: the name of the Orca bot to talk to.
mkdir -p ~/.config/orca-telegram-bridge
cat > ~/.config/orca-telegram-bridge/config.env <<'EOF'
export ORCA_TELEGRAM_BRIDGE_BOT='my-bot'
EOF
chmod 600 ~/.config/orca-telegram-bridge/config.env

# Required: the Telegram token, in an env file of its own.
(umask 077; printf "export TELEGRAM_BOT_TOKEN='123456:ABC-DEF...'\n" \
  > ~/.config/orca-telegram-bridge/secrets.env)

# The user service.
mkdir -p ~/.config/systemd/user
cp deploy/orca-telegram-bridge.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now orca-telegram-bridge.service
systemctl --user status orca-telegram-bridge.service
```

The bridge starts without a token and waits. It picks the token up as soon as the
secrets file appears, without a restart. To keep the service running when you are not
logged in, enable lingering once: `loginctl enable-linger "$USER"`.

## Allow your account

The bridge never trusts the first account that writes to it: anyone who finds the bot
could be that account. It records the sender and waits for you to choose.

1. Send any message to your bot from the Telegram account you want to use.
2. Read the recorded sender:

   ```sh
   grep 'from.id=' ~/.local/state/orca-telegram-bridge/bridge.log
   ```

   The line has the numeric id, the user name and `chat=private`. Check that the user
   name and the time are yours.

3. Write the numeric id in the allowed-id file:

   ```sh
   mkdir -p ~/.config/orca-telegram-bridge
   (umask 077; echo YOUR_NUMERIC_ID > ~/.config/orca-telegram-bridge/allowed_id)
   ```

The bridge adopts the file without a restart. To change account, rewrite the same file.
To disconnect, delete it. If the secrets file contains `ORCA_TELEGRAM_BRIDGE_ALLOWED_ID`,
that value wins over the file; the id lives in a separate file because it is not a secret.

## Configuration

Values are read from `ORCA_TELEGRAM_BRIDGE_*` environment variables and, for the ones
that are not set, from `~/.config/orca-telegram-bridge/config.env`. The file uses
`export NAME='value'` lines, like a shell env file, and must be owned by you and not
writable by group or others.

| Variable | Default | Meaning |
|---|---|---|
| `ORCA_TELEGRAM_BRIDGE_BOT` | required | Orca bot name; messages go to `bot:<name>` |
| `ORCA_TELEGRAM_BRIDGE_SECRETS_FILE` | `~/.config/orca-telegram-bridge/secrets.env` | env file with the token |
| `ORCA_TELEGRAM_BRIDGE_TOKEN_NAME` | `TELEGRAM_BOT_TOKEN` | key name inside the secrets file |
| `ORCA_TELEGRAM_BRIDGE_ALLOWED_ID_FILE` | `~/.config/orca-telegram-bridge/allowed_id` | file with the allowed numeric id |
| `ORCA_TELEGRAM_BRIDGE_LANGUAGE` | `en` | language of the bridge messages: `en` or `it` |
| `ORCA_TELEGRAM_BRIDGE_ORCA` | `orca` | Orca executable |
| `ORCA_TELEGRAM_BRIDGE_STATE_DIR` | `~/.local/state/orca-telegram-bridge` | state, log and downloaded media |
| `ORCA_TELEGRAM_BRIDGE_WORKTREE` | repository root | directory Orca uses for the mailbox terminal |
| `ORCA_TELEGRAM_BRIDGE_ORCA_CHAT` | empty | Orca chat id; empty means the bot home chat |
| `ORCA_TELEGRAM_BRIDGE_CONFIG_FILE` | `~/.config/orca-telegram-bridge/config.env` | configuration file path |
| `ORCA_TELEGRAM_BRIDGE_API` | `https://api.telegram.org` | Telegram API base, for testing |

Service and logs:

| What | Command |
|---|---|
| Status | `systemctl --user status orca-telegram-bridge.service` |
| Restart | `systemctl --user restart orca-telegram-bridge.service` |
| Stop | `systemctl --user disable --now orca-telegram-bridge.service` |
| Bridge log | `~/.local/state/orca-telegram-bridge/bridge.log` |
| systemd log | `journalctl --user -u orca-telegram-bridge.service` |

The log contains types, lengths, timings and technical ids; never message text, never
the token. A restart is needed only after a code change.

## Security

- Long polling only: the bridge opens no port and registers no webhook.
- Only the private chat of the allowed account is answered. Everything else is silently
  ignored, and the sender of a private message is recorded only when no account is
  allowed yet: the first sender is never allowed automatically.
- The token stays in the secrets file and in memory. It is never logged, never printed and
  never put in the environment of child processes.
- Configuration, secrets and allowed-id files are used only if they belong to your user
  and are not writable by group or others. A configuration file with unsafe permissions
  stops the bridge; an unsafe secrets file is treated as missing.
- The bridge runs as your user and sets `umask 077`; downloaded files are `0600`.
- Telegram chats with bots are not end-to-end encrypted: messages pass through Telegram
  servers.

## Limits

- One message at a time: while the bot is working, the next messages wait.
- One reader per Telegram bot. An active webhook or another program calling `getUpdates`
  makes Telegram answer `HTTP 409`, which the bridge logs. The bridge does not delete
  webhooks.
- Telegram lets bots download files up to 20 MB.
- No transcription: voice notes, audio, images and videos are passed to the bot as files.
- GIFs, stickers, locations, contacts and documents that are not image, audio or video are
  not forwarded.
- Every item of a photo album arrives as a separate message.
- Answers are plain text: the bot cannot send files, images or voice notes back.
- If the bridge stops while a message is in flight, that message is not retried, so it is
  not executed twice.
- If Orca is restarted or the mailbox terminal is closed, answers still in flight do not
  reach Telegram; they stay in the bot chat.
- The Orca working directory must stay registered in Orca.

## Using it with NeXgen

NeXgen keeps host secrets in `~/.config/nexgen/secrets.env`, in the same
`export NAME='value'` format. If your Telegram token is already there, point the bridge
at that file instead of copying the token:

```sh
export ORCA_TELEGRAM_BRIDGE_SECRETS_FILE='~/.config/nexgen/secrets.env'
export ORCA_TELEGRAM_BRIDGE_TOKEN_NAME='TELEGRAM_BOT_TOKEN'
```

Put these lines in `~/.config/orca-telegram-bridge/config.env`. Keep the token in one
place only.

## How it talks to Orca

The bridge uses public Orca CLI commands, through a terminal it creates as its own
mailbox. The details are in [docs/orca-protocol.md](docs/orca-protocol.md).

## License

MIT, see [LICENSE](LICENSE).
