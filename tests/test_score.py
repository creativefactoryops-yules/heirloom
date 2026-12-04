"""Unit tests for heirloom.score — head election, verdicts, risks."""

import unittest
from datetime import datetime, timedelta, timezone

from heirloom.cluster import cluster
from heirloom.score import analyse, compute_risks, score_repo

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


def analyse_repos(repos):
    return analyse(cluster(repos), NOW)


class TestHeadElection(unittest.TestCase):
    def test_head_election_picks_the_newer_repo(self):
        newer = mk("fresh-app", pushed="2026-11-25T00:00:00Z", readme=True, ci=True, commits=12, size=1500)
        older = mk("fresh-app-old", pushed="2026-04-10T00:00:00Z", readme=True, ci=True, commits=0, size=1500)
        analysis = analyse_repos([newer, older])
        self.assertEqual(len(analysis.families), 1)
        self.assertEqual(analysis.families[0]["head"], "fresh-app")
        by_name = {r["name"]: r for r in analysis.repos}
        self.assertTrue(by_name["fresh-app"]["heirloom_is_head"])
        self.assertEqual(by_name["fresh-app"]["heirloom_verdict"], "KEEP")
        self.assertNotEqual(by_name["fresh-app-old"]["heirloom_verdict"], "KEEP")

    def test_head_tiebreak_newer_push(self):
        a = mk("same-score-a", pushed="2026-11-25T00:00:00Z")
        b = mk("same-score-b", pushed="2026-11-20T00:00:00Z")
        # same stems? no — same-score-a vs same-score-b share prefix; ensure family:
        # token overlap {same, score, a} vs {same, score, b} = 2/3 -> no merge; force via tree
        a["heirloom_tree_sha"] = b["heirloom_tree_sha"] = "TT"
        analysis = analyse_repos([a, b])
        self.assertEqual(analysis.families[0]["head"], "same-score-a")

    def test_score_breakdown_sums(self):
        repo = mk("scored", pushed="2026-11-25T00:00:00Z", commits=12, size=1500)
        b = score_repo(repo, NOW)
        point_keys = ["recency", "readme", "ci", "commits_90d", "size", "main_branch"]
        self.assertEqual(b["total"], sum(b[k] for k in point_keys))
        self.assertLessEqual(b["total"], 100)
        self.assertEqual(
            (b["recency"], b["readme"], b["ci"], b["commits_90d"], b["size"], b["main_branch"]),
            (40, 10, 15, 20, 10, 5),
        )


class TestVerdicts(unittest.TestCase):
    def test_merge_into_head_notes_gap_days(self):
        head = mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12)
        member = mk("fresh-app-old", pushed="2026-10-11T00:00:00Z", readme=True, commits=3)
        analysis = analyse_repos([head, member])
        by_name = {r["name"]: r for r in analysis.repos}
        self.assertEqual(by_name["fresh-app-old"]["heirloom_verdict"], "MERGE-INTO-HEAD")
        self.assertIn("45", by_name["fresh-app-old"]["heirloom_verdict_reason"])
        self.assertIn("fresh-app", by_name["fresh-app-old"]["heirloom_verdict_reason"])

    def test_public_abandoned_scaffold_gets_delete(self):
        head = mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12)
        member = mk("fresh-app-old", pushed="2026-02-01T00:00:00Z", readme=False, private=False)
        analysis = analyse_repos([head, member])
        by_name = {r["name"]: r for r in analysis.repos}
        self.assertEqual(by_name["fresh-app-old"]["heirloom_verdict"], "DELETE")
        self.assertIn("abandoned scaffold", by_name["fresh-app-old"]["heirloom_verdict_reason"])

    def test_private_repos_never_get_delete(self):
        head = mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12)
        private_member = mk("fresh-app-secret", pushed="2026-01-01T00:00:00Z", readme=False, private=True)
        private_singleton = mk("lonely-vault", private=True, pushed="2026-01-01T00:00:00Z", readme=False)
        analysis = analyse_repos([head, private_member, private_singleton])
        by_name = {r["name"]: r for r in analysis.repos}
        for name in ("fresh-app-secret", "lonely-vault"):
            self.assertNotEqual(by_name[name]["heirloom_verdict"], "DELETE", name)
            self.assertIn("private", by_name[name]["heirloom_verdict_reason"], name)
            self.assertEqual(by_name[name]["heirloom_verdict"], "ARCHIVE", name)

    def test_singleton_with_recent_pushes_keeps(self):
        stray = mk("lively-loner", pushed="2026-11-28T00:00:00Z", commits=6)
        analysis = analyse_repos([stray])
        repo = analysis.repos[0]
        self.assertEqual(repo["heirloom_verdict"], "KEEP")
        self.assertIn("singleton", repo["heirloom_verdict_reason"])

    def test_stale_public_singleton_without_readme_deletes(self):
        stray = mk("dead-scaffold", pushed="2025-03-01T00:00:00Z", readme=False)
        analysis = analyse_repos([stray])
        self.assertEqual(analysis.repos[0]["heirloom_verdict"], "DELETE")

    def test_unknown_push_date_singleton_never_deletes(self):
        stray = mk("mystery", pushed=None, readme=False)
        analysis = analyse_repos([stray])
        self.assertEqual(analysis.repos[0]["heirloom_verdict"], "ARCHIVE")
        self.assertIn("unverified", analysis.repos[0]["heirloom_verdict_reason"])

    def test_readme_unknown_withholds_delete(self):
        # a fetch failure must never fabricate DELETE evidence
        head = mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12)
        member = mk("fresh-app-old", pushed="2026-02-01T00:00:00Z", readme=False)
        member["heirloom_has_readme"] = None  # enrichment failed — unverified
        analysis = analyse_repos([head, member])
        by_name = {r["name"]: r for r in analysis.repos}
        self.assertEqual(by_name["fresh-app-old"]["heirloom_verdict"], "ARCHIVE")
        self.assertIn("unverified", by_name["fresh-app-old"]["heirloom_verdict_reason"])

    def test_merge_window_beats_stale_delete(self):
        # spec rule order: MERGE (within 90d of the head) is evaluated BEFORE
        # the abandoned-scaffold DELETE — a member of a dormant family merges
        head = mk("dormant-head", pushed="2026-08-26T00:00:00Z", readme=True)
        member = mk("dormant-head-old", pushed="2026-06-01T00:00:00Z", readme=False)
        analysis = analyse_repos([head, member])
        by_name = {r["name"]: r for r in analysis.repos}
        self.assertEqual(by_name["dormant-head-old"]["heirloom_verdict"], "MERGE-INTO-HEAD")

    def test_every_repo_has_verdict_and_reason(self):
        repos = [
            mk("fresh-app", pushed="2026-11-25T00:00:00Z", commits=12),
            mk("fresh-app-old", pushed="2026-10-11T00:00:00Z", readme=True, commits=3),
            mk("loner", pushed="2026-05-05T00:00:00Z"),
        ]
        analysis = analyse_repos(repos)
        for repo in analysis.repos:
            self.assertIn(repo["heirloom_verdict"], ("KEEP", "MERGE-INTO-HEAD", "ARCHIVE", "DELETE"))
            self.assertTrue(repo["heirloom_verdict_reason"])
            self.assertIn("total", repo["heirloom_score"])


