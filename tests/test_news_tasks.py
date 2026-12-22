"""news/_tasks.json: the task of each published item, written by the news pipeline."""
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TASKS = ("generate", "edit", "upscale", "video", "train", "control", "animation", "audio", "speed", "3d")


def problems(document, known_ids):
    if document.get("schema") != "diffusion-love/news-tasks/1" or not isinstance(document.get("items"), dict):
        return ["not a diffusion-love/news-tasks/1 document"]
    items = document["items"]
    found = [] if document.get("total") == len(items) else [f"total is not {len(items)}"]
    for news_id, tasks in items.items():
        if news_id not in known_ids:
            found.append(f"{news_id}: no such item")
        if not isinstance(tasks, list) or tasks != [task for task in TASKS if task in tasks]:
            found.append(f"{news_id}: {tasks!r} is not a list of known tasks in their order")
    return found


class NewsTasksTest(unittest.TestCase):
    def test_the_published_list_names_published_items_and_known_tasks(self):
        content = (ROOT / "news" / "_tasks.json").read_text(encoding="utf-8")
        index = (ROOT / "news" / "_index.json").read_text(encoding="utf-8")
        document = json.loads(content)
        self.assertEqual(problems(document, set(re.findall(r'"(n-[0-9a-f]{10})"', index))), [])
        self.assertTrue(document["items"])

    def test_a_broken_list_is_named(self):
        good = {"schema": "diffusion-love/news-tasks/1", "total": 1, "items": {"n-1": ["edit", "video"]}}
        self.assertEqual(problems(good, {"n-1"}), [])
        self.assertTrue(problems(good, {"n-2"}))
        self.assertTrue(problems({**good, "total": 2}, {"n-1"}))
        self.assertTrue(problems({**good, "schema": "x"}, {"n-1"}))
        for tasks in (["cooking"], ["video", "edit"], ["edit", "edit"], "edit"):
            self.assertTrue(problems({**good, "items": {"n-1": tasks}}, {"n-1"}), tasks)


if __name__ == "__main__":
    unittest.main()
