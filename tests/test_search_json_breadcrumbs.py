"""Real Git evidence in agent search; retained fixtures never touch user repos."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codetalk import gitlog, search
from codetalk.cache import Cache


class SearchJsonBreadcrumbCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="codetalk-search-parity-"))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Search test")
        self.git("config", "user.email", "search@example.invalid")
        self.cache = Cache(":memory:")
        self.addCleanup(self.cache.close)

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True,
            text=True, check=True, timeout=15,
        ).stdout.strip()

    def commit(self, message):
        source = self.repo / "store.py"
        source.write_text(source.read_text() + "# next\n" if source.exists()
                          else "# initial\n", encoding="utf-8")
        self.git("add", "--", "store.py")
        self.git("commit", "-q", "-m", message, "--", "store.py")
        changes = self.git("show", "--name-status", "--format=", "HEAD").splitlines()
        self.assertIn(changes, [["A\tstore.py"], ["M\tstore.py"]])
        return self.git("rev-parse", "HEAD")

    def payload(self, query):
        text, error = search.topic_search_json(self.cache, self.repo, query)
        self.assertIsNone(error)
        return json.loads(text)

    def test_empty_cache_recovers_all_breadcrumb_types(self):
        sha = self.commit("storage\n\nVibe-Decision: postgres avoided\n"
                          "Vibe-Watch: postgres cost\n"
                          "Vibe-Rejected: postgres requires a server")
        payload = self.payload("postgres")
        self.assertEqual(len(payload["results"]), 1)
        hit = payload["results"][0]
        self.assertEqual((hit["tier"], hit["sha"]), ("breadcrumb", sha))
        self.assertEqual(hit["lines"], [
            ["Vibe-Decision", "postgres avoided"],
            ["Vibe-Watch", "postgres cost"],
            ["Vibe-Rejected", "postgres requires a server"],
        ])
        self.assertEqual({h["source"]: h["status"] for h in payload["source_health"]},
                         {"git_history": "complete", "narrative_cache": "complete"})
        self.assertIn("Vibe-Rejected: postgres requires a server",
                      search.topic_search(self.cache, self.repo, "postgres"))

    def test_three_tiers_keep_narrative_fields_and_text_output(self):
        first = self.commit("storage\n\nVibe-Rejected: postgres server")
        second = self.commit("postgres migration notes")
        self.cache.put_narrative(first, str(self.repo), "test",
                                 {"why": "postgres operational burden", "decisions": []})
        before = search.topic_search(self.cache, self.repo, "postgres")
        old_hits, _, _ = search.collect_topic_hits_with_health(
            self.cache, self.repo, "postgres")
        hits = self.payload("postgres")["results"]
        self.assertEqual([h["tier"] for h in hits], ["breadcrumb", "text", "narrative"])
        self.assertEqual([h["sha"] for h in hits], [first, second, first])
        self.assertEqual(hits[-1], {**old_hits[0], "tier": "narrative"})
        self.assertEqual(search.topic_search(self.cache, self.repo, "postgres"), before)

    def test_no_match_distinguishes_successful_git_read(self):
        self.commit("initial")
        payload = self.payload("absent")
        self.assertEqual(payload["results"], [])
        self.assertTrue(all(h["status"] == "complete" for h in payload["source_health"]))
        self.assertEqual(len(payload["source_health"]), 2)

    def test_git_failure_is_bounded_and_not_a_healthy_empty_result(self):
        self.repo = self.root  # An actual non-repository, not a mocked collector.
        payload = self.payload("absent")
        health = next(h for h in payload["source_health"] if h["source"] == "git_history")
        self.assertEqual(health["status"], "unavailable")
        self.assertEqual(health["reason_codes"], ["history_lookup_failed"])
        self.assertNotIn(str(self.root), json.dumps(payload))

    def test_failed_narrative_attribution_does_not_hide_successful_git_scan(self):
        self.commit("initial")
        self.cache.put_narrative("missing-sha", str(self.repo), "test",
                                 {"why": "postgres"})
        payload = self.payload("postgres")
        entries = [h for h in payload["source_health"] if h["source"] == "git_history"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["status"], "degraded")
        self.assertIn("history_lookup_failed", entries[0]["reason_codes"])

    def test_cache_unavailable_preserves_existing_explicit_failure(self):
        self.commit("Vibe-Rejected: postgres server")
        self.cache.close()
        self.assertEqual(search.topic_search_json(self.cache, self.repo, "postgres"),
                         (None, "缓存查询失败"))

    def test_scan_failure_keeps_narrative_and_reports_partial_git(self):
        sha = self.commit("storage")
        self.cache.put_narrative(sha, str(self.repo), "test", {"why": "postgres"})
        with mock.patch.object(search, "_collect_breadcrumb_hits",
                               return_value=([], 0, "private diagnostic")):
            payload = self.payload("postgres")
        self.assertEqual(payload["results"][0]["tier"], "narrative")
        history = payload["source_health"][-1]
        self.assertEqual(history["status"], "degraded")
        self.assertIn("history_lookup_failed", history["reason_codes"])
        self.assertNotIn("private diagnostic", json.dumps(payload))

    def test_failed_body_read_is_visible_when_metadata_and_scan_succeed(self):
        sha = self.commit("storage\n\nVibe-Decision: keep original decision")
        self.cache.put_narrative(sha, str(self.repo), "test", {"why": "postgres"})
        original_git = gitlog._git
        def fail_body(args, *rest, **kwargs):
            if "--format=%b" in args:
                raise OSError("private diagnostic")
            return original_git(args, *rest, **kwargs)
        with mock.patch.object(gitlog, "_git", side_effect=fail_body):
            payload = self.payload("postgres")
        self.assertEqual(payload["results"][0]["why"], "postgres")
        health = payload["source_health"][-1]
        self.assertEqual(health["status"], "degraded")
        self.assertIn("history_lookup_failed", health["reason_codes"])
        self.assertNotIn("private diagnostic", json.dumps(payload))

    def test_git_hits_are_not_cut_to_narrative_limit_and_newest_come_first(self):
        shas = [self.commit(f"choice {i}\n\nVibe-Rejected: postgres option {i}")
                for i in range(search.RESULT_LIMIT + 1)]
        hits = self.payload("postgres")["results"]
        self.assertEqual([h["sha"] for h in hits], shas[::-1])

    def test_redacts_git_lines_subject_and_question(self):
        secret = "sk-" + "x" * 32
        self.commit(f"postgres {secret}\n\nVibe-Rejected: postgres {secret}")
        payload = self.payload("postgres " + secret)
        self.assertTrue(payload["results"])
        self.assertNotIn(secret, json.dumps(payload))

    def test_lossy_git_hit_is_marked_degraded(self):
        self.commit("postgres \ufffd\n\nVibe-Rejected: postgres \ufffd")
        health = next(h for h in self.payload("postgres")["source_health"]
                      if h["source"] == "git_history")
        self.assertEqual(health["status"], "degraded")
        self.assertIn("git_data_replaced", health["reason_codes"])


if __name__ == "__main__":
    unittest.main()
