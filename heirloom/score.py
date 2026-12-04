"""Head election, verdicts, and risk checks.

Scoring (max 100, breakdown emitted per repo so every verdict is auditable):

    pushed_at recency   40   (<=30d: 40  <=90d: 30  <=180d: 20  <=365d: 10  else 0)
    has README          10
    has CI workflow     15   (.github/workflows present)
    commits last 90d    20   (20 * min(1, commits/10); count read capped at 300)
    non-trivial size    10   (>=1000 KB: 10  >=100 KB: 4  else 0)
    default branch main  5

Head = highest score; ties broken by newer pushed_at, then name.
Verdicts (see ``verdict_for``): head -> KEEP; member within 90d of the head and
older -> MERGE-INTO-HEAD (gap noted); member with no commits in 180d and no
README -> DELETE (abandoned scaffold); everything else -> ARCHIVE. A private
repo is never recommended DELETE. A singleton family with recent pushes -> KEEP.

Everything here is ADVISORY: nothing is ever executed against GitHub.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

KEEP = "KEEP"
MERGE = "MERGE-INTO-HEAD"
ARCHIVE = "ARCHIVE"
DELETE = "DELETE"

STALE_DELETE_DAYS = 180  # no commits in 180d + no README => abandoned scaffold
MERGE_WINDOW_DAYS = 90  # member lagging the head by <= 90d => merge into head


def parse_iso(value):
    """Parse a GitHub ISO-8601 timestamp ("2026-11-11T15:21:33Z") to aware datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None


def days_since(moment, now: datetime):
    """Whole days between now and a moment (ISO string or datetime); None if unknown."""
    dt = parse_iso(moment)
    if dt is None:
        return None
    return max(0, (now - dt).days)


def score_repo(repo: dict, now: datetime) -> dict:
    """Score breakdown for one repo (weights documented in the module docstring)."""
    idle = days_since(repo.get("pushed_at"), now)
    if idle is None:
        recency = 0
    elif idle <= 30:
        recency = 40
    elif idle <= 90:
        recency = 30
    elif idle <= 180:
        recency = 20
    elif idle <= 365:
        recency = 10
    else:
        recency = 0

    commits = int(repo.get("heirloom_commits_90d") or 0)
    commits_pts = round(20 * min(1.0, commits / 10.0))
    size_kb = int(repo.get("size") or 0)
    size_pts = 10 if size_kb >= 1000 else (4 if size_kb >= 100 else 0)

    breakdown = {
        "recency": recency,
        "readme": 10 if repo.get("heirloom_has_readme") is True else 0,
        "ci": 15 if repo.get("heirloom_has_ci") is True else 0,
        "commits_90d": commits_pts,
        "size": size_pts,
        "main_branch": 5 if repo.get("default_branch") == "main" else 0,
    }
    breakdown["total"] = sum(breakdown.values())
    breakdown["days_idle"] = idle
    breakdown["commits_90d_count"] = commits
    return breakdown


def elect_head(members: list, scores: dict) -> dict:
    """Highest score wins; ties break on newer pushed_at, then name."""

    def sort_key(repo: dict):
        total = scores[repo["name"]]["total"]
        pushed = parse_iso(repo.get("pushed_at"))
        ts = pushed.timestamp() if pushed else 0.0
        return (-total, -ts, repo["name"].lower())

    return sorted(members, key=sort_key)[0]


