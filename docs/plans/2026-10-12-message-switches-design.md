# Message switches per notifier - design

OPEN-WORK rank 33. The owner asked: "make sure that all mails can be enabled/disabled in the tomml
config files". Today only the start message (`heartbeat.start_message`) can be switched off, and
the corrupt-state notice is forced on. Owner decisions on scope, shape and per-kind muting are in
`EXECUTION-USER-REVIEW.md` (2026-10-12 16:25, 16:35, 16:45).

## What the watchdog sends

A pass sends at most one message per notifier, built from the parts that are due:

| Part                    | When                                       |
|-------------------------|--------------------------------------------|
| `start`                 | serve start, before the first pass         |
| `corrupt_state`         | rides the start message or a pass's digest |
| `alerts`                | a fault passed its threshold and hold      |
| `recoveries`            | an alerted fault cleared                   |
| `first_pass_summary`    | until every last-known-good is taken       |
| `failing_passes`        | N passes in a row raised                   |
| `passes_complete_again` | the first good pass after that report      |

Not switchable: the service-version line (a line inside an alert, never a message of its own;
it goes wherever its alert goes) and `test-alert` (run on purpose to prove a channel). The repair
mail does not exist yet; the M3 plan says every attempted repair is mailed, never silent, so
whether it gets a switch is decided by the M3 task that builds it.

## Config

A new shipped file `defaultconfig.d/64-watchdog-messages.toml`. Every switch defaults to `true`,
so nothing changes until one is turned off:

```toml
[watchdog.messages.email]
start = true
corrupt_state = true
alerts = true
recoveries = true
first_pass_summary = true
failing_passes = true
passes_complete_again = true
muted_kinds = []        # finding kinds, spelt as repair.kinds spells them: "unreachable", "clock-reset"

[watchdog.messages.ntfy]
# the same eight keys
```

Load rules (each refusal exits 78 and is listed in `error.problems`):

- An unknown kind in `muted_kinds`, or a kind that never alerts (`unregistered`,
  `absolute-location`), is refused.
- The old `[watchdog.heartbeat] start_message` is refused with a message naming
  `[watchdog.messages.<notifier>] start`.
- An unknown key in a messages table is refused.
- The table of a notifier that is not configured is validated and has no effect.
- `serve` still refuses to start with no notifier configured. When every switch of every
  configured notifier is off, `serve` runs, logs a warning at start that it will send nothing,
  and `self-check` reports the same.

## Routing

A pass works out the PARTS that are due; a pure domain function composes each notifier's own
message from the parts it carries: `route(due, routing) -> {notifier: Message | None}`, where
`routing` is a domain `MessageRouting` (switches by notifier name). `compose_digest` is unchanged
and is called per notifier with the alerts and recoveries that notifier carries. A notifier with
nothing to carry is sent nothing.

Who carries what:

- An alert: every notifier with `alerts = true` that does not mute its kind.
- A recovery: every notifier with `recoveries = true` that would carry that key's alert, so a
  channel never hears "fixed" for an alert it was never meant to get. (A notifier that was
  failing when the alert went still gets the recovery; this needs no per-notifier state.)
- Every other part: every notifier whose switch for it is on.

A part no notifier carries:

- An alert kind is still found, counted and logged, but never enters the confirm hold and never
  becomes due: no cooldown, no recovery owed, no recheck passes. Switched back on, its next pass
  holds and alerts as usual.
- Any other part is settled at once, as if delivered; the pass's log line still records it.

## Recording a delivery

- A part is delivered when at least one notifier that carried it took it (today's "at least one
  notifier" rule, per part): a delivered alert starts the cooldown and arms the recovery, a
  delivered recovery settles the key, and so on as `record_delivery` does today.
- Notifier health learns each notifier's outcome for the message it was sent. A notifier sent
  nothing in a pass learns nothing: its failing streak neither grows nor ends.
- The heartbeat pings only when every part that was sent reached at least one notifier and the
  record was saved.
- The start check: `serve` exits 75 when no notifier it SENT the start message to took it. With
  `start` on for ntfy only and ntfy down, serve exits 75 although email works: email was not
  tried, so nothing showed that it works.

## Errors

- A notifier that raises counts as failed for every part it carried (today's rule).
- `notifier-failing` is an alert kind like the others: it is reported through the other
  notifiers and can be muted per notifier. Muting it on the only working channel silences it;
  the shipped file's comment says so.
- The corrupt-state notice loses its forced-on rule (serve.py, `_announce`). The owner's "all
  mails" asks for it; the reversal is logged in `EXECUTION-USER-REVIEW.md`.

## Tests

Test-first, with fake notifiers that record what each was sent:

- Each of the seven switches, per notifier: off means that notifier's message lacks the part (or
  nothing is sent to it), while the other notifier still gets it.
- `muted_kinds`: the kind is missing on that notifier only, and so are its recoveries.
- A recovery never reaches a notifier that would not carry its alert.
- An unrouted alert kind: never due, no cooldown, no recheck passes; switched back on, it alerts
  after the confirm hold.
- An unrouted recovery, corrupt notice, summary or passes-complete-again is settled at once.
- One notifier takes its message and the other fails: each part is marked by who carried it, and
  the heartbeat follows the parts.
- The start check counts only the notifiers the start message was sent to.
- Load refusals: the old key, an unknown kind, a never-alerting kind, an unknown key.
- `config-deploy` writes the new file commented out.
- Mutation arms prove every switch matters; then the worktree gates and `make test` on main.

## Docs

`CONFIG.md` gains a Messages section with the routing rules. The shipped TOML is commented like
its siblings. The CHANGELOG notes the moved key and its refusal.

## Out of scope

- The repair mail's switch (see above).
- Rank 32's regrouping of the other settings into `config.d` files, which follows this change.
