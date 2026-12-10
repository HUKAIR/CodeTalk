"""cli search 子命令 dispatch 测试:codetalk search <question> [--project] → topic_search。"""
import io
import json
from contextlib import redirect_stdout, redirect_stderr

import unittest
from unittest import mock

from codetalk import cli, commands_view
from codetalk.cache import Cache


class TestCliSearch(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(commands_view, "Cache", side_effect=lambda _: Cache(":memory:"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_search_subcommand_dispatches_args(self):
        got = {}

        def fake_topic_search(cache, project_path, question):
            got.update(p=str(project_path), q=question)
            return "结果"

        with mock.patch.object(commands_view, "topic_search", fake_topic_search):
            rc = cli.main(["search", "乐观锁", "--project", "."])
        self.assertEqual(rc, 0)
        self.assertEqual(got["q"], "乐观锁")
        self.assertTrue(got["p"].startswith("/"))   # --project 解析为绝对路径

    def test_json_flag_reaches_versioned_output(self):
        cache = Cache(":memory:")
        self.addCleanup(cache.close)
        out = io.StringIO()
        with mock.patch.object(commands_view, "Cache", return_value=cache), \
             redirect_stdout(out):
            code = cli.main(["search", "unlikely-missing-topic", "--project", ".", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["schema_version"], 1)

    def test_json_unreadable_cache_has_generic_error(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(commands_view, "Cache", side_effect=OSError("private path")), \
             redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["search", "missing", "--json"])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "错误:缓存查询失败\n")

    def test_search_default_project(self):
        with mock.patch.object(commands_view, "topic_search",
                               lambda c, p, q: "结果"):
            rc = cli.main(["search", "幂等去重"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