class TestRisks(unittest.TestCase):
    def test_public_private_leak_probe_is_high(self):
        public_twin = mk("alpha-corp", tree="TREE9", private=False)
        private_twin = mk("beta-corp", tree="TREE9", private=True)
        analysis = analyse_repos([public_twin, private_twin])
        risks = compute_risks(analysis)
        leak = [r for r in risks if r["id"] == "public_private_leak"]
        self.assertEqual(len(leak), 1)
        self.assertEqual(leak[0]["severity"], "HIGH")
        self.assertIn("alpha-corp", leak[0]["repos"])
        self.assertIn("beta-corp", leak[0]["repos"])

    def test_collision_twin_risk_fires(self):
        analysis = analyse_repos([mk("veritex", pushed="2026-11-25T00:00:00Z"),
                                  mk("veritex-", pushed="2026-11-20T00:00:00Z")])
        risks = compute_risks(analysis)
        twin = [r for r in risks if r["id"] == "collision_twins"]
        self.assertEqual(len(twin), 1)
        self.assertEqual(twin[0]["severity"], "MEDIUM")
        self.assertIn("veritex-", twin[0]["repos"])
        self.assertIn("collision copy", twin[0]["detail"])

    def test_burst_reports_the_120s_window_not_the_chain_span(self):
        # 4 repos chained by <=120s gaps but spanning 142s end to end: the risk
        # must report the qualifying 3-repo/80s window, not "4 within 142s"
        base = datetime(2026, 11, 6, 20, 28, 2, tzinfo=timezone.utc)
        repos = [
            mk(
                f"burst-{name}",
                created=(base + timedelta(seconds=off)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                pushed="2026-11-06T20:30:00Z",
            )
            for name, off in zip(("alpha", "beta", "gamma", "delta"), (0, 40, 80, 142))
        ]
        risks = compute_risks(analyse_repos(repos))
        bursts = [r for r in risks if r["id"] == "bulk_scaffold_burst"]
        self.assertEqual(len(bursts), 1)
        self.assertIn("3 repos created within 80s (inside the 120s window)", bursts[0]["detail"])
        self.assertIn("+1 more in the same session, 142s end to end", bursts[0]["detail"])
        self.assertEqual(len(bursts[0]["repos"]), 4)

    def test_no_delete_risk_for_public_pair_sharing_tree(self):
        # two PUBLIC repos sharing a tree merge into a family but are NOT a leak
        a = mk("alpha-corp", tree="TREE9")
        b = mk("beta-corp", tree="TREE9")
        analysis = analyse_repos([a, b])
        self.assertEqual([r for r in compute_risks(analysis) if r["id"] == "public_private_leak"], [])


if __name__ == "__main__":
    unittest.main()
