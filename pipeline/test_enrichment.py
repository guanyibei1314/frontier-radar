"""Offline regression tests. Run python -m unittest from pipeline/."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from pipeline import enrich_llm, writer


def item(title="example"):
    return {"title_raw": title, "source": "test", "summary_zh": "", "score": 0}


def result(score=80):
    return {"summary_zh": "中文摘要", "relevance": score, "significance": score, "novelty": score}


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "data"
        self.data.mkdir()
        for name in ("feed", "all", "meta"):
            (self.data / f"{name}.json").write_text("previous")
        self.enterContext(patch.object(writer, "DATA_DIR", self.data))
        self.enterContext(patch.object(enrich_llm, "CACHE_DIR", Path(tmp.name) / "cache"))
        self.enterContext(patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "DEEPSEEK_API_KEY": "offline"}))
        self.enterContext(patch.object(main, "load_sources", return_value=[]))
        self.enterContext(patch.object(main, "dedup", side_effect=lambda _: [item()]))
        self.enterContext(patch("time.sleep"))
        self.create = self.enterContext(patch.object(enrich_llm, "OpenAI")).return_value.chat.completions.create

    def respond(self, results):
        self.create.return_value.choices[0].message.content = json.dumps(results)

    def assert_preserved(self):
        with self.assertRaises(RuntimeError):
            main.run_pipeline()
        for name in ("feed", "all", "meta"):
            self.assertEqual((self.data / f"{name}.json").read_text(), "previous")

    def test_auth_failure_stops_immediately_without_printing_response(self):
        error = RuntimeError("sensitive response")
        error.status_code = 401
        self.create.side_effect = error
        with patch("builtins.print") as log:
            self.assert_preserved()
        self.create.assert_called_once()
        self.assertNotIn("sensitive response", str(log.call_args_list))

    def test_missing_ci_key_preserves_snapshot(self):
        os.environ["DEEPSEEK_API_KEY"] = " "
        self.assert_preserved()
        self.create.assert_not_called()

    def test_failed_retries_preserve_snapshot(self):
        self.create.side_effect = TimeoutError()
        self.assert_preserved()
        self.assertEqual(self.create.call_count, 2)

    def test_empty_input_preserves_snapshot(self):
        with patch.object(main, "dedup", return_value=[]):
            self.assert_preserved()
        self.create.assert_not_called()

    def test_misaligned_response_is_not_cached(self):
        self.respond([result(), result()])
        self.assert_preserved()
        self.assertFalse(enrich_llm.CACHE_DIR.exists())

    def test_invalid_scores_do_not_replace_snapshot(self):
        self.respond([{"reason": "incomplete"}])
        self.assert_preserved()

    def test_failed_new_scores_do_not_publish_only_cache_hits(self):
        self.respond([result()])
        main.run_pipeline()
        before = (self.data / "meta.json").read_bytes()
        self.create.side_effect = TimeoutError()
        with patch.object(main, "dedup", return_value=[item(), item("new")]):
            with self.assertRaises(RuntimeError):
                main.run_pipeline()
        self.assertEqual(before, (self.data / "meta.json").read_bytes())

    def test_cache_key_uses_original_input(self):
        self.respond([result()])
        main.run_pipeline()
        main.run_pipeline()
        self.create.assert_called_once()
        counts = json.loads((self.data / "meta.json").read_text())["counts"]
        self.assertEqual(counts["llm_calls"], 0)
        self.assertEqual(counts["llm_cached"], 1)
        self.assertEqual(counts["feed_count"], 1)

    def test_changed_model_or_source_requires_new_scores(self):
        self.respond([result()])
        os.environ["DEEPSEEK_MODEL"] = "model-1"
        main.run_pipeline()
        os.environ["DEEPSEEK_MODEL"] = "model-2"
        main.run_pipeline()
        with patch.object(main, "dedup", return_value=[dict(item(), source="another")]):
            main.run_pipeline()
        self.assertEqual(self.create.call_count, 3)
        self.assertEqual(self.create.call_args.kwargs["model"], "model-2")

    def test_low_scores_can_produce_an_empty_feed(self):
        self.respond([result(0)])
        main.run_pipeline()
        counts = json.loads((self.data / "meta.json").read_text())["counts"]
        self.assertEqual(counts["feed_count"], 0)
        self.assertEqual(counts["llm_failed"], 0)
        self.assertEqual(counts["llm_calls"], 1)

    def test_partial_success_is_reported(self):
        self.respond([result(), {}])
        with patch.object(main, "dedup", return_value=[item(), item("other")]):
            main.run_pipeline()
        counts = json.loads((self.data / "meta.json").read_text())["counts"]
        self.assertEqual(counts["llm_failed"], 1)
        self.assertEqual(counts["llm_calls"], 1)
        self.assertEqual(counts["feed_count"], 1)

    def test_local_preview_still_works_without_a_key(self):
        with patch.dict(os.environ, {}, clear=True):
            main.run_pipeline()
        self.create.assert_not_called()
        self.assertEqual(json.loads((self.data / "feed.json").read_text())["items"][0]["score"], 65)