def verdict_for(repo: dict, family_size: int, head: dict | None, head_score: dict | None, score: dict):
    """(verdict, reason) for one repo, given its family context. Never mutates.

    Rules are evaluated in the spec's listed order: head KEEP, then the
    90-day MERGE window, then the abandoned-scaffold DELETE, then ARCHIVE.
    A repo whose README status or push date is UNVERIFIED (fetch failure),
    like a private repo, is never recommended DELETE — absent evidence
    never becomes delete evidence.
    """
    name = repo.get("name", "?")
    idle = score.get("days_idle")
    idle_txt = f"{idle}d" if idle is not None else "unknown"
    readme = repo.get("heirloom_has_readme")  # True / False / None (unverified)

    if family_size <= 1 or head is None:
        # singleton family
        if idle is not None and idle <= STALE_DELETE_DAYS:
            return KEEP, f"singleton family with recent pushes — last push {idle_txt} ago"
        if idle is None:
            return ARCHIVE, "singleton with an unknown push date — status unverified, DELETE not recommended"
        if repo.get("private"):
            return ARCHIVE, (
                f"stale singleton (idle {idle_txt}) — private repo, DELETE withheld "
                "(a private repo is never recommended DELETE)"
            )
        if readme is False:
            return DELETE, (
                f"abandoned scaffold: no commits in {STALE_DELETE_DAYS}d+ (idle {idle_txt}), no README"
            )
        if readme is True:
            return ARCHIVE, f"stale singleton (idle {idle_txt}) but has a README — not an abandoned scaffold"
        return ARCHIVE, (
            f"stale singleton (idle {idle_txt}); README status unverified — DELETE not recommended"
        )

    if name == head.get("name"):
        return KEEP, (
            f"elected head of family — score {score['total']}/100 "
            f"(recency {score['recency']}, readme {score['readme']}, ci {score['ci']}, "
            f"commits90d {score['commits_90d']}, size {score['size']}, main {score['main_branch']})"
        )

    head_pushed = parse_iso(head.get("pushed_at"))
    my_pushed = parse_iso(repo.get("pushed_at"))
    gap = (head_pushed - my_pushed).days if (head_pushed and my_pushed) else None

    # spec rule order: the merge window is evaluated before the stale-DELETE
    # rule, so a member lagging a dormant head by <= 90d merges, not deletes.
    if gap is not None and 0 <= gap <= MERGE_WINDOW_DAYS:
        return MERGE, (
            f"pushed {gap}d before the head (within the {MERGE_WINDOW_DAYS}d merge window) — "
            f"merge any unique work into {head.get('name')}"
        )

    if idle is not None and idle > STALE_DELETE_DAYS:
        if readme is False:
            if repo.get("private"):
                return ARCHIVE, (
                    f"stale scaffold (idle {idle_txt}, no README) — private repo, DELETE withheld "
                    "(a private repo is never recommended DELETE)"
                )
            return DELETE, (
                f"abandoned scaffold: no commits in {STALE_DELETE_DAYS}d+ (idle {idle_txt}), no README"
            )
        readme_note = (
            "but has a README — not an abandoned scaffold"
            if readme is True
            else "README status unverified — DELETE not recommended"
        )
        behind = (
            f", {gap}d behind the head, beyond the {MERGE_WINDOW_DAYS}d merge window"
            if gap is not None and gap > MERGE_WINDOW_DAYS
            else ""
        )
        return ARCHIVE, f"dormant {idle_txt} — {readme_note}{behind}"

    if gap is not None and gap < 0:
        return ARCHIVE, (
            f"pushed {abs(gap)}d after the head but lost the election "
            f"(score {score['total']} vs {head_score['total'] if head_score else '?'}) — "
            "review which repo should lead this family"
        )
    if gap is not None:
        return ARCHIVE, f"dormant {idle_txt} — {gap}d behind the head, beyond the {MERGE_WINDOW_DAYS}d merge window"
    return ARCHIVE, f"family member; push dates unavailable (idle {idle_txt})"


@dataclass
class Analysis:
    families: list = field(default_factory=list)  # [{id, stem, head, size, members, merge_signals}]
    strays: list = field(default_factory=list)  # singleton repo dicts
    repos: list = field(default_factory=list)  # all repo dicts, scored + verdicted


