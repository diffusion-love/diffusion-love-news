import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("translate_items", ROOT / "scripts" / "translate_items.py")
ti = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ti)

SOURCE = {
    "title": "FLUX.2 [klein] 9B ships a LoRA trainer",
    "summary": "Black Forest Labs released FLUX.2 klein 9B with `diffusers` support; weights at https://huggingface.co/black-forest-labs/FLUX.2-klein-9B today.",
}
GOOD_DE = {
    "title": "FLUX.2 [klein] 9B erhält einen LoRA-Trainer",
    "summary": "Black Forest Labs hat FLUX.2 klein 9B mit `diffusers`-Unterstützung veröffentlicht; Gewichte unter https://huggingface.co/black-forest-labs/FLUX.2-klein-9B heute.",
}


class CheckTranslation(unittest.TestCase):
    def test_a_faithful_translation_passes(self):
        self.assertEqual(ti.check_translation("de", SOURCE, GOOD_DE), GOOD_DE)

    def test_each_broken_rule_is_refused(self):
        cases = {
            "keys": {"title": GOOD_DE["title"]},
            "empty": {**GOOD_DE, "title": " "},
            "url": {**GOOD_DE, "summary": GOOD_DE["summary"].replace("FLUX.2-klein-9B heute", "FLUX2 heute")},
            "code": {**GOOD_DE, "summary": GOOD_DE["summary"].replace("`diffusers`", "diffusers")},
            "name": {**GOOD_DE, "title": "FLUX 2 [klein] 9B erhält einen LoRA-Trainer"},
            "untranslated": dict(SOURCE),
        }
        for name, answer in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                ti.check_translation("de", SOURCE, answer)

    def test_words_hyphenated_to_a_name_may_be_translated(self):
        self.assertEqual(ti.name_tokens("K3-related, 1M-token FP8-labelled 1.5-second-hop Qwen2.5-VL-7B "
                                        "mid-2026 10x 1.5x 10-20x 4th 21st 11th 2-Step kimi-k3.1-pro"),
                         ["K3", "1M", "FP8", "Qwen2.5-VL-7B", "k3.1"])
        source = {"title": "Kimi K3-related notes on the 1M-token context window"}
        ok = {"title": "Заметки о Kimi K3 и контекстном окне на 1M токенов"}
        self.assertEqual(ti.check_translation("ru", source, ok), ok)
        with self.assertRaises(ValueError):
            ti.check_translation("ru", source, {"title": "Заметки о Kimi К3 и контекстном окне на 1M токенов"})

    def test_a_word_glued_into_a_name_may_be_translated(self):
        for src, tr in (("From 2D-to-3D worlds", "Od 2D-u-3D svetova"),
                        ("4D-Anchor release", "Izdanje 4D-Sidro"),
                        ("up to 200/month plans", "planovi do 200/mesec"),
                        ("FL2VA/text input", "FL2VA/tekstualni unos")):
            with self.subTest(src):
                self.assertTrue(all(ti.name_survives(t, tr) for t in ti.name_tokens(src)))
        # the letter+digit parts and whole version names are still enforced
        self.assertFalse(ti.name_survives("2D-to-3D", "Od 2D-u-3 svetova"))
        self.assertFalse(ti.name_survives("Qwen2.5-VL-7B", "Qwen2.5-VL-7"))

    def test_a_quantity_keeps_its_number_but_may_change_its_unit(self):
        self.assertTrue(ti.name_survives("2GB", "pamięć 2 GB"))
        self.assertTrue(ti.name_survives("v1.5", "wersja 1.5"))
        self.assertTrue(ti.name_survives("30s", "30秒"))
        self.assertFalse(ti.name_survives("v1.5", "wersja 1.6"))
        self.assertFalse(ti.name_survives("2GB", "pamięć 12 GB"))

    def test_a_count_may_be_written_in_the_languages_own_units(self):
        # Refused run after run on 2026-12-18/19 (n-fbd244c60b, n-aff4945920, n-2853fdb6d3).
        self.assertTrue(ti.name_survives("100M", "用户突破1亿"))
        self.assertTrue(ti.name_survives("1B", "10억 개 매개변수"))
        self.assertTrue(ti.name_survives("30B", "300亿参数"))
        self.assertTrue(ti.name_survives("1M", "100万 token 上下文"))
        self.assertTrue(ti.name_survives("1B", "mil millones de parámetros"))
        self.assertTrue(ti.name_survives("1B", "1.000 millones"))
        self.assertTrue(ti.name_survives("1.5B", "1,5 Mrd. Parameter"))
        self.assertTrue(ti.name_survives("100M", "100 млн пользователей"))
        self.assertTrue(ti.name_survives("30B", "30 milliards de paramètres"))
        self.assertFalse(ti.name_survives("100M", "用户突破10亿"))
        self.assertFalse(ti.name_survives("30B", "3亿参数"))
        self.assertFalse(ti.name_survives("1B", "100 millones"))
        self.assertFalse(ti.name_survives("100M", "10 млн пользователей"))

    def test_a_dimension_may_be_written_as_a_word(self):
        self.assertTrue(ti.name_survives("3D", "构建三维物体"))
        self.assertTrue(ti.name_survives("2D", "이차원 이미지"))
        self.assertFalse(ti.name_survives("3D", "构建二维物体"))
        self.assertFalse(ti.name_survives("3D", "构建物体"))

    def test_the_prompt_keeps_the_target_language_whatever_the_subject(self):
        # n-a8cfc74fd8 (a Russian service) came back in Russian for Korean three rounds running.
        prompt = ti.system_prompt("ko")
        self.assertIn("not into Russian", prompt)
        self.assertIn("Hangul", prompt)

    def test_a_quarter_may_be_written_as_words(self):
        self.assertTrue(ti.name_survives("Q4", "en el cuarto trimestre"))
        self.assertTrue(ti.name_survives("Q4", "第四季度"))
        self.assertTrue(ti.name_survives("Q1", "1분기 실적"))
        self.assertTrue(ti.name_survives("Q4", "im vierten Quartal"))
        self.assertTrue(ti.name_survives("Q1", "au premier trimestre"))
        self.assertTrue(ti.name_survives("Q4", "в IV квартале"))
        self.assertTrue(ti.name_survives("Q4", "в четвёртом квартале"))
        self.assertFalse(ti.name_survives("Q4", "en el tercer trimestre"))
        self.assertFalse(ti.name_survives("Q1", "第四季度"))
        self.assertFalse(ti.name_survives("Q4", "cuarto"))

    def test_a_lower_case_word_name_may_be_capitalised(self):
        self.assertTrue(ti.name_survives("base64", "mit einem Base64-Bild"))
        self.assertFalse(ti.name_survives("Qwen2.5", "qwen2.5"))

    def test_urls_ignore_trailing_punctuation_and_cjk_text(self):
        self.assertEqual(ti.urls("see https://a.com/x. and (https://b.com/y)"),
                         ["https://a.com/x", "https://b.com/y"])
        self.assertEqual(ti.urls("访问 https://a.com/x，然后"), ["https://a.com/x"])
        self.assertEqual(ti.urls("https://a.com/x에서"), ["https://a.com/x"])
        self.assertNotEqual(ti.urls("https://a.com/x"), ti.urls("https://a.com/y"))

    def test_script_languages_must_be_in_their_script(self):
        with self.assertRaises(ValueError):
            ti.check_translation("ru", SOURCE, GOOD_DE)

    def test_hash_ignores_fields_that_are_not_translated(self):
        item = {"title": "A", "summary": "B", "research_notes": "", "evolution": {"summary": None}, "links": [1]}
        other = {**item, "links": [2]}
        self.assertEqual(ti.source_hash(ti.source_fields(item)), ti.source_hash(ti.source_fields(other)))
        self.assertNotEqual(ti.source_hash(ti.source_fields(item)),
                            ti.source_hash(ti.source_fields({**item, "summary": "C"})))

    def test_answer_in_a_code_fence_is_read(self):
        self.assertEqual(ti.parse_answer('```json\n{"title": "x"}\n```'), {"title": "x"})


