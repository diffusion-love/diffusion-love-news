import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("publish_paths", ROOT / "scripts" / "publish_paths.py")
pp = importlib.util.module_from_spec(SPEC)
sys.modules["publish_paths"] = pp  # dataclasses resolve annotations through sys.modules
SPEC.loader.exec_module(pp)

DAY = "2026-07-01"
OPEN, OWN, ARTICLE, REPEAT = "n-aaaaaaaaaa", "n-bbbbbbbbbb", "n-cccccccccc", "n-dddddddddd"
KB = "https://happyin.space/projects/demo/"


def write(root: Path, rel: str, value) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(json.dumps(value), encoding="utf-8")


class Site:
    """The site as the index policy describes it; a test breaks one page and expects one finding."""

    def __init__(self, root: Path):
        source = {OPEN: "https://example.org/a", OWN: "https://diffusion.love/project/demo",
                  ARTICLE: "https://example.org/c", REPEAT: "https://example.org/a"}
        title = {OPEN: "Demo ships", OWN: "Own page", ARTICLE: "Explained", REPEAT: "demo ships "}
        langs = ("en", *pp.LOCALES)
        for i in source:
            item = {"id": i, "source": {"posted_at": DAY}}
            if i == ARTICLE:
                item["knowledge"] = {"article_url": KB}
            write(root, f"news/items/{i}.json", item)
        write(root, "news/_index.json", [{"id": i, "date": DAY, "title": title[i], "primary_link": source[i]} for i in source])
        write(root, "news/_published.json", {"items": {i: {"published": DAY, "modified": DAY, "locales": {}} for i in source}})
        for lang in pp.LOCALES:
            write(root, f"news/translations/{lang}/_index.json", {i: {} for i in source})
        self.root, self.pages, self.split = root, {}, False
        for i in source:
            for lang in langs:
                offered = i == OPEN and lang in ("en", "ru")
                canonical = {ARTICLE: KB, REPEAT: pp.page_url(lang, OPEN)}.get(i, pp.page_url(lang, i))
                self.pages[pp.page_url(lang, i)] = {
                    "canonical": canonical, "noindex": not offered and i in (OPEN, OWN),
                    "alternates": {o: pp.page_url(o, i) for o in ("en", "ru")} if offered else {}}
        self.sitemap = [pp.page_url(lang, OPEN) for lang in ("en", "ru")]

    def get(self, url: str, **_) -> tuple[int, str]:
        if self.split and url.endswith("/sitemap.xml"):
            return 200, "<sitemapindex>" + "".join(f"<loc>{pp.SITE}/sitemap-{n}.xml</loc>" for n in (1, 2)) + "</sitemapindex>"
        if self.split and "/sitemap-" in url:
            return 200, f"<loc>{self.sitemap[int(url[-5]) - 1]}</loc><lastmod>{DAY}</lastmod>"
        if url.endswith("/sitemap.xml"):
            return 200, "".join(f"<loc>{u}</loc><lastmod>{DAY}</lastmod>" for u in self.sitemap)
        page = self.pages.get(url)
        if page is None:
            return 200, KB if url.endswith("llms-full.txt") else "{}"
        robots = '<meta name="robots" content="noindex,follow" />' if page["noindex"] else ""
        links = "".join(f'<link rel="alternate" hreflang="{k}" href="{v}" />' for k, v in page["alternates"].items())
        return 200, (f'<link rel="canonical" href="{page["canonical"]}" />{robots}{links}'
                     f'{{"@type":"NewsArticle","datePublished":"{DAY}"}}')