def analyse(result, now: datetime) -> Analysis:
    """Score every repo, elect heads, attach verdicts. Mutates the repo dicts."""
    for repo in result.repos:
        repo["heirloom_stem"] = result.stems.get(repo.get("name", ""), "")
        repo["heirloom_score"] = score_repo(repo, now)

    family_infos = []
    for fam in result.families:
        members = fam.members
        scores = {m["name"]: m["heirloom_score"] for m in members}
        head = elect_head(members, scores)
        for m in members:
            m["heirloom_family"] = fam.id
            m["heirloom_is_head"] = m is head
            verdict, reason = verdict_for(
                m, len(members), head, head["heirloom_score"], m["heirloom_score"]
            )
            m["heirloom_verdict"] = verdict
            m["heirloom_verdict_reason"] = reason
        family_infos.append(
            {
                "id": fam.id,
                "stem": head["heirloom_stem"],
                "head": head["name"],
                "size": len(members),
                "members": [m["name"] for m in members],
                "merge_signals": fam.merge_signals,
            }
        )

    for stray in result.strays:
        stray["heirloom_family"] = None
        stray["heirloom_is_head"] = False
        verdict, reason = verdict_for(stray, 1, None, None, stray["heirloom_score"])
        stray["heirloom_verdict"] = verdict
        stray["heirloom_verdict_reason"] = reason

    return Analysis(families=family_infos, strays=result.strays, repos=result.repos)


