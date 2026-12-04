"""Unit tests for heirloom.report — markdown/JSON rendering of the estate model.

Regression guard: the markdown table rows must carry the REAL score, verdict
and reason (a past bug rendered them empty because _repo_row read the raw repo
keys instead of the repo_json shape).
"""

import json
import unittest
from datetime import datetime, timezone

from heirloom.cluster import cluster
from heirloom.report import build_state, render_fingerprint, render_json, render_markdown
from heirloom.score import analyse, compute_risks

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)


def mk(name, private=False, branch="main", pushed="2026-11-20T00:00:00Z",
       created="2026-06-01T23:49:00Z", size=1200, readme=True, ci=True,
       commits=5, tree=None, sha=None):
    return {
        "id": abs(hash(name)) % 10**9,
        "name": name,
        "full_name": f"creativefactoryops-yules/{name}",
        "html_url": f"https://github.com/creativefactoryops-yules/{name}",
        "private": private,
        "archived": False,
        "fork": False,
        "default_branch": branch,
        "created_at": created,
        "pushed_at": pushed,
        "size": size,
        "heirloom_has_readme": readme,
        "heirloom_has_ci": ci,
        "heirloom_commits_90d": commits,
        "heirloom_tree_sha": tree,
        "heirloom_head_sha": sha,
        "heirloom_notes": [],
    }


def build(repos):
    analysis = analyse(cluster(repos), NOW)
    return build_state("creativefactoryops-yules", "test mode", False, analysis,
                       compute_risks(analysis), NOW)


class TestMarkdown(unittest.TestCase):
    def test_rows_carry_real_score_verdict_reason(self):
        state = build([
            mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12),
            mk("fresh-app-old", pushed="2026-10-11T00:00:00Z", readme=True, commits=3),
            mk("loner", pushed="2026-11-01T00:00:00Z", readme=True, commits=1),
        ])
        md = render_markdown(state)
        self.assertIn("**KEEP**", md)
        self.assertIn("**MERGE-INTO-HEAD**", md)
        self.assertNotIn("****", md)  # empty verdict cell = the rendering bug
        self.assertIn("elected head of family", md)
        self.assertIn("45d before the head", md)
        for line in md.splitlines():
            if line.startswith("| [`") or line.startswith("| `"):
                cells = [c.strip() for c in line.strip("|").split("|")]
                self.assertEqual(len(cells), 7, line)
                self.assertNotEqual(cells[4], "0", f"score cell empty/zero: {line}")
                self.assertTrue(cells[5].strip("*"), f"empty verdict: {line}")
                self.assertTrue(cells[6], f"empty reason: {line}")

    def test_header_carries_counts_and_advisory_banner(self):
        state = build([mk("fresh-app", pushed="2026-11-25T00:00:00Z")])
        md = render_markdown(state)
        self.assertIn("# Repository estate — creativefactoryops-yules", md)
        self.assertIn("token mode: test mode", md)
        self.assertIn("Advisory only", md)
        self.assertIn("1 repos", md)

    def test_empty_estate_renders(self):
        state = build([])
        md = render_markdown(state)
        self.assertIn("No multi-repo lineages found", md)
        self.assertIn("No risks detected.", md)


class TestJson(unittest.TestCase):
    def test_state_round_trips_with_breakdown(self):
        state = build([
            mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12),
            mk("fresh-app-old", pushed="2026-10-11T00:00:00Z", readme=True, commits=3),
        ])
        data = json.loads(render_json(state))
        self.assertTrue(data["advisory_only"])
        self.assertEqual(data["counts"]["total_repos"], 2)
        self.assertEqual(data["counts"]["families"], 1)
        head = [r for r in data["repos"] if r["name"] == "fresh-app"][0]
        self.assertEqual(head["verdict"], "KEEP")
        self.assertIn("total", head["score"])
        self.assertEqual(head["score"]["total"], sum(
            head["score"][k] for k in ("recency", "readme", "ci", "commits_90d", "size", "main_branch")
        ))
        self.assertTrue(head["verdict_reason"])


class TestFingerprint(unittest.TestCase):
    def _state(self, repos, now):
        analysis = analyse(cluster(repos), now)
        return build_state("owner-x", "mode", False, analysis, compute_risks(analysis), now)

    def test_fingerprint_stable_when_estate_unchanged(self):
        # a week later, same repos, same buckets -> byte-identical fingerprint
        repos = [
            mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12),
            mk("loner", pushed="2026-11-01T00:00:00Z", readme=True, commits=1),
        ]
        later = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
        a = render_fingerprint(self._state([dict(r) for r in repos], NOW))
        b = render_fingerprint(self._state([dict(r) for r in repos], later))
        self.assertEqual(a, b)
        self.assertNotIn("generated_at", a)
        self.assertNotIn("score", a)

    def test_fingerprint_changes_when_estate_changes(self):
        repos = [mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12)]
        changed = [mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12),
                   mk("newcomer", pushed="2026-11-20T00:00:00Z")]
        a = render_fingerprint(self._state(repos, NOW))
        b = render_fingerprint(self._state(changed, NOW))
        self.assertNotEqual(a, b)


if __name__ == "__main__":
    unittest.main()
