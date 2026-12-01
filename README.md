# Taunet

**Taunet is the beginning, a free open source tool for the bug bounty community.**

It is named after the Kalenjin name for Thoth, the finder and recorder in the
Egyptian stories Herodotus wrote about. The tool only reads what companies
publish on purpose. No scans, no probes, no reports, no secrets in the site.

Public site: https://taunet.pages.dev
Source: https://github.com/llakterian/taunet
License: MIT. Contributions and forks are welcome.

**A passive intelligence tool for bug bounty work.** It watches public
information, policy pages, security.txt files, forum posts, audit reports,
commit diffs. And tells you when a new paying program forms or an existing one
adds fresh attack surface. It **only READS** what companies published on
purpose. It never scans, never probes, never touches a live target, and never
files a report.

- **Passive by design** (A0.1): outbound calls limited to public APIs, RSS/Atom,
  published `/.well-known/security.txt`, public repo metadata, public RPC read
  calls and local forks. No port scans, no fuzzing, no auth bypass, no writes.
- **No auto-filing** (A0.2): the tool surfaces candidates; a human or a review
  agent decides. Every program alert carries the A5 GATE CHECK.
- **Respects rate limits** (A0.3): per-module limiter + exponential backoff,
  identified with `Taunet/1.0 (+contact: cheruiyootsambu@gmail.com)`.
- **Secrets in env only** (A0.4): `taunet.toml` holds no secrets.
- **Fail loud, run quiet** (A0.5): a broken scraper raises `SourceDegraded`, never
  crashes the run, never silently returns empty.

## Layout

```
taunet/
├─ core/        db.py, state.py, diff.py, rank.py, gate.py, alert.py, mcp.py,
│               events.py (snapshots, change feed, eligibility gates)
├─ sources/     github_policy, security_txt, governance, audit_reports,
│               platforms, mantis_mcp, scope_commits, secret_scan,
│               deploys, news, bounty_index, feed_watch, _http.py
├─ taunet.toml   checked-in config, no secrets
├─ cli.py       command-line entrypoint
tests/  fixtures/  digests/
```

SQLite tables: `programs`, `scopes`, `scope_changes`, `policies`, `secret_hits`,
`alerts`, `runs`, `state`, `security_news`, plus `feed_items`, `change_feed` and
`snapshots` for the Phase 1 event model.

## Setup (once)

1. Python 3.11+ and (optional, for secret_scan) `pip install trufflehog`.
2. Edit `taunet/taunet.toml` and fill in your watchlists. The config lives inside
   the package. `TAUNET_CONFIG` overrides the path if you keep a private
   copy elsewhere.
3. Export secrets (never in the toml):
   ```bash
   export GITHUB_TOKEN=...            # read-only GitHub PAT (code search)
   export TELEGRAM_BOT_TOKEN=...      # for `digest --send`
   export TELEGRAM_CHAT_ID=...
   ```
4. `python -m taunet.cli run` once, then `python -m taunet.cli digest`.
   (Or `./taunet run`, `./taunet digest`.)

## Daily usage

- `python -m taunet.cli run`: pull all feeds.
- `python -m taunet.cli digest`: print today's summary.
- `python -m taunet.cli digest --send`: also deliver via Telegram.
- `python -m taunet.cli programs --new --since 7`
- `python -m taunet.cli scopes --changed`
- `python -m taunet.cli gate <program_id>`: print the A5 filing-gate checklist.
- `python -m taunet.cli import programs.csv`: seed the durable baseline.
- `python -m taunet.cli serve-mcp --port 8765`: MCP server for an agent fleet.
- `python -m taunet.cli serve-ui --port 8766`: local read only web dashboard at
  `http://127.0.0.1:8766`, styled from the Rare UI and EasyUI token set.
- `python -m taunet.cli vacuum`: weekly VACUUM.
- `python -m taunet.cli list-sources`

Scheduling: two automations are registered in this workspace. One polls every
15 minutes with `python3 -m taunet.cli run` to `/tmp/opencode/taunet_run.log`.
The other writes a dated digest to `digests/YYYY-MM-DD.txt` at 05:00 UTC
(08:00 EAT). If you move the project, update or recreate those two jobs.

