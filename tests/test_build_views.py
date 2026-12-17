import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEWS = ROOT / "news"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bv = load("build_views")


def record(n: int, day: str = "2026-12-01", links: int = 5, notes: str = "body") -> dict:
    return {
        "schema_version": "1.4", "id": f"n-{n:010x}", "entry_type": "news", "category": "llm", "lang": "en",
        "title": f"t{n}", "summary": f"s{n}", "research_notes": notes,
        "project": {"family_slug": "p"}, "organization": None,
        "development": {"predecessor_ids": []}, "knowledge": {"title": "k"},
        "lifecycle_event": {"kind": "x"}, "tags": ["a"], "facets": {"year": 2026},
        "links": [{"url": f"https://e.com/{i}", "is_primary": i == 0} for i in range(links)],
        "evolution": {"summary": "evo", "related_ids": [], "is_latest_in_family": True},
        "media": {"has_image": False, "has_video": False},
        "source": {"posted_at": day}, "_meta": {"x": 1}, "claims": [{"c": 1}],
    }


class CardTest(unittest.TestCase):
    def test_drops_heavy_fields_and_keeps_the_rest(self):
        c = bv.card(record(1))
        for key in bv.CARD_DROPPED:
            self.assertNotIn(key, c)
        for key in ("id", "title", "summary", "category", "entry_type", "tags", "media", "facets",
                    "project", "organization", "evolution"):
            self.assertIn(key, c)
        self.assertEqual(c["date"], "2026-12-01")
        self.assertTrue(c["has_research"])

    def test_links_cut_to_three_with_real_count(self):
        c = bv.card(record(1, links=5))
        self.assertEqual(len(c["links"]), bv.LINKS_KEPT)
        self.assertEqual(c["links_total"], 5)
        self.assertTrue(c["links"][0]["is_primary"])

    def test_has_research_false_when_blank(self):
        self.assertFalse(bv.card(record(1, notes="  \n"))["has_research"])


class FeedViewsTest(unittest.TestCase):
    def test_head_is_first_sixty_of_cards_in_order(self):
        ordered = [record(i) for i in range(75)]
        views = bv.feed_views(ordered, "2026-12-01T00:00:00Z")
        head = json.loads(views["head.json"])
        cards = json.loads(views["cards.json"])
        self.assertEqual(head["count"], bv.HEAD_SIZE)
        self.assertEqual(head["total"], 75)
        self.assertEqual(cards["count"], 75)
        self.assertEqual([c["id"] for c in head["cards"]], [c["id"] for c in cards["cards"]][:bv.HEAD_SIZE])
        self.assertEqual([c["id"] for c in cards["cards"]], [r["id"] for r in ordered])

    def test_short_feed_head_holds_everything(self):
        head = json.loads(bv.feed_views([record(1), record(2)], "t")["head.json"])
        self.assertEqual(head["count"], 2)

    def test_deterministic(self):
        ordered = [record(i) for i in range(3)]
        self.assertEqual(bv.feed_views(ordered, "t"), bv.feed_views(ordered, "t"))

    def test_order_matches_feed_order(self):
        recs = [record(1, "2026-12-01"), record(2, "2026-12-03"), record(3, "2026-12-03")]
        self.assertEqual(bv.ordered_ids(recs), [recs[2]["id"], recs[1]["id"], recs[0]["id"]])


class TranslationViewsTest(unittest.TestCase):
    def setUp(self):
        self.order = [f"n-{i:010x}" for i in range(70)]
        self.bundle = {i: {"title": f"T{i}", "summary": f"S{i}", "research_notes": "long", "evolution_summary": "E"}
                       for i in self.order if i != self.order[1]}

    def test_only_summary_level_fields(self):
        views = bv.translation_views("de", self.bundle, self.order)
        item = json.loads(views["cards.json"])["items"][self.order[0]]
        self.assertEqual(set(item), {"title", "summary", "evolution_summary"})

    def test_head_limited_to_head_items_and_skips_untranslated(self):
        views = bv.translation_views("de", self.bundle, self.order)
        head = json.loads(views["head.json"])
        cards = json.loads(views["cards.json"])
        self.assertEqual(head["lang"], "de")
        self.assertEqual(list(head["items"]), [i for i in self.order[:bv.HEAD_SIZE] if i in self.bundle])
        self.assertNotIn(self.order[1], head["items"])
        self.assertEqual(cards["count"], len(self.bundle))

    def test_ids_outside_the_corpus_are_dropped(self):
        bundle = dict(self.bundle, **{"n-ffffffffff": {"title": "gone"}})
        cards = json.loads(bv.translation_views("de", bundle, self.order)["cards.json"])
        self.assertNotIn("n-ffffffffff", cards["items"])


