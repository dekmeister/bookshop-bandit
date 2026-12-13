# Operations

## Install (per host)

```sh
uv tool install './packages/bookshop-bandit[vision]'   # or run from the repo with `uv run`
bookshop-bandit init --slug attic --instance ~/.local/share/bookshop-bandit
```

## Timer (systemd user units)

```sh
mkdir -p ~/.config/systemd/user
cp deploy/systemd/bookshop-bandit-run.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now bookshop-bandit-run.timer
loginctl enable-linger "$USER"     # run while logged out (asks for privileges)
```

`OnBootSec=5min`, `OnCalendar=weekly` and `Persistent=true` mean a host that
was off or asleep catches up at the next boot. Every step of `bookshop-bandit run` is
idempotent.

## What `run` does

1. Process feeds (receipts make this exactly-once; unverified mail is
   quarantined; mail for another instance is left alone and reported).
2. Retry lookups left pending by a network failure.
3. Let a non-interactive LLM provider work through the queue (the default
   interactive provider leaves tasks for your next Claude Code session; see
   [providers](providers.md#llm-providers)).
4. Build the publish preview and diff; push only if `publish.auto = true`.
5. Export JSON to `backup.export_path` if set (commit it to a per-instance git
   repository for history).
6. Send a report through each notifier in `run.notify`, only when there is
   something new.

## Notifications in the GUI

Reports can be read on the Notifications tab of `bookshop-bandit-gui` instead of being
sent anywhere. It needs no token or network.

```toml
[notifiers.gui]
plugin = "gui"

[run]
notify = ["gui"]
```

Answer its questions on the Review tab. Nothing pops up: open the GUI to look.

## Backup

```toml
[backup]
export_path = "backup/catalogue.json"
```

`bookshop-bandit import json backup/catalogue.json --instance NEW_DIR` rebuilds the
database. The photo store (`data/photos/`) belongs in the host's own backups.

## Feeds (JMAP / Fastmail)

1. Create an API token with mail scope only; put it in `secrets.toml`
   (`[jmap] token = "…"`, mode 600) or `BOOKSHOP_BANDIT_JMAP_TOKEN`.
2. Add a Fastmail rule filing `books+attic@…` into `Books/attic`.
3. Configure `[feeds.mail]` and `[notifiers.mail]` (see the JMAP plugin's
   docstring in `bookshop_bandit_core/feeds/jmap.py`) and `run.notify = ["mail"]`.
4. `bookshop-bandit feeds test mail` lists what would be processed, changing nothing.

A read-only token is enough for the feed, and safer. Leave `processed_mailbox`
and `quarantine_mailbox` unset; mail then stays in its folder. The ID of every
handled message is kept in the database, so old mail is not downloaded or
processed again, and you can delete it from the folder whenever you like (but
keep a quarantined message you may want to release). With write access, set both
to have handled mail moved. Each move is checked; one that fails is logged, shown
as a warning and tried again next run, and never stops the run.

Mail that was not processed is listed with its sender, subject, date and reason
by `bookshop-bandit feeds process`, `feeds test` and `context`, and as a problem in the
next report. To let a quarantined message in, correct the cause (for example add
the sender to `senders`), then run `bookshop-bandit feeds release MESSAGE_ID` with the
`message_id` from the `--json` output of one of those commands. It checks the
message again, processes it only if it now passes, and cannot skip the checks.
If the sender has already sent the mail again, don't release the first one:
both would be processed and the books added twice.
After a change to the feed's config, the next `feeds process` checks quarantined
messages again and updates their reasons; one that would now pass says so
(`would_pass`). It is still released only by `feeds release`. To stop a held message
being listed in `context` and reports, run `bookshop-bandit feeds dismiss MESSAGE_ID`
(`--undo` lists it again).

Message text is a convenience: ISBN lines, `@ Study/Case 2` to set the
location, photos as attachments, anything else is read at the next session.
Reply to a report with numbers: `1 yes, 2 skip, 3 hardback`.