class PublishLiveTest(unittest.TestCase):
    def findings(self, damage=lambda site: None) -> set[tuple[str, str]]:
        with tempfile.TemporaryDirectory() as tmp:
            site = Site(Path(tmp))
            damage(site)
            report = pp.run_live(Path(tmp), [OPEN, OWN, ARTICLE, REPEAT], None, get=site.get)
            self.assertEqual(report.checked, 4)
            self.assertEqual(report.unknown, [])
            return {tuple(line.split()[1:3]) for line in report.fails}

    def test_the_site_as_the_policy_describes_it_is_clean(self):
        self.assertEqual(self.findings(), set())

    def test_an_item_taken_off_the_site_answers_404(self):
        gone = "n-00000000ff"
        for code, expected in ((404, set()), (200, {("S11.taken_down", gone + ":")})):
            with tempfile.TemporaryDirectory() as tmp:
                site = Site(Path(tmp))
                (site.root / "news" / "decisions").mkdir(parents=True)
                write(site.root, pp.TAKEN_DOWN, {"rejected": [{"id": gone, "reason": "old release"}]})
                get = lambda url, **kw: (code, "") if url == pp.page_url("en", gone) else site.get(url, **kw)
                report = pp.run_live(Path(tmp), [gone], None, get=get)
                self.assertEqual(report.checked, 1)
                self.assertEqual({tuple(line.split()[1:3]) for line in report.fails}, expected)

    def test_a_map_in_parts_is_read_whole(self):
        def split(site):
            site.split = True
        self.assertEqual(self.findings(split), set())

    def test_an_offered_page_that_answers_noindex_is_found(self):
        def damage(site):
            site.pages[pp.page_url("ru", OPEN)]["noindex"] = True
        self.assertEqual(self.findings(damage), {("S10.robots", OPEN + ":")})

    def test_an_offered_page_missing_from_the_map_is_found(self):
        self.assertEqual(self.findings(lambda site: site.sitemap.pop()), {("S5.sitemap", OPEN + ":")})

    def test_a_closed_language_left_open_is_found(self):
        def damage(site):
            site.pages[pp.page_url("de", OPEN)]["noindex"] = False
            site.sitemap.append(pp.page_url("de", OPEN))
        self.assertEqual(self.findings(damage), {("S10.robots", OPEN + ":"), ("S5.sitemap", OPEN + ":")})

    def test_a_translation_older_than_its_text_counts_as_absent(self):
        # 2026-12-25: 21 items with new English texts answered in German with the English page, as designed
        def rewritten(modified):
            def damage(site):
                write(site.root, "news/translations/de/_index.json",
                      {OPEN: {"fresh": False}, OWN: {}, ARTICLE: {}, REPEAT: {}})
                days = {i: {"published": DAY, "modified": DAY, "locales": {}} for i in (OPEN, OWN, ARTICLE, REPEAT)}
                days[OPEN]["modified"] = modified
                write(site.root, "news/_published.json", {"items": days})
                site.pages[pp.page_url("de", OPEN)].update(canonical=pp.page_url("en", OPEN), noindex=False)
                site.pages[pp.page_url("de", REPEAT)]["canonical"] = pp.page_url("en", OPEN)
            return damage
        lastmod = {("S6.lastmod", OPEN + ":")}  # the fixture's map keeps the old day
        self.assertEqual(self.findings(rewritten(date.today().isoformat())) - lastmod, set())
        self.assertIn(("S9.locales", OPEN + ":"), self.findings(rewritten(DAY)))

    def test_a_repeat_the_feed_names_points_to_its_main_item(self):
        # 2026-12-25: n-35210a9d45 (Molmo 3, 4 December) is a repeat of n-a79c354294 (3 December, another headline)
        index = [{"id": "n-1", "date": "2026-12-04", "title": "Molmo 3 is out", "repeat_of": "n-9"},
                 {"id": "n-2", "date": "2026-12-04", "title": "molmo 3 is out "},
                 {"id": "n-9", "date": "2026-12-03", "title": "Molmo 3 released"},
                 {"id": "n-3", "date": "2026-12-03", "title": "Molmo 3 released"},
                 {"id": "n-4", "date": "2026-12-03", "title": "Alone", "repeat_of": "n-gone"}]
        self.assertEqual(pp.repeats_of(index), {"n-1": "n-9", "n-3": "n-9"})

    def test_a_repeat_with_its_own_canonical_is_found(self):
        def damage(site):
            site.pages[pp.page_url("fr", REPEAT)]["canonical"] = pp.page_url("fr", REPEAT)
        self.assertEqual(self.findings(damage), {("S3.canonical", REPEAT + ":")})


if __name__ == "__main__":
    unittest.main()
