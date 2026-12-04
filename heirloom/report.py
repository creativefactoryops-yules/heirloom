"""Markdown and JSON emitters for the Heirloom estate report."""

from __future__ import annotations

import json

from . import __version__
from .score import ARCHIVE, DELETE, KEEP, MERGE

ADVISORY_NOTE = (
    "Heirloom is advisory only — it never executes anything against GitHub. "
    "No repository is archived, merged or deleted by this tool; every verdict below is a "
    "recommendation with its reasoning attached."
)


def _fmt_date(value) -> str:
    return (value or "")[:10] or "—"


def _esc(text) -> str:
    return str(text).replace("|", "\\|")


def repo_json(repo: dict) -> dict:
    """Machine-readable view of one repo, including the full score breakdown."""
    return {
        "name": repo.get("name"),
        "full_name": repo.get("full_name"),
        "html_url": repo.get("html_url"),
        "private": bool(repo.get("private")),
        "archived": bool(repo.get("archived")),
        "fork": bool(repo.get("fork")),
        "default_branch": repo.get("default_branch"),
        "created_at": repo.get("created_at"),
        "pushed_at": repo.get("pushed_at"),
        "size_kb": repo.get("size"),
        "stem": repo.get("heirloom_stem"),
        "family": repo.get("heirloom_family"),
        "is_head": bool(repo.get("heirloom_is_head")),
        "head_sha": repo.get("heirloom_head_sha"),
        "tree_sha": repo.get("heirloom_tree_sha"),
        "has_readme": repo.get("heirloom_has_readme"),
        "has_ci": repo.get("heirloom_has_ci"),
        "commits_90d": repo.get("heirloom_commits_90d"),
        "score": repo.get("heirloom_score", {}),
        "verdict": repo.get("heirloom_verdict"),
        "verdict_reason": repo.get("heirloom_verdict_reason"),
        "notes": repo.get("heirloom_notes") or [],
    }


def build_state(owner, token_mode, dry_run, analysis, risks, now, fetch_notes=None) -> dict:
    """Assemble the full machine-readable estate model."""
    repos = analysis.repos
    verdicts = [r.get("heirloom_verdict") for r in repos]
    counts = {
        "total_repos": len(repos),
        "families": len(analysis.families),
        "strays": len(analysis.strays),
        "heads": len(analysis.families),
        "keep": verdicts.count(KEEP),
        "merge_into_head": verdicts.count(MERGE),
        "archive": verdicts.count(ARCHIVE),
        "delete": verdicts.count(DELETE),
        "private": sum(1 for r in repos if r.get("private")),
        "public": sum(1 for r in repos if not r.get("private")),
    }
    return {
        "tool": "heirloom",
        "version": __version__,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "owner": owner,
        "token_mode": token_mode,
        "dry_run": bool(dry_run),
        "advisory_only": True,
        "advisory_note": ADVISORY_NOTE,
        "counts": counts,
        "families": [
            {
                "id": fam["id"],
                "stem": fam["stem"],
                "head": fam["head"],
                "size": fam["size"],
                "members": fam["members"],
                "merged_by": fam["merge_signals"],
            }
            for fam in analysis.families
        ],
        "strays": [r.get("name") for r in analysis.strays],
        "repos": [repo_json(r) for r in repos],
        "risks": risks,
        "fetch_notes": list(fetch_notes or []),
    }


def render_json(state: dict) -> str:
    return json.dumps(state, indent=2, ensure_ascii=False) + "\n"


_FINGERPRINT_REPO_FIELDS = (
    "name",
    "private",
    "archived",
    "fork",
    "default_branch",
    "created_at",
    "pushed_at",
    "stem",
    "family",
    "is_head",
    "verdict",
)


