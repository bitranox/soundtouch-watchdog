# AI transparency

The author and owner of this project is the human, [@bitranox](https://github.com/bitranox).
Every design and engineering decision is theirs, and they answer for everything published here.
An AI assistant (Claude, run through the Claude Code CLI) was used as a tool along the way,
mostly for the typing and the legwork under that direction. This page says where, plainly, so
you can weigh the work on its merits. The reasoning behind working this way is in
[ai-stance.md](ai-stance.md).

## The human's work

The shape of this software is the human's, start to finish. They set the problem and made every
call.

- The problem is theirs: Bose SoundTouch speakers moved off Bose's shut-down cloud onto a
  self-hosted AfterTouch service keep working only as long as somebody notices what breaks
  (presets that vanish, a station that goes off the air, a speaker that slips back to the dead
  Bose servers, a clock reset by a power cut), and an owner should be told without having to ask.
- Every design decision was the human's: which faults to check, what to compare a speaker with
  (the service's own copy of its presets and a last-known-good state), email and ntfy push as
  the alert channels, read-only by default, and the four repairs it can make (an account's presets,
  a speaker's own presets, the speaker clock, a POWER press for a stuck speaker), each off unless
  the owner switches it on. Later ones are theirs too: which mails come always, only when
  something is wrong or never, the languages, the daily Wi-Fi report and the alert for a poor
  Wi-Fi link, and the status socket other programs may ask. The design was settled with the human
  section by section, and where a later choice came up, the options went to the human and the human picked.
- All code is always reviewed by hand. The human corrected the work at each step, and what ships is
  what they signed off on. One exception: the message texts in four languages, named in the next section.
- Every commit went out under the human's name and authority, and the human is responsible for what
  is published.

## Where the AI was used

As a tool, under the human's direction, it did the mechanical parts: typing the modules, the
CLI commands, the tests and the docs to the human's design; laying out options at each fork for
the human to choose from; reviewing the work in separate passes and fixing what the reviews
found; and checking the prose against the code so the docs describe what the code does now.
None of the decisions, and none of the accountability, were the AI's. The human directed and
approved every action and owns the result.

The Spanish, French, Italian and Russian texts of the emails and ntfy messages were written by
the AI, and no person has checked them yet. Corrections are welcome as an issue or a pull request.

## What's been checked

The project's gate is `make test`: Ruff (lint and format), Pyright in strict mode, the
import-linter layer contracts, Bandit, pip-audit, and Pytest with coverage, including the
doctests in the source modules, on Linux with Python 3.15.

Many of those tests run a whole command from start to end, for example `tests/test_cli_check.py`,
`tests/test_serve_loop.py` and `tests/test_cli_accept.py`. They talk to a simulated site with made-up
speakers, not to real ones. Two groups of tests use something real and run only on request, neither in
the gate nor in CI: those in `tests/test_mail.py` marked `integration` send through a real mail server,
and one in `tests/test_compose_example.py` asks PyPI whether the versions the Docker Compose example
needs can be installed.

On GitHub, three workflows run. CI repeats the checks every night and builds, installs and starts the
package (`default_cicd_public.yml`). CodeQL scans the code once a week (`codeql.yml`). The release
workflow only builds a tagged version and publishes it to PyPI (`default_release_public.yml`); it runs
no tests of its own.

Beyond the tests, the watchdog runs as a service against the author's own speakers.

## Checking it yourself

You do not have to take any of this on faith.

- Read the source in `src/soundtouch_watchdog/`; the module-by-module map is in
  [docs/systemdesign/module_reference.md](docs/systemdesign/module_reference.md).
- The tests live in `tests/` and the doctests in the modules. Run `make test` and see.

## What this isn't

It isn't a Bose product, and it isn't part of the AfterTouch project. The source is public at
[github.com/bitranox/soundtouch-watchdog](https://github.com/bitranox/soundtouch-watchdog), and
releases are on [PyPI](https://pypi.org/project/soundtouch-watchdog/).

## License and attribution

The text and code here are under the MIT License (see [LICENSE](LICENSE)). Anthropic's terms put
ownership of model output with the user, so the human owns this and answers for it.
