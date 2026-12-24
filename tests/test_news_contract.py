import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "build_news", ROOT / "scripts" / "build_news.py"
)
assert SPEC is not None and SPEC.loader is not None
build_news = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_news)


class NewsContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_item = json.loads(
            (ROOT / "news" / "items" / "n-0124eabefd.json").read_text(encoding="utf-8")
        )

    def item(self, item_id, posted_at, family_display):
        item = copy.deepcopy(self.base_item)
        item["id"] = item_id
        item["source"]["posted_at"] = posted_at
        item["facets"]["year"] = int(posted_at[:4])
        item["project"]["family_slug"] = "aggregation-test"
        item["project"]["family_display"] = family_display
        return item

    def v14_item(
        self,
        item_id,
        posted_at,
        *,
        scope="project",
        thread_slug="news-knowledge-graph",
        predecessors=None,
    ):
        item = self.item(item_id, posted_at, "Aggregation Test")
        item["schema_version"] = "1.4"
        item["project"]["vendor"] = "Happyin"
        item["project"]["vendor_slug"] = "happyin"
        item["organization"] = {
            "slug": "happyin",
            "display": "Happyin",
            "homepage": "https://happyin.app/",
        }
        item["development"] = {
            "scope": scope,
            "thread_slug": thread_slug,
            "thread_display": "News and knowledge graph",
            "predecessor_ids": list(predecessors or []),
        }
        item["lifecycle_event"] = {
            "kind": "milestone",
            "date": posted_at,
            "title": item["title"],
            "version": None,
            "summary": item["summary"],
        }
        item["knowledge"] = {
            "title": "News Development Graph",
            "article_url": "https://happyin.space/architecture/news-development-graph/",
            "source_url": (
                "https://raw.githubusercontent.com/AnastasiyaW/knowledge-space/"
                "0123456789abcdef0123456789abcdef01234567/"
                "docs/architecture/news-development-graph.md"
            ),
            "agent_context_url": (
                "https://happyin.space/architecture/news-development-graph/#agent-brief"
            ),
        }
        return item

    def link(self, kind, is_primary, verified_at):
        return {
            "kind": kind,
            "url": "https://example.test/project",
            "host": "example.test",
            "lang": "en",
            "is_primary": is_primary,
            "status": "live",
            "verified_at": verified_at,
        }

    def test_project_uses_latest_display_and_preserves_history(self):
        older = self.item("n-1111111111", "2026-01-01", "Older Name")
        newer = self.item("n-2222222222", "2026-01-02", "Current Name")

        project = build_news.aggregate_project("aggregation-test", [newer, older])

        self.assertEqual(project["family_display"], "Current Name")
        self.assertEqual(
            project["family_display_variants"],
            [
                {
                    "family_display": "Older Name",
                    "first_seen": "2026-01-01",
                    "last_seen": "2026-01-01",
                    "news_ids": ["n-1111111111"],
                },
                {
                    "family_display": "Current Name",
                    "first_seen": "2026-01-02",
                    "last_seen": "2026-01-02",
                    "news_ids": ["n-2222222222"],
                },
            ],
        )

    def test_project_rejects_incompatible_display_on_any_same_date(self):
        left = self.item("n-3333333333", "2026-01-03", "One Name")
        right = self.item("n-4444444444", "2026-01-03", "Other Name")
        newest = self.item("n-5555555555", "2026-01-04", "Current Name")

        with self.assertRaisesRegex(build_news.ContractError, "conflicting family displays on date"):
            build_news.aggregate_project("aggregation-test", [newest, left, right])

    def family_member(self, item_id, posted_at, *, vendor=None, base_model=None, summary=None):
        item = self.item(item_id, posted_at, "Aggregation Test")
        item["project"].update(vendor=vendor, vendor_slug=vendor.lower() if vendor else None,
                               base_model=base_model, adaptation=None)
        item["project"].pop("summary", None)
        if summary is not None:
            item["project"]["summary"] = summary
        return item

    def test_family_developer_and_summary_ignore_a_fine_tune_of_the_family(self):
        # 2026-12-05: the LTX page named TenStrip, author of one LTX 2.3 fine-tune, as developer.
        fine_tune = self.family_member("n-6666666661", "2026-01-01", vendor="TenStrip",
                                       base_model="Aggregation-Test 2.3",
                                       summary="TenStrip published a fine-tune of the family.")
        own = self.family_member("n-6666666662", "2026-01-02", vendor="Lightricks")

        project = build_news.aggregate_project("aggregation-test", [own, fine_tune])

        self.assertEqual((project["vendor"], project["vendor_slug"]), ("Lightricks", "lightricks"))
        self.assertIsNone(project["summary"])

    def test_family_display_drops_the_article_thread_suffix(self):
        # 2026-12-05: "Vllm: v0-29-0rc5" and "Claude Opus 5.5: claude-opus-5-5" on project pages.
        item = self.v14_item("n-6666666663", "2026-01-03", thread_slug="v0-29-0rc5")
        item["project"]["family_display"] = "Aggregation Test: v0-29-0rc5"

        project = build_news.aggregate_project("aggregation-test", [item])

        self.assertEqual(project["family_display"], "Aggregation Test")

    def test_reviewed_identity_names_credits_and_describes_the_family(self):
        identity = {
            "family_slug": "aggregation-test", "display": "AggTest",
            "developer": {"display": "Example Lab", "slug": "example-lab"},
            "summary": "AggTest is an open video generation model family made by Example Lab.",
            "sources": ["https://example.test/aggtest"],
        }
        self.assertEqual(build_news.validate_project_identity(identity, "aggregation-test"), [])
        record = self.family_member("n-6666666664", "2026-01-04", summary="One release of the family.")

        outputs = build_news.build_outputs([record], [], {"aggregation-test": identity})

        project = json.loads(outputs["_projects.json"])["aggregation-test"]
        self.assertEqual(
            (project["family_display"], project["vendor"], project["vendor_slug"], project["summary"]),
            ("AggTest", "Example Lab", "example-lab", identity["summary"]),
        )
        with self.assertRaises(build_news.ContractError):
            build_news.build_outputs([record], [], {"missing-family": {**identity, "family_slug": "missing-family"}})

    def test_index_names_the_main_item_of_a_repeat(self):
        records = [
            self.family_member(f"n-777777777{n}", f"2026-01-0{n}", summary="One release.") for n in (1, 2, 3)
        ]
        repeats = {"n-7777777772": "n-7777777771", "n-7777777773": "n-9999999999"}

        index = json.loads(build_news.build_outputs(records, repeats=repeats)["_index.json"])

        self.assertEqual({e["id"]: e.get("repeat_of") for e in index},
                         {"n-7777777771": None, "n-7777777772": "n-7777777771", "n-7777777773": None})

    def test_repeats_file_must_be_understood(self):
        with tempfile.TemporaryDirectory() as folder:
            news = Path(folder)
            self.assertEqual(build_news.load_repeats(news), {})
            (news / "decisions").mkdir()
            path = news / "decisions" / "repeats.json"
            path.write_text('{"main": {"n-2": "n-1"}}', encoding="utf-8")
            self.assertEqual(build_news.load_repeats(news), {"n-2": "n-1"})
            for broken in ("{", "[]", "{}", '{"main": {"n-2": 1}}', '{"main": {"n-3": "n-2", "n-2": "n-1"}}'):
                with self.subTest(broken=broken):
                    path.write_text(broken, encoding="utf-8")
                    with self.assertRaises(build_news.ContractError):
                        build_news.load_repeats(news)

    def test_link_rejects_incompatible_shared_metadata(self):
        left = self.item("n-4444444444", "2026-01-01", "Link Test")
        right = self.item("n-5555555555", "2026-01-02", "Link Test")
        left["links"] = [self.link("code", False, None)]
        right["links"] = [self.link("paper", True, "2026-01-02T00:00:00Z")]

        with self.assertRaisesRegex(build_news.ContractError, "conflicting non-null 'kind'"):
            build_news.aggregate_links([left, right])

    def test_link_status_is_the_newest_look_and_a_named_kind_wins(self):
        older = self.item("n-4444444444", "2026-05-01", "Link Test")
        newer = self.item("n-5555555555", "2026-12-20", "Link Test")
        older["links"] = [{**self.link("code", False, "2026-05-01T00:00:00Z"), "status": "live"}]
        newer["links"] = [{**self.link("reference", True, "2026-12-20T00:00:00Z"), "status": "unverified"}]

        link = build_news.aggregate_links([older, newer])[0]

        self.assertEqual((link["status"], link["kind"]), ("live", "code"))

    def test_link_preserves_contextual_primary_and_verification_metadata(self):
        older = self.item("n-6666666666", "2026-01-01", "Link Test")
        newer = self.item("n-7777777777", "2026-01-02", "Link Test")
        older["links"] = [self.link("other", False, None)]
        newer["links"] = [self.link("other", True, "2026-01-02T00:00:00Z")]

        link = build_news.aggregate_links([newer, older])[0]

        self.assertTrue(link["is_primary"])
        self.assertEqual(link["verified_at"], "2026-01-02T00:00:00Z")
        self.assertEqual(link["news_ids"], ["n-6666666666", "n-7777777777"])
        self.assertEqual(
            link["occurrences"],
            [
                {"news_id": "n-6666666666", "is_primary": False, "verified_at": None},
                {
                    "news_id": "n-7777777777",
                    "is_primary": True,
                    "verified_at": "2026-01-02T00:00:00Z",
                },
            ],
        )

    def test_schema_validated_must_be_literal_true(self):
        item = copy.deepcopy(self.base_item)
        item["_meta"]["schema_validated"] = False

        self.assertIn(
            "_meta.schema_validated: expected literal true",
            build_news.validate_item(item, item["id"] + ".json"),
        )

    def test_v14_item_validates_with_explicit_graph_and_knowledge_bridge(self):
        item = self.v14_item("n-8888888888", "2026-01-02")

        self.assertEqual([], build_news.validate_item(item, item["id"] + ".json"))

    def test_v14_rejects_mutable_knowledge_source_and_prompt_field(self):
        item = self.v14_item("n-8888888888", "2026-01-02")
        item["knowledge"]["source_url"] = (
            "https://raw.githubusercontent.com/AnastasiyaW/knowledge-space/"
            "master/docs/architecture/news-development-graph.md"
        )
        item["knowledge"]["prompt"] = "private-looking prompt"

        errors = build_news.validate_item(item, item["id"] + ".json")

        self.assertTrue(any("commit-addressed" in error for error in errors))
        self.assertIn("$.knowledge.prompt: private/raw field is forbidden in the public feed", errors)

    def test_development_graph_rejects_missing_cross_thread_and_forward_edges(self):
        older = self.v14_item("n-1111111111", "2026-01-01")
        cross_thread = self.v14_item(
            "n-2222222222",
            "2026-01-02",
            thread_slug="other-thread",
            predecessors=[older["id"]],
        )
        missing = self.v14_item(
            "n-3333333333",
            "2026-01-03",
            predecessors=["n-9999999999"],
        )
        forward = self.v14_item(
            "n-4444444444",
            "2026-01-04",
            predecessors=["n-5555555555"],
        )
        later = self.v14_item("n-5555555555", "2026-01-05")

        errors = build_news.validate_development_graph(
            [older, cross_thread, missing, forward, later]
        )

        self.assertTrue(any("different development thread" in error for error in errors))
        self.assertTrue(any("references missing" in error for error in errors))
        self.assertTrue(any("must be strictly earlier" in error for error in errors))

    def test_project_aggregates_explicit_development_threads(self):
        older = self.v14_item("n-1111111111", "2026-01-01")
        newer = self.v14_item(
            "n-2222222222", "2026-01-02", predecessors=[older["id"]]
        )

        project = build_news.aggregate_project("aggregation-test", [newer, older])

        self.assertEqual(project["organization"]["slug"], "happyin")
        self.assertEqual(
            project["development_threads"],
            [
                {
                    "slug": "news-knowledge-graph",
                    "display": "News and knowledge graph",
                    "first_seen": "2026-01-01",
                    "last_seen": "2026-01-02",
                    "latest_news_id": "n-2222222222",
                    "news_ids": ["n-1111111111", "n-2222222222"],
                }
            ],
        )

    def test_organization_joins_direct_news_and_owned_projects(self):
        project_item = self.v14_item("n-1111111111", "2026-01-01")
        company_item = self.v14_item(
            "n-2222222222", "2026-01-02", scope="organization"
        )
        company_item["project"] = {
            key: None for key in build_news.PROJECT_REQUIRED_FIELDS
        }
        company_item["facets"]["projects"] = []

        organizations = build_news.aggregate_organizations([company_item, project_item])
        company = organizations["happyin"]

        self.assertEqual(company["project_slugs"], ["aggregation-test"])
        self.assertEqual(company["direct_news_ids"], ["n-2222222222"])
        self.assertEqual(company["news_ids"], ["n-1111111111", "n-2222222222"])
        self.assertEqual(company["development_threads"][0]["slug"], "news-knowledge-graph")



class SourcePermalinkTest(unittest.TestCase):
    """The pipeline writes source.permalink since 2026-11-22; the builder admits exactly that."""

    def errors(self, source):
        errors = []
        build_news.validate_source(errors, {"source": source})
        return errors

    def test_anchor_post_permalink_is_admitted(self):
        self.assertEqual([], self.errors({"posted_at": "2026-11-26", "excerpt": "x",
                                          "permalink": "https://t.me/GreenNeuralRobots/14550"}))
        self.assertEqual([], self.errors({"posted_at": "2026-11-26", "excerpt": "x"}))

    def test_other_permalinks_and_fields_are_refused(self):
        for bad in ("https://t.me/other/1", "http://t.me/GreenNeuralRobots/1", 14550,
                    "https://t.me/GreenNeuralRobots/1?x=1"):
            with self.subTest(permalink=bad):
                self.assertIn("source.permalink: expected https://t.me/GreenNeuralRobots/<post id>",
                              self.errors({"posted_at": "2026-11-26", "excerpt": "x", "permalink": bad}))
        self.assertIn("source.url: unexpected field",
                      self.errors({"posted_at": "2026-11-26", "excerpt": "x", "url": "https://example.com"}))

if __name__ == "__main__":
    unittest.main()