def render_fingerprint(state: dict) -> str:
    """Byte-stable projection of the estate for change detection.

    Excludes everything that rolls week over week (generated_at, score points,
    verdict reasons with idle-day counts, fetch notes, dry_run, token mode),
    so an UNCHANGED estate yields an identical file. The weekly Action diffs
    this file — diffing raw estate.json would fire an issue every week purely
    from the timestamp. Verdict flips, repo additions/removals, family and
    risk changes DO move the fingerprint.
    """
    fingerprint = {
        "tool": "heirloom",
        "fingerprint_version": 1,
        "owner": state["owner"],
        "counts": state["counts"],
        "families": [
            {"stem": f["stem"], "head": f["head"], "members": f["members"]}
            for f in state["families"]
        ],
        "strays": state["strays"],
        "repos": [{k: r.get(k) for k in _FINGERPRINT_REPO_FIELDS} for r in state["repos"]],
        "risks": [
            {"id": r["id"], "severity": r["severity"], "title": r["title"], "repos": r["repos"]}
            for r in state["risks"]
        ],
    }
    return json.dumps(fingerprint, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def _repo_row(repo: dict) -> str:
    """One markdown table row. ``repo`` is a repo_json() dict (from state['repos'])."""
    name = repo.get("name", "?")
    url = repo.get("html_url") or ""
    label = f"`{name}`" + (" *(archived)*" if repo.get("archived") else "")
    cell = f"[{label}]({url})" if url else label
    private = "yes" if repo.get("private") else "no"
    branch = repo.get("default_branch") or "—"
    score = repo.get("score", {}).get("total", 0)
    verdict = repo.get("verdict", "")
    reason = repo.get("verdict_reason", "")
    return (
        f"| {cell} | {private} | {_esc(branch)} | {_fmt_date(repo.get('pushed_at'))} "
        f"| {score} | **{_esc(verdict)}** | {_esc(reason)} |"
    )


_TABLE_HEADER = (
    "| repo | private | default branch | last push | score | verdict | reason |",
    "|------|---------|----------------|-----------|-------|---------|--------|",
)


def render_markdown(state: dict) -> str:
    """Render estate.md — header + counts, one section per family, strays, risks."""
    counts = state["counts"]
    by_name = {r["name"]: r for r in state["repos"]}
    lines: list = []

    lines.append(f"# Repository estate — {state['owner']}")
    lines.append("")
    lines.append(
        f"_Generated {state['generated_at']} by Heirloom {state['version']} · "
        f"token mode: {state['token_mode']}_"
    )
    if state.get("dry_run"):
        lines.append("")
        lines.append("_Dry run — report only; nothing is filed or executed (the audit is read-only in every mode)._")
    lines.append("")
    lines.append(f"> **Advisory only.** {ADVISORY_NOTE}")
    lines.append("")
    lines.append(
        f"**Totals:** {counts['total_repos']} repos · {counts['families']} families "
        f"({counts['total_repos'] - counts['strays']} repos in families) + {counts['strays']} strays · "
        f"{counts['heads']} heads · KEEP {counts['keep']} · MERGE-INTO-HEAD {counts['merge_into_head']} · "
        f"ARCHIVE {counts['archive']} · DELETE {counts['delete']} · "
        f"private {counts['private']} / public {counts['public']}"
    )
    for note in state.get("fetch_notes") or []:
        lines.append("")
        lines.append(f"> ⚠ {note}")
    lines.append("")

    lines.append("## Families")
    lines.append("")
    if not state["families"]:
        lines.append("No multi-repo lineages found — every repo is a stray.")
        lines.append("")
    for fam in state["families"]:
        lines.append(
            f"### Family `{fam['stem']}` — {fam['size']} repos — head `{fam['head']}`"
        )
        lines.append("")
        sigs = fam.get("merged_by") or []
        if sigs:
            shown = "; ".join(
                f"{_esc(s['pair'][0])} ↔ {_esc(s['pair'][1])}: {', '.join(s['signals'])}"
                for s in sigs[:8]
            )
            more = f" (+{len(sigs) - 8} more)" if len(sigs) > 8 else ""
            lines.append(f"_Merged by: {shown}{more}_")
            lines.append("")
        lines.extend(_TABLE_HEADER)
        for name in fam["members"]:
            repo = by_name.get(name)
            if repo:
                lines.append(_repo_row(repo))
        lines.append("")

    lines.append("## Strays (unclustered singletons)")
    lines.append("")
    if not state["strays"]:
        lines.append("No strays — every repo belongs to a family.")
    else:
        strays = sorted(
            (by_name[n] for n in state["strays"]),
            key=lambda r: r.get("pushed_at") or "",
            reverse=True,
        )
        lines.extend(_TABLE_HEADER)
        for repo in strays:
            lines.append(_repo_row(repo))
    lines.append("")

    lines.append("## Risks")
    lines.append("")
    risks = state.get("risks") or []
    if not risks:
        lines.append("No risks detected.")
    else:
        for risk in risks:
            lines.append(f"- **{risk['severity']} · {risk['title']}** — {_esc(risk['detail'])}")
    lines.append("")
    lines.append(
        f"_Heirloom {state['version']} · advisory output only · generated {state['generated_at']}_"
    )
    lines.append("")
    return "\n".join(lines)