class JobsAndIngest(unittest.TestCase):
    """File-based jobs go through the same checks as Batches API results."""

    def setUp(self):
        import json
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = (ti.ITEMS, ti.OUT, ti.STATE)
        ti.ITEMS, ti.OUT, ti.STATE = self.tmp / "items", self.tmp / "translations", self.tmp / "state"
        ti.ITEMS.mkdir()
        for item_id in ("n-0000000001", "n-0000000002"):
            (ti.ITEMS / f"{item_id}.json").write_text(json.dumps({"id": item_id, **SOURCE}), encoding="utf-8")

    def tearDown(self):
        import shutil
        ti.ITEMS, ti.OUT, ti.STATE = self.saved
        shutil.rmtree(self.tmp)

    def test_good_answers_are_stored_and_bad_ones_rejected(self):
        import argparse
        jobs = self.tmp / "jobs"
        ti.cmd_jobs(argparse.Namespace(lang=["de"], out=str(jobs), size=10, only=None))
        job = ti.load_json(jobs / "de-000.json")
        self.assertEqual(set(job["items"]), {"n-0000000001", "n-0000000002"})
        ti.write_json(jobs / "de-000.answer.json", {"n-0000000001": GOOD_DE, "n-0000000002": dict(SOURCE)})
        self.assertEqual(ti.cmd_ingest(argparse.Namespace(folder=str(jobs), model="m")), 1)
        self.assertEqual(set(ti.records("de")), {"n-0000000001"})
        self.assertEqual(ti.records("de")["n-0000000001"]["model"], "m")
        self.assertTrue((ti.STATE / "rejected" / "de" / "n-0000000002.txt").is_file())
        self.assertEqual(set(ti.load_json(ti.OUT / "de.json")), {"n-0000000001"})


