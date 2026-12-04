"""Unit tests for heirloom.cluster — name normalisation and lineage clustering.

Fixture repo dicts mimic the GitHub REST repo objects after fetch.enrich().
"""

import unittest

from heirloom.cluster import cluster, normalise, similarity_signals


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


class TestNormalise(unittest.TestCase):
    def test_suffix_table(self):
        cases = [
            ("stitchdesk-merged", "stitchdesk"),
            ("stitchdesk-live", "stitchdesk"),
            ("stitchdesk-app", "stitchdesk"),
            ("della-effect-v2.html", "della-effect"),
            ("NEURAL_CODEX_fixed.html", "neural_codex"),
            ("logocraft-ai-9254d", "logocraft"),
            ("nexus-ai-deploy-1", "nexus-ai"),
            ("SIMPLE-BODY-double-v1_files", "simple-body-double"),
            ("veritex-", "veritex"),
            ("Parking-money-", "parking-money"),
            ("Eyecode.3", "eyecode"),
            ("nova-v2", "nova"),
            ("NEXUS-A1000", "nexus"),  # "a1000" is a trailing 4-6 char alnum id (digit+letter)
            ("della-squad", "della-squad"),
            ("focus-fairy-buddy", "focus-fairy-buddy"),
            ("Logocraft-ai", "logocraft-ai"),
            ("mochi.adhd", "mochi.adhd"),
            ("operate-rag-", "operate-rag"),
            ("brainforce-apk", "brainforce"),
        ]
        for raw, stem in cases:
            with self.subTest(raw=raw):
                self.assertEqual(normalise(raw), stem)

    def test_trailing_id_rule_requires_digit_and_letter(self):
        # "squad" / "buddy" are real words — must NOT be stripped as uuid-ish ids
        self.assertEqual(normalise("della-squad"), "della-squad")
        self.assertEqual(normalise("focus-fairy-buddy"), "focus-fairy-buddy")
        # a 4-6 char id with a digit and a letter IS stripped
        self.assertEqual(normalise("widget-a1b2c"), "widget")

    def test_ai_suffix_rule_requires_a_digit(self):
        # real words after -ai- are not uuid-ish ids
        self.assertEqual(normalise("della-ai-squad"), "della-ai-squad")
        self.assertEqual(normalise("focus-ai-buddy"), "focus-ai-buddy")
        self.assertEqual(normalise("widget-ai-tools"), "widget-ai-tools")
        # a digit-bearing id after -ai- IS stripped
        self.assertEqual(normalise("logocraft-ai-9254d"), "logocraft")
        self.assertEqual(normalise("tool-ai-1a2b"), "tool")

    def test_long_numeric_tails_survive(self):
        self.assertEqual(normalise("estate-2026"), "estate-2026")  # pure digits: no letter -> id rule can't fire
        self.assertEqual(normalise("nexus-ai-toronto123"), "nexus-ai-toronto123")  # 10-char id tail is too long
        self.assertEqual(normalise("app-12"), "app")  # 1-2 digits after a separator do strip
        self.assertEqual(normalise("nexus-a1000"), "nexus")  # 5-char alnum with digit+letter IS an id
        self.assertEqual(normalise("nexus-ai-deploy-1"), "nexus-ai")


class TestSimilarity(unittest.TestCase):
    def test_name_ratio_fires_for_separator_variance(self):
        sigs = similarity_signals("stitchdesk", "stitch-desk")
        self.assertTrue(any(s.startswith("name-ratio") for s in sigs), sigs)

    def test_name_ratio_fires_for_suffix_variance(self):
        sigs = similarity_signals("logocraft-ai", "logocraft")
        self.assertTrue(sigs, "logocraft-ai ~ logocraft must be similar")

    def test_token_overlap_containment_fires(self):
        sigs = similarity_signals("agent0", "agent0-n0vavveb")
        self.assertTrue(any(s.startswith("token-overlap") for s in sigs), sigs)

    def test_unrelated_names_do_not_fire(self):
        for a, b in [
            ("della-effect", "della-squad"),
            ("stitch-upholstery", "artofupholstery"),
            ("my-app-name", "my-repo"),
            ("alpha", "beta"),
            ("nexus-a1000", "nexus.botforge"),
        ]:
            with self.subTest(pair=(a, b)):
                self.assertEqual(similarity_signals(a, b), [])


class TestCluster(unittest.TestCase):
    def test_collision_twins_merge(self):
        result = cluster([mk("veritex"), mk("veritex-")])
        self.assertEqual(len(result.families), 1)
        self.assertEqual(result.families[0].size, 2)
        self.assertEqual(result.strays, [])
        stems = {m["name"]: result.stems[m["name"]] for m in result.families[0].members}
        self.assertEqual(stems["veritex-"], "veritex")

    def test_unrelated_repos_stay_separate(self):
        repos = [mk("alpha"), mk("beta"), mk("focus-fairy-buddy"), mk("my-app-name")]
        result = cluster(repos)
        self.assertEqual(result.families, [])
        self.assertEqual(len(result.strays), 4)

    def test_identical_stems_merge(self):
        repos = [
            mk("stitchdesk"),
            mk("stitchdesk-merged"),
            mk("stitchdesk-live"),
            mk("stitchdesk-app"),
            mk("stitch-desk"),
        ]
        result = cluster(repos)
        self.assertEqual(len(result.families), 1)
        self.assertEqual(result.families[0].size, 5)
        self.assertEqual(result.strays, [])
        signals = [s["signals"] for s in result.families[0].merge_signals]
        self.assertTrue(any("identical stem" in sigs for sigs in signals))
        self.assertTrue(any(any(s.startswith("name-ratio") for s in sigs) for sigs in signals))

    def test_tree_sha_merges_disparate_names(self):
        result = cluster([mk("cat-shack", tree="TREE123"), mk("totally-different", tree="TREE123")])
        self.assertEqual(len(result.families), 1)
        self.assertEqual(result.families[0].size, 2)
        self.assertTrue(
            any("tree SHA" in s["signals"][0] for s in result.families[0].merge_signals)
        )

    def test_head_commit_sha_merges(self):
        result = cluster([mk("alpha-one", sha="COMMIT9"), mk("beta-two", sha="COMMIT9")])
        self.assertEqual(len(result.families), 1)

    def test_missing_shas_do_not_merge(self):
        result = cluster([mk("alpha-one", tree=None, sha=None), mk("beta-two", tree=None, sha=None)])
        self.assertEqual(result.families, [])
        self.assertEqual(len(result.strays), 2)

    def test_families_sorted_by_size_desc(self):
        big = [mk("stitchdesk"), mk("stitchdesk-live"), mk("stitchdesk-app")]
        small = [mk("veritex"), mk("veritex-")]
        result = cluster(big + small)
        self.assertEqual([f.size for f in result.families], [3, 2])
        self.assertEqual(result.families[0].id, "F01")

    def test_all_repos_present_in_result(self):
        repos = [mk("alpha"), mk("veritex"), mk("veritex-")]
        result = cluster(repos)
        self.assertEqual(len(result.repos), 3)
        seen = {m["name"] for f in result.families for m in f.members}
        seen |= {r["name"] for r in result.strays}
        self.assertEqual(seen, {"alpha", "veritex", "veritex-"})


if __name__ == "__main__":
    unittest.main()