## Phase 1: fast new-program detection

`feed_watch` polls four public RSS feeds every 15 minutes:

- `https://bountyindex.in/feed.xml` and `whats-new.xml`
- `https://bountyhunte.rs/programs/feed.xml` and `changes/feed.xml`

Items land in `feed_items` with the upstream `pubDate`. New programs become
`programs` rows with `launch_date` set from that date, so freshness reflects the
real launch rather than our first sighting. Titles are normalized across feeds
so one program is tracked once. Every feed program is marked `unverified` in
the digest until a primary platform page confirms it. Change events go to
`change_feed`; snapshots in `snapshots` stop repeat alerts for unchanged data.

Eligibility is a hard gate, not a soft score: `kyc_required`, `filing_fee`,
`geo_restricted` and explicit `safe_harbor=0` drop a program to score 0.
The remaining score blends freshness, payout, skill fit, low competition and
scope growth, with a small boost for programs launched within seven days.

To add the authenticated fast path, set `BOUNTYHUNTE_TOKEN` from a free token
at bountyhunte.rs Settings, then add a direct adapter using the `?since=`
incremental sync endpoint. A GitHub token still unlocks `github_policy`,
`scope_changelog`, `scope_commits` and `oss_fuzz_signal`.

## Building blocks

- **Sources** each live in one file under `taunet/sources/`, register with the
  `@source("name")` decorator, and own their tests + fixtures.
- **Ranking**: eligibility gates first, then
  `0.35*freshness + 0.20*log10(reward+1)/6 + 0.20*fit + 0.15*low_competition +
  0.10*scope_growth`, with a 0.8 multiplier for unverified feed items and a
  0.05 boost for launches inside seven days.
- **Filing gate** (A5): every program alert ships with a checklist that must
  pass before any hunt or report, scope re-fetch, intended-behaviour check,
  no privileged role, unit identity check on >=10 samples, duplicate review.
- **Digest** (A6): `TAUNET <date> | n new programs, n scope changes` with
  scored targets, SECRET HIT and SOURCE DEGRADED lines.
- **Two tracks**: only real bug-bounty targets live in the `programs` table and
  are ever ranked or surfaced as huntable programs. Security-news headlines sit
  in a separate `security_news` reading thread, shown under "SECURITY NEWS" in
  the digest (and via the MCP `recent_news` tool). News is reading, never a
  target.

### Researcher profile

`researcher.toml` holds jurisdiction, timezone, languages, payment rails, fit
tags and a penalty block. Reachability is a badge and a score penalty, never a
filter, so another researcher with a different jurisdiction sees different
badges from the same data.

### Two dates, both stored

`launch_date` comes from the upstream feed. `first_indexed_at` is when Taunet
first saw the program. Freshness uses the launch date and says which one it used,
so a backfilled old program never reads as fresh.

### Policy archival

`policy_archive` stores every version of a program's policy page with its
machine readable `dateModified`, the HTTP body hash and the fetch time, then
diffs the visible text. When an exclusion clause appears for the first time, the
digest and the site raise a POLICY CLAUSE CHANGES line. That is the record that
decides a payout dispute.

### Class and payment reachability

`reward_class` is PAID, VDP or UNKNOWN, where a missing figure is UNKNOWN and
not VDP. `payment_reachability` is REACHABLE, RESTRICTED or UNKNOWN, derived
from the payout currency, the platform and the profile. Ruble programs are
RESTRICTED for a Kenya researcher and still fully listed.

## Testing

```
cd taunet
python3 -m pytest -q
```

## Golden rules

1. Look, never touch.
2. Read the rules page before every hunt; scope changes without notice.
3. Never file just because the tool suggested a target.
4. Check units on ten real examples before claiming a maths bug.
5. Keep your tokens secret: they open *your* accounts, not the targets'.

## License / owner

Developed by **Cheru Sambu** (moniker: **llakterian**, GitHub: `llakterian`).
Owner: llakterian (TrioLink Ltd). Contact: cheruiyootsambu@gmail.com.