SITE_LOCALES = {"ru", "sr", "es", "pt-BR", "de", "id", "it", "fr", "ja", "pl", "zh-CN", "ko"}
FILL = {"ru": "я", "zh-CN": "字", "ko": "한", "ja": "あ"}


def fake_answer(lang, fields):
    """A translation that passes check_translation for `lang` without calling any model."""
    if lang in FILL:
        return {k: FILL[lang] * len(v) + " " + v for k, v in fields.items()}
    return {k: "Zdravo " + v for k, v in fields.items()}


class Languages(unittest.TestCase):
    def test_every_site_language_and_only_those(self):
        self.assertEqual(set(ti.LANGS), SITE_LOCALES)
        self.assertEqual(len(ti.LANGS), 12)

    def test_every_language_has_an_estimate_ratio(self):
        self.assertEqual(set(ti.OUT_RATIO), set(ti.LANGS))

    def test_prompt_names_the_language_and_serbian_is_latin(self):
        self.assertIn("into Brazilian Portuguese", ti.system_prompt("pt-BR"))
        self.assertIn("Latin script", ti.system_prompt("sr"))
        self.assertIn("Simplified", ti.system_prompt("zh-CN"))
        self.assertNotIn("Latin script", ti.system_prompt("de"))

    def test_serbian_in_cyrillic_is_refused(self):
        source = {"title": "FLUX.2 klein ships"}
        self.assertEqual(ti.check_translation("sr", source, {"title": "FLUX.2 klein stize"}),
                         {"title": "FLUX.2 klein stize"})
        with self.assertRaises(ValueError):
            ti.check_translation("sr", source, {"title": "FLUX.2 klein стиже"})

    def test_japanese_must_be_japanese(self):
        source = {"title": "FLUX.2 klein ships"}
        ti.check_translation("ja", source, {"title": "FLUX.2 klein が登場"})
        with self.assertRaises(ValueError):
            ti.check_translation("ja", source, {"title": "FLUX.2 klein ships now"})