class DumpsTest(unittest.TestCase):
    def test_one_row_per_line_and_same_document(self):
        for doc in ({"view": "cards", "cards": [{"id": "a"}, {"id": "b"}]}, {"lang": "ru", "items": {"a": {"title": "т"}}},
                    {"view": "head", "cards": []}):
            raw = bv.dumps(doc)
            self.assertEqual(json.loads(raw), doc)
            self.assertEqual(list(json.loads(raw)), list(doc))
            rows = doc.get("cards", doc.get("items"))
            self.assertEqual(raw.count(b"\n"), max(len(rows), 1) + 2)

    def test_rows_must_be_last(self):
        with self.assertRaises(ValueError):
            bv.dumps({"cards": [], "view": "head"})


class CommittedViewsTest(unittest.TestCase):
    """The committed files are exactly what the builders derive from the committed aggregates."""

    def test_feed_views_match_all_json_and_index(self):
        all_doc = json.loads((NEWS / "all.json").read_text(encoding="utf-8"))
        index_ids = [e["id"] for e in json.loads((NEWS / "_index.json").read_text(encoding="utf-8"))]
        head = json.loads((NEWS / "head.json").read_text(encoding="utf-8"))
        cards = json.loads((NEWS / "cards.json").read_text(encoding="utf-8"))
        self.assertEqual([c["id"] for c in head["cards"]], index_ids[: bv.HEAD_SIZE])
        self.assertEqual([c["id"] for c in cards["cards"]], index_ids)
        self.assertEqual([r["id"] for r in all_doc["records"]], index_ids)
        expected = bv.feed_views(all_doc["records"], all_doc["generated_at"])
        self.assertEqual((NEWS / "head.json").read_bytes().replace(b"\r\n", b"\n"), expected["head.json"])
        self.assertEqual((NEWS / "cards.json").read_bytes().replace(b"\r\n", b"\n"), expected["cards.json"])

    def test_translation_views_match_bundles(self):
        all_doc = json.loads((NEWS / "all.json").read_text(encoding="utf-8"))
        order = [r["id"] for r in all_doc["records"]]
        bundles = sorted((NEWS / "translations").glob("[!_]*.json"))
        self.assertTrue(bundles)
        for path in bundles:
            lang = path.stem
            bundle = json.loads(path.read_text(encoding="utf-8"))
            expected = bv.translation_views(lang, bundle, order)
            for name, content in expected.items():
                got = (NEWS / "translations" / lang / name).read_bytes().replace(b"\r\n", b"\n")
                self.assertEqual(got, content, f"{lang}/{name} is stale: run scripts/build_news.py")


class WiringTest(unittest.TestCase):
    def test_build_news_emits_views_for_feed_and_each_bundle(self):
        bn = load("build_news")
        records = [bn.load_json_text(p.read_text(encoding="utf-8")) for p in sorted((NEWS / "items").glob("n-*.json"))[:5]]
        outputs = bn.build_view_outputs(records, NEWS)
        self.assertIn("head.json", outputs)
        self.assertIn("cards.json", outputs)
        for path in NEWS.glob("translations/[!_]*.json"):
            self.assertIn(f"translations/{path.stem}/head.json", outputs)

    def test_the_parked_list_is_not_a_language(self):
        # 2026-12-17: the first _rejected.json stopped the build of every translation pull request.
        bn = load("build_news")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "translations"
            folder.mkdir()
            (folder / "_rejected.json").write_text("{}", encoding="utf-8")
            (folder / "de.json").write_text("{}", encoding="utf-8")
            outputs = bn.build_view_outputs([record(1)], Path(tmp))
        self.assertIn("translations/de/head.json", outputs)
        self.assertFalse([name for name in outputs if "_rejected" in name])

    def test_translate_bundle_writes_the_language_views(self):
        ti = load("translate_items")
        self.assertTrue(callable(ti._load_views))
        self.assertEqual(ti._load_views().HEAD_SIZE, bv.HEAD_SIZE)


if __name__ == "__main__":
    unittest.main()
