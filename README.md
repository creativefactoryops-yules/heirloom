# Heirloom — repo-estate reconciler

Heirloom keeps a GitHub account's repository sprawl legible. It clusters the
account's repos into **lineages** (families of the same project), elects a
**live head** per family, and emits **KEEP / MERGE-INTO-HEAD / ARCHIVE / DELETE**
verdicts with the reasoning attached. It runs as a weekly GitHub Action that
files exactly **one issue** — and only when the estate actually changed.

> **Advisory only — this is a hard guarantee about the tool.** Heirloom only
> ever performs read-only `GET` requests against the GitHub REST API: it never
> archives, merges, deletes, renames or modifies any repository or its
> settings, and it files nothing. The one write anywhere in this repository is
> the companion Action's **single weekly issue** — created with `gh` exactly as
> the design calls for — and it touches issues, never repository content.
> Every verdict is a recommendation for the owner; nothing is executed. The
> same guarantee is printed in the header of every report the tool produces.

## Install

None. Heirloom is Python **3.12** stdlib only (`urllib.request`, `json`,
`argparse`, `dataclasses`, `difflib`, `datetime` plus stdlib helpers) — no pip,
no venv, no dependencies. It also runs unchanged on Python 3.10+ (developed and
tested on 3.11; the Action uses 3.12).

## Usage

```bash
python -m heirloom audit --owner <user> [--dry-run] [--include-private] [--json PATH] [--md PATH]
```

- `--md PATH` — write the markdown report (default: stdout; `-` = stdout)
- `--json PATH` — write the machine-readable model (includes the per-repo score
  breakdown so every verdict is auditable, never a bare label)
- `--dry-run` — marks the report as a dry run (the audit is read-only in every
  mode; nothing is filed or executed)
- `--include-private` — when the token identity differs from `--owner`, also
  include that owner's private repos visible to the token via collaboration

Token discovery: `GITHUB_TOKEN` → `GH_TOKEN` → `gh auth token` (subprocess).
The token is **never printed or logged**. Without a token Heirloom falls back
to unauthenticated **public-only** mode and says so in the report header —
private repos are then simply missing, never guessed. When the token belongs to
`--owner`, the full estate (public + private) is audited.

Example (first live audit of this account, 2026-12-04):

```console
$ python -m heirloom audit --owner creativefactoryops-yules --json estate.json --md estate.md
heirloom: 68 repos · 12 families + 39 strays · KEEP 38 / MERGE 12 / ARCHIVE 17 / DELETE 1
heirloom: wrote estate.md, estate.json
heirloom: advisory only — nothing was executed against GitHub.
```

(67 repos at the first pass; the count grew by one when Heirloom's own public
repo was created mid-session — the audit now watches itself.)

## How it works

**Clustering (union-find, any ONE signal merges two repos):**

1. **Identical normalised stem** — names are lowercased; trailing `-`/`_`/`.`
   and suffix tokens are stripped: `_fixed -merged -live -v1 -v2 -vN -2 -3
   _files -apk -web -app -deploy-* -ai-<uuid-ish> .html`, plus a trailing
   `-<4–6 char alnum id>` that contains a digit and a letter (so real words
   like `della-squad` survive, but `logocraft-ai-9254d` → `logocraft`).
   Families are emitted sorted by size (desc).
2. **Shared content identity** — identical tree SHA or HEAD commit SHA on the
   default branch (fetched once per repo, cached, failures tolerated).
3. **Name similarity** — `difflib.SequenceMatcher` ratio ≥ 0.8 on the stems, or
   token-overlap (overlap coefficient |A∩B|/min(|A|,|B|)) ≥ 0.8 on the stems'
   token sets.

Guards baked into the normaliser: uuid-ish ids (`-ai-9254d`, `-a1b2c`) must
contain a digit, so real words (`della-squad`, `focus-fairy-buddy`,
`della-ai-squad`) survive; numeric suffixes are 1–2 digits (`-2`, `-3`, `-12`),
so year-like tails (`estate-2026`) keep their shape. The digit requirement in
the trailing-id rule is deliberate: without it `stitch-desk` would normalise
to `stitch`, and its one-token stem would contain `stitch-upholstery`'s token
set — falsely merging the explicitly-separate upholstery product into the
stitchdesk family via signal (c).