class PublishGate(unittest.TestCase):
    """Missing-pair selection, the publish step and the completeness gate, with the API mocked."""

    ID1, ID2 = "n-0000000001", "n-0000000002"

    def setUp(self):
        import json
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = (ti.ITEMS, ti.OUT, ti.STATE, ti.ROOT, ti.api)
        ti.ROOT = self.tmp
        ti.ITEMS, ti.OUT, ti.STATE = self.tmp / "news" / "items", self.tmp / "news" / "translations", self.tmp / "var"
        ti.ITEMS.mkdir(parents=True)
        for item_id in (self.ID1, self.ID2):
            (ti.ITEMS / f"{item_id}.json").write_text(json.dumps({"id": item_id, **SOURCE}), encoding="utf-8")
        self.calls = []
        ti.api = self.fake_api

    def tearDown(self):
        import shutil
        ti.ITEMS, ti.OUT, ti.STATE, ti.ROOT, ti.api = self.saved
        shutil.rmtree(self.tmp)

    def fake_api(self, method, url, body=None):
        import json
        self.calls.append((method, url))
        if url == ti.MESSAGES_API:
            lang = next(k for k, v in ti.LANGS.items() if f"into {v}." in body["system"])
            fields = json.loads(body["messages"][0]["content"])
            text = json.dumps(fake_answer(lang, fields), ensure_ascii=False)
            return {"stop_reason": "end_turn", "model": ti.MODEL, "content": [{"type": "text", "text": text}]}
        if method == "POST" and url == ti.API:
            self.batch = body["requests"]
            return {"id": "msgbatch_1"}
        if url == f"{ti.API}/msgbatch_1":
            return {"id": "msgbatch_1", "processing_status": "ended", "results_url": "results"}
        if url == "results":
            lines = []
            for r in self.batch:
                lang = next(k for k, v in ti.LANGS.items() if f"into {v}." in r["params"]["system"])
                fields = json.loads(r["params"]["messages"][0]["content"])
                text = json.dumps(fake_answer(lang, fields), ensure_ascii=False)
                lines.append(json.dumps({"custom_id": r["custom_id"], "result": {"type": "succeeded", "message": {
                    "stop_reason": "end_turn", "model": ti.MODEL, "content": [{"type": "text", "text": text}]}}}))
            return "\n".join(lines).encode("utf-8")
        raise AssertionError(f"unexpected call {method} {url}")

    def args(self, **kw):
        import argparse
        base = dict(lang=None, only=None, since=None, retry_parked=False, max_pairs=None, dry_run=False, mode="auto", max_sync=120, poll=0, timeout=5, chunk=1000)
        return argparse.Namespace(**{**base, **kw})

    def test_missing_pairs_selects_only_the_gaps(self):
        corpus = ti.items()
        sha = ti.source_hash(ti.source_fields(corpus[self.ID1]))
        for lang, item_id, source_sha in (("de", self.ID1, sha), ("fr", self.ID1, "0" * 64), ("de", self.ID2, sha)):
            ti.write_json(ti.record_path(lang, item_id), {
                "id": item_id, "lang": lang, "translation": "machine", "model": "m",
                "translated_at": "2026-12-05", "source_sha256": source_sha, **GOOD_DE})
        pairs = ti.missing_pairs(list(ti.LANGS), corpus)
        self.assertEqual(len(pairs), 12 * 2 - 2)
        self.assertNotIn(("de", self.ID1), pairs)
        self.assertNotIn(("de", self.ID2), pairs)
        self.assertIn(("fr", self.ID1), pairs)  # stale: the English changed
        self.assertEqual(ti.missing_pairs(["de"], corpus), [])
        self.assertEqual(ti.missing_pairs(["ja"], corpus, only=[self.ID2]), [("ja", self.ID2)])

    def test_dry_run_estimates_and_calls_nothing(self):
        self.assertEqual(ti.cmd_publish(self.args(dry_run=True)), 0)
        self.assertEqual(self.calls, [])
        est = ti.estimate(ti.missing_pairs(list(ti.LANGS), ti.items()), ti.items())
        self.assertEqual(est["pairs"], 24)
        self.assertAlmostEqual(est["usd_batch"], est["usd_standard"] / 2, places=2)

    def test_publish_translates_every_language_and_is_idempotent(self):
        self.assertEqual(ti.cmd_publish(self.args()), 0)
        for lang in ti.LANGS:
            self.assertEqual(set(ti.records(lang)), {self.ID1, self.ID2}, lang)
            self.assertEqual(set(ti.load_json(ti.OUT / f"{lang}.json")), {self.ID1, self.ID2}, lang)
        self.assertEqual(len(self.calls), 24)
        self.assertEqual(ti.cmd_publish(self.args()), 0)
        self.assertEqual(len(self.calls), 24)  # nothing missing: no further API call

    def test_publish_fails_while_a_pair_is_missing(self):
        real = self.fake_api

        def refuse_japanese(method, url, body=None):
            if url == ti.MESSAGES_API and "into Japanese." in body["system"]:
                return {"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"title": "x", "summary": "y"}'}]}
            return real(method, url, body)
        ti.api = refuse_japanese
        self.assertEqual(ti.cmd_publish(self.args()), 1)
        self.assertEqual(ti.records("ja"), {})
        self.assertEqual(set(ti.records("ko")), {self.ID1, self.ID2})
        ti.api = real
        self.assertEqual(ti.cmd_publish(self.args()), 0)  # the next run fills only the gap
        self.assertEqual(set(ti.records("ja")), {self.ID1, self.ID2})

    def test_gate_fails_until_translations_exist(self):
        import argparse
        ti.write_json(ti.ROOT / "news" / "_published.json", {"schema": "published-v1", "items": {
            self.ID1: {"published": "2026-12-06", "modified": "2026-12-06", "locales": {}},
            self.ID2: {"published": "2026-11-01", "modified": "2026-11-01", "locales": {}}}})
        gate = argparse.Namespace(complete=True, since="2026-12-06")
        self.assertEqual(ti.cmd_check(gate), 1)
        self.assertEqual(ti.incomplete(ti.items(), "2026-12-06"), [f"{lang}/{self.ID1}: no fresh translation" for lang in ti.LANGS])
        ti.cmd_publish(self.args(only=[self.ID1]))
        self.assertEqual(ti.incomplete(ti.items(), "2026-12-06"), [])
        self.assertEqual(ti.cmd_check(gate), 0)  # the older item is outside --since
        self.assertEqual(len(ti.incomplete(ti.items(), None)), 12)  # without --since the older item counts
        # publish --since leaves the older item to the backfill
        self.assertEqual(ti.cmd_publish(self.args(since="2026-12-06")), 0)
        self.assertEqual(ti.cmd_publish(self.args(since="2026-12-06")), 0)
        self.assertEqual(ti.records("de").keys(), {self.ID1})

    def test_backfill_uses_batches_and_resumes(self):
        self.assertEqual(ti.cmd_backfill(self.args(chunk=10)), 0)
        for lang in ti.LANGS:
            self.assertEqual(set(ti.records(lang)), {self.ID1, self.ID2}, lang)
        self.assertEqual(ti.pending_batches(), [])
        self.assertFalse(any(url == ti.MESSAGES_API for _, url in self.calls))
        before = len(self.calls)
        self.assertEqual(ti.cmd_backfill(self.args(chunk=10)), 0)
        self.assertEqual(len(self.calls), before)

    def test_backfill_collects_a_batch_left_pending_by_an_interrupted_run(self):
        corpus = ti.items()
        pairs = ti.missing_pairs(list(ti.LANGS), corpus)
        ti.submit_batch(pairs, corpus)  # the run was cut after submitting
        self.assertEqual(ti.pending_batches(), ["msgbatch_1"])
        posts = lambda: sum(1 for m, u in self.calls if m == "POST" and u == ti.API)
        self.assertEqual(ti.cmd_backfill(self.args()), 0)
        self.assertEqual(posts(), 1)  # resumed: collected, did not submit the same pairs again
        self.assertEqual(ti.pending_batches(), [])
        self.assertEqual(set(ti.records("pl")), {self.ID1, self.ID2})


def namespace(**kw):
    import argparse
    return argparse.Namespace(**kw)


class FailureModes(PublishGate):
    """R1 / Y1 / Y3 / Y4 of the PR review. Inherits the fake API and the fixture; the inherited tests run again."""

    def test_api_error_midway_leaves_records_and_bundles_consistent(self):
        real, state = self.fake_api, {"n": 0}

        def fails_from_the_fifth_call(method, url, body=None):
            state["n"] += 1
            if state["n"] >= 5:
                raise ti.ApiError("API POST -> 400: credit balance too low")
            return real(method, url, body)
        ti.api = fails_from_the_fifth_call
        self.assertEqual(ti.cmd_publish(self.args()), 2)
        written = sum(len(ti.records(lang)) for lang in ti.LANGS)
        self.assertGreater(written, 0)
        self.assertLess(written, 24)
        self.assertEqual(ti.cmd_check(None), 0)  # bundles and indexes match the records
        ti.api = real
        self.assertEqual(ti.cmd_publish(self.args()), 0)  # the next run only fills the gap
        self.assertEqual(ti.cmd_check(namespace(complete=True, since=None)), 0)

    def test_missing_key_is_exit_2_not_a_crash(self):
        import os
        ti.api = self.saved[4]
        os.environ.pop("ANTHROPIC_API_KEY", None)
        self.assertEqual(ti.main(["publish"]), 2)
        self.assertEqual(ti.cmd_check(None), 0)

    def test_batch_mode_is_chosen_past_max_sync(self):
        self.assertEqual(ti.cmd_publish(self.args(max_sync=5)), 0)
        self.assertTrue(any(m == "POST" and u == ti.API for m, u in self.calls))
        self.assertFalse(any(u == ti.MESSAGES_API for _, u in self.calls))
        self.assertEqual(ti.pending_batches(), [])

    def test_rejected_pair_is_parked_after_three_tries_and_the_gate_goes_green(self):
        real = self.fake_api

        def bad_polish(method, url, body=None):
            if url == ti.MESSAGES_API and "into Polish." in body["system"]:
                return {"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"title": "x", "summary": "y"}'}]}
            return real(method, url, body)
        ti.api = bad_polish
        for attempt in (1, 2, 3):
            self.assertEqual(ti.cmd_publish(self.args()), 1, attempt)
        self.assertEqual(ti.load_parked()[f"pl/{self.ID1}"]["attempts"], 3)
        calls = len(self.calls)
        self.assertEqual(ti.cmd_publish(self.args()), 0)  # parked: not sent again, the run is green
        self.assertEqual(len(self.calls), calls)
        self.assertEqual(ti.cmd_check(namespace(complete=True, since=None)), 0)
        # an English edit makes the pair selectable again, and --retry-parked clears the file
        path = ti.ITEMS / f"{self.ID1}.json"
        path.write_text(path.read_text(encoding="utf-8").replace("Black Forest Labs", "BFL"), encoding="utf-8")
        self.assertIn(("pl", self.ID1), ti.missing_pairs(["pl"], ti.items()))
        ti.api = real
        ti.cmd_publish(self.args(retry_parked=True))
        self.assertEqual(set(ti.records("pl")), {self.ID1, self.ID2})
        self.assertNotIn(f"pl/{self.ID1}", ti.load_parked())

    def test_max_pairs_caps_a_run_newest_first_and_the_rest_continues(self):
        ti.write_json(ti.ROOT / "news" / "_published.json", {"schema": "published-v1", "items": {
            self.ID1: {"published": "2026-01-01", "modified": "2026-01-01", "locales": {}},
            self.ID2: {"published": "2026-12-01", "modified": "2026-12-01", "locales": {}}}})
        self.assertEqual(ti.cmd_publish(self.args(max_pairs=12)), 0)  # capped, not a failure
        self.assertEqual(len(self.calls), 12)
        self.assertEqual({lang for lang in ti.LANGS if self.ID2 in ti.records(lang)}, set(ti.LANGS))
        self.assertEqual(sum(len(ti.records(lang)) for lang in ti.LANGS), 12)  # only the newest item
        self.assertEqual(ti.cmd_publish(self.args(max_pairs=12)), 0)
        self.assertEqual(ti.cmd_check(namespace(complete=True, since=None)), 0)

    def test_edited_old_item_is_retranslated_even_with_since(self):
        ti.write_json(ti.ROOT / "news" / "_published.json", {"schema": "published-v1", "items": {
            self.ID1: {"published": "2026-01-01", "modified": "2026-01-01", "locales": {}},
            self.ID2: {"published": "2026-01-01", "modified": "2026-01-01", "locales": {}}}})
        self.assertEqual(ti.missing_pairs(["de"], ti.items(), since="2026-12-06"), [])  # old and missing: backfill's job
        ti.cmd_publish(self.args(lang=["de"]))
        path = ti.ITEMS / f"{self.ID1}.json"
        path.write_text(path.read_text(encoding="utf-8").replace("Black Forest Labs", "BFL"), encoding="utf-8")
        self.assertEqual(ti.missing_pairs(["de"], ti.items(), since="2026-12-06"), [("de", self.ID1)])
        self.assertEqual(ti.cmd_publish(self.args(lang=["de"], since="2026-12-06")), 0)
        self.assertEqual(ti.missing_pairs(["de"], ti.items(), since="2026-12-06"), [])


class StoredTranslations(unittest.TestCase):
    def test_committed_translations_are_valid_and_bundles_current(self):
        if not ti.OUT.is_dir():
            self.skipTest("no translations yet")
        self.assertEqual(ti.cmd_check(None), 0)


if __name__ == "__main__":
    unittest.main()
