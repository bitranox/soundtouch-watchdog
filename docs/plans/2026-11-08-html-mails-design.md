# HTML mails - design (backlog rank 36)

Every mail the watchdog sends gets an HTML part that reads well on a phone, a tablet and a desktop,
beside the plain text it sends today. The owner's words: "make nice html mails that look also good
on different devices like tablet or mobile - that should apply to ALL mails from the watchdog".

This comes before rank 31 (the Wi-Fi sampler and its daily report), so that the report and its
per-speaker timeline are built on this layout from the start.

## Decisions

| Question           | Answer                                                                                                                    |
|--------------------|---------------------------------------------------------------------------------------------------------------------------|
| How HTML is built  | Messages carry structure (a document model); the adapter renders it twice, as today's text and as HTML                    |
| Mail apps          | Gmail and Thunderbird are checked with real mails; Apple Mail and Outlook are best effort (known-safe patterns, no check) |
| Layout of an alert | Per speaker: a summary line, then one card per speaker; site-wide faults in a "Site" card first                           |
| Template engine    | None: the standard library (`html.escape`) builds the page                                                                |
| ntfy               | Unchanged, plain text                                                                                                     |
| Switches           | Unchanged; HTML is not a separate switch, the text part is always sent                                                    |

The answers, verbatim, are in the git-ignored `EXECUTION-USER-REVIEW.md` (2026-11-08 12:28 to
12:59).

## 1. Parts and where they live

**Domain: the document model** (new `domain/mail_document.py`), frozen records with no knowledge
of HTML:

- `Document`: a title, a status summary (counts of alerts and recoveries) and a sequence of blocks.
- `Fault`: speaker name and id, account, kind, detail, first seen, streak, fix.
- `Recovery`: speaker, kind, when.
- `Note`: a paragraph (the version-change remark, the accept hint, the watchdog's own notes).
- `Table`: a header row and rows (the first-pass summary; later the Wi-Fi day table).
- Later, in rank 31: `Timeline`.

`Message` gains a `document` field beside `subject` and `body`; `urgent` stays.

**The composers** (`digest.py`, `self_report.py`, `clock_report.py`) build the `Document` first.
The plain text is rendered from it by a text renderer that reproduces today's output byte for byte.

**Adapters: the HTML renderer** (new `adapters/notifiers/html_mail.py`) turns a `Document` into
one HTML page. It reads only the domain records; import-linter keeps HTML out of the domain.

**The email notifier** sends multipart/alternative: the plain text first, the HTML second (a mail
app shows the last part it can display). The transport already takes `body_html`
(`adapters/email/transport.py`).

**A preview command**, `soundtouch-watchdog mail-preview --out <dir>`, writes the HTML of every
message kind from sample data, including a worst case, so the layout can be checked in a browser
without sending anything. With `--send` it mails the worst case to the configured recipients
instead.

## 2. The look

- One column, fluid up to 600 px, centred. Desktop Outlook gets a fixed 600 px table wrapper inside
  Outlook-only conditional comments.
- The base layout is tables with inline styles. A small `<style>` block adds only enhancements:
  larger text and full-width cards under 480 px, and a dark variant under
  `prefers-color-scheme: dark`. Which apps apply them is checked in Gmail and Thunderbird only.
- A summary line on top, for example "2 alerts - 1 recovered - site Home", each count with an icon
  and a word. The same words go into the hidden preview text, so the inbox list shows them.
- One card per speaker: the name in bold and a status badge on the right. ALERT is a red badge with
  "!", OK a green badge with a check mark, WATCHING a grey badge for the first-pass summary, DRY
  RUN the same grey badge for a speaker whose only repair that did not hold is a dry run (it
  changed nothing; owner decisions 2026-12-04 and 2026-12-05; a fault or a failed repair on the card
  still makes it ALERT). A thin
  bar in the same status colour runs down the card's left edge. Each fault is a short block: what
  is wrong (bold), since when and for how many passes (grey), then "Fix:" on its own line. Text
  stays in ink colours; status colour is only on the badge and the bar.
- Status colours: critical `#d03b3b` (the dataviz reference palette's status step), good
  `#087f08`, and a neutral grey. Badge text is white, at least 4.5:1 on each (good is darker than
  the palette's `#0ca30c`, which gives white text only 3.35:1; owner decision 2026-12-04). The icon
  and the word carry the meaning; the colour never does alone.
- System font stack (`-apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif`), 15 px body,
  16 px on phones. No web fonts and no images: opening the mail fetches nothing.
- Dark mode: under `prefers-color-scheme: dark`, background `#1a1a19` with light text. For apps that
  recolour mail themselves, the colours avoid pure black and pure white.
- Footer in small grey text: the host, the watchdog version, and the setting that switches this
  message kind off.

## 3. Data flow, combining, errors and size

- One pass builds one message, as today. `compose_digest` builds the alerts, recoveries and the
  first-pass summary; `with_self_notes` puts the watchdog's own notes in front and
  `with_clock_reports` adds the repair results after. Both concatenate documents as they
  concatenate text today. In the HTML the notes form a "Watchdog" card at the top, and each repair
  report goes into its speaker's card as a "Repair" entry (set, failed, next attempt).
- The start mail, the failing-passes mail and the test alert become documents with one "Watchdog"
  card each.
- Escaping: every field is already cleaned and capped at 300 characters by `clean_field`; the HTML
  renderer also passes every value through `html.escape`.
- Failure: an exception in the HTML renderer must not cost the alert. The notifier catches it, sends
  the plain text alone, and logs the error with its traceback through the scrubbed logging path. The
  plain text is rendered first and has no such fallback; it is the message.
- Size and memory: one mail is one MIME message, so it is built in memory as one piece. It is
  bounded by its inputs: each field at most 300 characters, and the entries are speakers times fault
  kinds plus a few notes, so a mail stays in the low tens of kilobytes for a fully broken site.
  Nothing in it grows with time or history. The rank 31 timeline is the first block whose size
  depends on stored data, and rank 31's design sets its bound (a fixed number of cells per speaker
  and day).

## 4. Testing and verification

- Text unchanged: every existing body test keeps its expected string, and the text renderer must
  reproduce it. One renderer rule is mutated (the indent of "Fix:") and those tests must go red.
- HTML content: per message kind, a test parses the HTML with `html.parser` and checks each
  speaker's card, its status word, every fault's detail and fix, and the summary counts. No
  byte-for-byte snapshot.
- Escaping: a speaker named `<script>x</script>` and a detail with `&` and quotes appear only
  escaped.
- Fallback: a renderer forced to raise; the mail still goes out as plain text and the error is
  logged.
- Multipart: the sent message is multipart/alternative, text first, HTML second.
- Layout in a browser: `mail-preview` writes every kind plus the worst case (eight speakers, long
  names, every fault kind). The responsive-audit sweep (`audit_responsive.py` from the
  `web-frontend-responsive-ux` skill) renders each file at phone, tablet and desktop sizes in both
  orientations and must report no horizontal overflow; its screenshots are looked at.
- Real mail apps: `mail-preview --send` mails the worst case to the owner, who opens it in Gmail and
  Thunderbird and reports what looks wrong. That is the acceptance check. Apple Mail and Outlook are
  not checked.
- The gate: `make test` green before any push.
