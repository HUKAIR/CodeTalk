"""Search JSON failure boundaries and unchanged soft consumers."""
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

from codetalk import cli, commands_view, conversation, reading_api, retrieval, search
from codetalk.cache import Cache


class SearchHealthOutletCase(unittest.TestCase):
    def setUp(self):
        self.cache = Cache(":memory:")
        self.addCleanup(self.cache.close)
        self.project = Path("/synthetic-search-project")

    def run_cli(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(commands_view, "Cache", return_value=self.cache), \
             redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["search", "postgres", "--project", str(self.project), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_disabled_fts_json_fails_without_empty_success(self):
        self.cache.fts_ok = False
        self.assertEqual(self.run_cli("--json"), (2, "", "错误:缓存查询失败\n"))

    def test_broken_fts_json_fails_without_empty_success(self):
        self.cache.conn.execute("DROP TABLE narrative_fts")
        code, out, err = self.run_cli("--json")
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.endswith("错误:缓存查询失败\n"))
        self.assertNotIn("Traceback", err)

    def test_disabled_fts_text_keeps_soft_response(self):
        self.cache.fts_ok = False
        code, out, err = self.run_cli()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("没有命中:", out)

    def test_disabled_fts_retrieval_keeps_list_contract(self):
        self.cache.fts_ok = False
        self.assertEqual(search.collect_topic_hits(self.cache, self.project, "postgres"), [])
        self.assertEqual(retrieval.assemble(self.cache, self.project, "postgres"),
                         {"hits": [], "material": "", "citations": []})

    def test_reading_room_keeps_two_value_breadcrumb_contract(self):
        hits, noted = search.collect_breadcrumb_hits(self.project, "postgres")
        self.assertEqual((hits, noted), ([], 0))
        with mock.patch.object(reading_api, "Cache", return_value=self.cache):
            result = reading_api.search_records(self.project, "postgres", ":memory:")
        self.assertEqual(set(result), {"text", "results"})
        self.assertEqual(result["results"], [])

    def test_malformed_narrative_is_not_healthy_zero(self):
        for raw in ("{broken", json.dumps({"why": ["invalid shape"]})):
            with self.subTest(raw=raw):
                self.cache.put_narrative("broken", str(self.project), "test", {"why": "postgres"})
                self.cache.conn.execute("UPDATE commit_narratives SET narrative_json=?", (raw,))
                self.cache.conn.commit()
                hits, health, error = search.collect_topic_hits_with_health(
                    self.cache, self.project, "postgres")
                self.assertEqual(hits, [])
                self.assertEqual(error, "缓存查询失败")
                self.assertEqual(health[0]["reason_codes"], ["malformed_cache_record"])
                self.assertEqual(health[0]["status"], "unavailable")

    def test_mixed_corrupt_cache_returns_partial_result_with_limitation(self):
        for sha in ("good", "bad"):
            self.cache.put_narrative(sha, str(self.project), "test", {"why": "postgres"})
        self.cache.conn.execute("UPDATE commit_narratives SET narrative_json='[]' WHERE sha='bad'")
        self.cache.conn.commit()
        text, error = search.topic_search_json(self.cache, self.project, "postgres")
        self.assertIsNone(error)
        payload = json.loads(text)
        self.assertEqual([h["sha"] for h in payload["results"]], ["good"])
        self.assertEqual(payload["source_health"][0]["status"], "degraded")

    def test_malformed_conversation_text_uses_cache_failure_contract(self):
        conversation.save_turn(self.cache, "turn", "conversation", str(self.project),
                               "2026-01-01", "user", "postgres decision")
        self.cache.conn.execute("UPDATE web_conversations SET text=?", (sqlite3.Binary(b"postgres"),))
        self.cache.conn.commit()
        self.assertEqual(search.topic_search_json(self.cache, self.project, "postgres"),
                         (None, "缓存查询失败"))
        self.assertEqual(search.collect_topic_hits(self.cache, self.project, "postgres"), [])

    def test_cache_truncation_is_reported(self):
        for i in range(search.RESULT_LIMIT + 1):
            self.cache.put_narrative(str(i), str(self.project), "test", {"why": "postgres"})
        text, error = search.topic_search_json(self.cache, self.project, "postgres")
        self.assertIsNone(error)
        payload = json.loads(text)
        self.assertEqual(len(payload["results"]), search.RESULT_LIMIT)
        health = payload["source_health"][0]
        self.assertEqual(health["status"], "degraded")
        self.assertEqual(health["reason_codes"], ["cache_result_limit_reached"])


if __name__ == "__main__":
    unittest.main()