def compute_risks(analysis: Analysis) -> list:
    """The six Heirloom risk checks, each {id, severity, title, detail, repos}."""
    repos = analysis.repos
    risks: list = []

    # -- public/private leak probe: identical tree SHA (or HEAD commit SHA), mixed visibility
    flagged_groups = set()
    for sha_key, label in (
        ("heirloom_tree_sha", "tree SHA"),
        ("heirloom_head_sha", "HEAD commit SHA"),
    ):
        by_sha: dict = {}
        for repo in repos:
            sha = repo.get(sha_key)
            if sha:
                by_sha.setdefault(sha, []).append(repo)
        for sha, group in by_sha.items():
            if len(group) < 2:
                continue
            priv = [r["name"] for r in group if r.get("private")]
            publ = [r["name"] for r in group if not r.get("private")]
            if not (priv and publ):
                continue
            names = frozenset(priv + publ)
            if names in flagged_groups:
                continue
            flagged_groups.add(names)
            risks.append(
                {
                    "id": "public_private_leak",
                    "severity": "HIGH",
                    "title": "public/private leak probe",
                    "detail": (
                        f"identical {label} `{sha[:10]}…` shared across visibility: "
                        f"private ({', '.join(sorted(priv))}) vs public ({', '.join(sorted(publ))}). "
                        "Same content on both sides means the private work is already public."
                    ),
                    "repos": sorted(priv + publ),
                }
            )

    # -- collision twins: a repo named stem + bare trailing '-'
    for fam in analysis.families:
        stem = fam["stem"]
        twins = [m for m in fam["members"] if m.lower() == stem + "-"]
        if twins:
            risks.append(
                {
                    "id": "collision_twins",
                    "severity": "MEDIUM",
                    "title": f"collision twins in family `{stem}`",
                    "detail": (
                        f"the `{stem}` family contains "
                        + ", ".join(f"`{t}`" for t in twins)
                        + " — a name that is just the stem plus a bare trailing `-` "
                        "(collision copy), usually an accidental re-creation of the same repo."
                    ),
                    "repos": twins,
                }
            )

    # -- rebuild churn: family of 3+ where every member was created within 30d of another
    members_by_family: dict = {}
    for repo in repos:
        if repo.get("heirloom_family"):
            members_by_family.setdefault(repo["heirloom_family"], []).append(repo)
    for fam in analysis.families:
        members = members_by_family.get(fam["id"], [])
        if len(members) < 3:
            continue
        times = [parse_iso(r.get("created_at")) for r in members]
        if any(t is None for t in times):
            continue

        def has_near(i: int) -> bool:
            return any(j != i and abs((times[j] - times[i]).days) <= 30 for j in range(len(times)))

        if all(has_near(i) for i in range(len(times))):
            risks.append(
                {
                    "id": "rebuild_churn",
                    "severity": "MEDIUM",
                    "title": f"rebuild churn in family `{fam['stem']}`",
                    "detail": (
                        f"all {len(members)} members were created within 30 days of another member "
                        f"(rebuild count {len(members)}) — the project was rebuilt repeatedly instead "
                        "of iterated: "
                        + ", ".join(f"`{r['name']}`" for r in members)
                    ),
                    "repos": [r["name"] for r in members],
                }
            )

    # -- bulk-scaffold burst: 3+ repos created within 120 seconds (estate-wide).
    # Repos are chained into sessions by consecutive 120s gaps; the risk fires
    # on the largest subset that fits inside ONE 120s window (the spec's
    # window) and reports that subset plus the session it belongs to, so the
    # stated span never exceeds the window the check actually used.
    timed = [(parse_iso(r.get("created_at")), r) for r in repos]
    timed = [(t, r) for t, r in timed if t is not None]
    timed.sort(key=lambda pair: pair[0])
    sessions: list = []
    current: list = []
    for item in timed:
        if current and (item[0] - current[-1][0]).total_seconds() > 120:
            sessions.append(current)
            current = []
        current.append(item)
    if current:
        sessions.append(current)
    for session in sessions:
        if len(session) < 3:
            continue
        best_i = best_j = 0
        i = 0
        for j in range(len(session)):
            while (session[j][0] - session[i][0]).total_seconds() > 120:
                i += 1
            if j - i > best_j - best_i:
                best_i, best_j = i, j
        window = session[best_i : best_j + 1]
        if len(window) < 3:
            continue
        span = int((window[-1][0] - window[0][0]).total_seconds())
        names = [r["name"] for _, r in window]
        session_span = int((session[-1][0] - session[0][0]).total_seconds())
        extra = len(session) - len(window)
        severity = "MEDIUM" if len(session) >= 6 else "LOW"
        detail = (
            f"{len(window)} repos created within {span}s (inside the 120s window) — "
            f"one bulk scaffolding session starting {window[0][1].get('created_at')}: "
            + ", ".join(f"`{nm}`" for nm in names)
        )
        if extra:
            detail += f" (+{extra} more in the same session, {session_span}s end to end)"
        risks.append(
            {
                "id": "bulk_scaffold_burst",
                "severity": severity,
                "title": "bulk-scaffold burst",
                "detail": detail,
                "repos": [r["name"] for _, r in session],
            }
        )

    # -- dominant branch drift: default branch is not main
    drifted = sorted(r["name"] for r in repos if (r.get("default_branch") or None) != "main")
    if drifted:
        shown = ", ".join(f"`{nm}`" for nm in drifted[:20])
        if len(drifted) > 20:
            shown += f" (+{len(drifted) - 20} more)"
        risks.append(
            {
                "id": "branch_drift",
                "severity": "LOW",
                "title": "dominant branch drift",
                "detail": (
                    f"{len(drifted)} repos default to a branch other than `main` "
                    f"(or have no default branch): {shown}."
                ),
                "repos": drifted,
            }
        )

    # -- stale private repos: private, not pushed in 180d
    stale = sorted(
        (r for r in repos if r.get("private") and (r.get("heirloom_score", {}).get("days_idle") or 0) > 180),
        key=lambda r: r["name"],
    )
    if stale:
        parts = ", ".join(f"`{r['name']}` ({r['heirloom_score']['days_idle']}d idle)" for r in stale)
        risks.append(
            {
                "id": "stale_private",
                "severity": "LOW",
                "title": "stale private repos",
                "detail": f"{len(stale)} private repos not pushed in 180d: {parts}.",
                "repos": [r["name"] for r in stale],
            }
        )

    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    risks.sort(key=lambda r: order.get(r["severity"], 3))
    return risks