**Head election (max 100):**

| factor | points | rule |
|---|---|---|
| pushed_at recency | 40 | ≤30d: 40 · ≤90d: 30 · ≤180d: 20 · ≤365d: 10 · else 0 |
| has README | 10 | `/readme` answers 200 |
| has CI workflow | 15 | `.github/workflows` exists and is non-empty |
| commits last 90d | 20 | `20 × min(1, commits/10)` (count read capped at 300) |
| non-trivial size | 10 | ≥1000 KB: 10 · ≥100 KB: 4 · else 0 |
| default branch `main` | 5 | |

Highest score wins; ties break on newer `pushed_at`, then name. The breakdown is
emitted per repo in `estate.json`.

**Verdicts (every one carries a `reason` string):**

- family **head** → `KEEP`
- member within 90 days of the head and pushed earlier → `MERGE-INTO-HEAD`
  (the gap in days is noted in the reason)
- member idle >180d **and** no README → `DELETE` (abandoned scaffold)
- everything else in a family → `ARCHIVE`
- a **private repo is never recommended DELETE** — it degrades to `ARCHIVE`
  with the withholding stated in the reason
- a singleton family with recent pushes → `KEEP`

Rules are evaluated in the listed order: a member that matches BOTH the 90-day
merge window and the abandoned-scaffold pattern **merges** rather than deletes
(consolidation wins over demolition when the family is merely dormant). And a
repo whose README status or push date is **unverified** (fetch failure) is
never recommended DELETE either — absent evidence never becomes delete
evidence; it degrades to `ARCHIVE` with "status unverified" in the reason.

**Risk checks (Risks section, each with a severity):** public/private leak
probe (repos sharing a tree SHA across visibility → HIGH), collision twins (a
repo named `stem-` → MEDIUM), rebuild churn (family of 3+ all created within
30d of each other → MEDIUM), bulk-scaffold burst (3+ repos created within 120s
→ LOW/MEDIUM), dominant branch drift (default branch ≠ `main` → LOW), stale
private repos (private, idle >180d → LOW).

## Example output (excerpt from the first live audit)

```markdown
### Family `stitchdesk` — 5 repos — head `stitchdesk-merged`

_Merged by: stitchdesk ↔ stitchdesk-app: identical stem; stitch-desk ↔
stitchdesk: name-ratio 0.95_

| repo | private | default branch | last push | score | verdict | reason |
|------|---------|----------------|-----------|-------|---------|--------|
| [`stitch-desk`](…) | no | main | 2026-11-06 | 79 | **MERGE-INTO-HEAD** | pushed 4d before the head (within the 90d merge window) — merge any unique work into stitchdesk-merged |
| [`stitchdesk-merged`](…) | no | main | 2026-11-11 | 85 | **KEEP** | elected head of family — score 85/100 (recency 40, readme 10, ci 0, commits90d 20, size 10, main 5) |

- **MEDIUM · collision twins in family `veritex`** — the `veritex` family
  contains `veritex-` — a name that is just the stem plus a bare trailing `-`
  (collision copy), usually an accidental re-creation of the same repo.
```

## Weekly GitHub Action

`.github/workflows/estate.yml` runs every **Monday 13:00 UTC** plus manual
`workflow_dispatch` (input `dry_run`, default `true`). Steps: checkout →
Python 3.12 → `python -m heirloom audit --owner ${{ github.repository_owner }}
--json estate.json --md estate.md` → **diff against the previously committed
`estate.json`** → only if the diff is non-empty, open exactly **one** issue
titled `Estate — <YYYY-MM-DD>` containing the markdown report (via `gh` CLI
with `GITHUB_TOKEN`). With `dry_run=true` the issue step is skipped and prints
what it **would** have filed. Silent weeks stay silent: after a real (non-dry)
run the workflow commits the refreshed `estate.json`/`estate.md` baseline back
to the default branch, so the next run diffs against the new normal.

