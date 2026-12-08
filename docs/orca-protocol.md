# How the bridge talks to Orca

The bridge uses only public Orca CLI commands. Every command below is called with
`--json`; the bridge reads the `result` object and treats a missing `ok` as an error.

`orchestration send` needs a sender, so the bridge creates a terminal of its own and uses
it as a mailbox. The terminal runs `exec cat >/dev/null`: if Orca ever typed something
into it, no shell would execute it.

## The mailbox

```sh
orca terminal create --worktree path:<project-directory> \
  --title orca-telegram-bridge-mailbox \
  --command "exec cat >/dev/null" --json
# result.terminal.handle = term_...
```

The bridge keeps the handle in its state file. Before each question it checks the handle:

```sh
orca terminal show --terminal <handle> --json
# result.terminal.connected = true | false
```

If the terminal is gone, or Orca answers with a stale-handle error, the bridge creates a
new mailbox. Answers still owed to the old mailbox are dropped, because the bridge resets
its pending questions when the mailbox changes.

## A question

```sh
orca orchestration send --from <mailbox> --to bot:<bot-name> --type question \
  --subject "Message from Telegram" --body-file - --json
# result.messageId = msg_...
```

The body goes through standard input (`--body-file -`), so it does not appear in the
process list. `--chat <id>` selects a chat other than the bot home chat; ids come from
`orca bot chats --bot <bot-name>`.

`send` is never retried: a retry could deliver the same question twice.

## The answer

```sh
orca orchestration check --terminal <mailbox> --wait --timeout-ms <milliseconds> --full --json
# result.messages[].body
# result.messages[].payload   a JSON string
# result.messages[].type
```

The payload holds the `requestId` of the question and `botAnswer.from`, the bot that
answered. The bridge forwards a message to Telegram only when:

- its `requestId` matches a question the bridge sent and is still pending;
- `botAnswer.from` equals the configured bot name.

A pending message of type `escalation` becomes a warning to the user. Any other message in
the mailbox is ignored and logged by type only.

`check` consumes the mail: use it only on the mailbox of this bridge. Without `--full`
the body may arrive abbreviated. One question can receive more than one answer; the
bridge forwards later answers too, marked as a follow-up. The bot answers with
`orca orchestration reply`, which Orca asks it to use.

## Closing

```sh
orca terminal close --terminal <handle> --tab --json
```

The bridge does not close its mailbox at shutdown: it reuses it on the next start. Closing
it by hand is safe; the bridge creates another one. The project directory must stay
registered in Orca, otherwise the mailbox cannot be created.