One deliberate nuance in the diff step: the comparison filters the fields that
roll week over week even for an unchanged estate — `generated_at`, the
per-repo score (idle-day counts), verdict reasons (day counts) and transient
fetch notes. A raw byte-diff of `estate.json` would be non-empty every single
week from the timestamp alone, which would file an issue every Monday and
break "silent weeks stay silent". The filtered diff still moves on everything
semantic: repo additions/removals, family membership, head flips, verdict
changes, risk changes.

Setup:

1. The committed `estate.json` + `estate.md` in this repo are the diff baseline
   (already included).
2. The Actions-provided `GITHUB_TOKEN` is repo-scoped and cannot list your other
   private repos — the Action then audits public repos only and says so in the
   report. For the full estate, add a classic PAT with `repo` (read) scope as
   the `HEIRLOOM_TOKEN` secret; the workflow prefers it automatically. **But
   note:** with `HEIRLOOM_TOKEN` set, the weekly issue (filed in this public
   repo, publicly readable) would list your private repos and their metadata —
   either accept that, run the Action public-only (the default), or make this
   repo private.
3. The baseline commit-back needs the repo's Actions workflow permissions set
   to "Read and write" (Settings → Actions → General → Workflow permissions);
   if the push is refused, the issue is still filed and a warning is printed.

**Published with a credential that lacks the `workflow` scope?** GitHub refuses
any push that introduces `.github/workflows/*` from such tokens, so this repo
ships the byte-identical workflow parked at `docs/estate-action.yml`. Paste it
once into `.github/workflows/estate.yml` via the web UI (Settings → Actions
already on; Add file → Create new file) and the weekly cadence is live.

## Limits (honest)

- **Name-based clustering is a heuristic.** Semantic siblings with unrelated
  names (e.g. an ADHD-tools group: `mochi.adhd` vs `focus-fairy-buddy`) stay
  separate strays — only the three signals above merge repos. In the first
  live audit the whole estate contained exactly one shared tree SHA pair, so
  most clustering came from names.
- **Tree-SHA matching needs extra API reads** (one branches call per repo, plus
  README/CI/commit reads) and may be rate-limited: unauthenticated runs get
  60 req/h and will degrade — the report header carries a degradation note
  when that happens. Authenticated runs use ~5 requests per repo.
- **It does not inspect code semantics** — a fork's content, vendored copies or
  renamed-but-same projects are only caught via tree SHAs or name similarity.
- `pushed_at` proxies for activity; commit counts cap at 300 per 90d window.
- Empty repositories have no default-branch head/tree, so the SHA signal is
  unavailable for them (noted per repo).
- The committed baseline (`estate.json`) lists private repo names and
  metadata — making THIS repo public (as it is) publishes that inventory to
  anyone who looks; the weekly issue has the same exposure when run with
  `HEIRLOOM_TOKEN`.
- Auditing an owner other than the token identity lists that owner's public
  repos only (plus, with `--include-private`, private repos you collaborate
  on) — another account's private repos are not enumerable, by design.
- Repo listing pagination is capped at 50 pages (5,000 repos) per endpoint.
- The bulk-scaffold burst check keys on `created_at`, not `pushed_at`: a cohort
  bulk-pushed in one window but created weeks apart does not fire it (this
  account's "June 1 scaffolds" were created in April and pushed in one
  15-second window, so they correctly do not fire it).

## Development

```bash
python -m unittest discover   # 36 tests: cluster, score, report
```

Layout: `heirloom/fetch.py` (REST + rate-limit handling), `heirloom/cluster.py`
(normaliser + union-find), `heirloom/score.py` (election + verdicts + risks),
`heirloom/report.py` (markdown/JSON emitters), `heirloom/cli.py` (argparse).

Heirloom is advisory only. The author runs it, reads the issue, and decides.
