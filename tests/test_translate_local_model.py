import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import translate_local_model as t  # noqa: E402


class ParseAnswer(unittest.TestCase):
    def test_reasoning_and_fence_are_dropped(self):
        text = '<think>plan</think>\n```json\n{"title": "Заголовок"}\n```'
        self.assertEqual(t.parse_answer(text), {"title": "Заголовок"})

    def test_text_around_the_object_is_ignored(self):
        self.assertEqual(t.parse_answer('Here: {"a": "b"} done'), {"a": "b"})

    def test_no_object_is_an_error(self):
        with self.assertRaises(ValueError):
            t.parse_answer("no json here")


class LoadWork(unittest.TestCase):
    def test_answered_ids_are_not_asked_again(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "ru-000.json").write_text(json.dumps(
                {"lang": "ru", "instructions": "x", "items": {"n-1": {"title": "A"}, "n-2": {"title": "B"}}}),
                encoding="utf-8")
            (folder / "ru-000.answer.json").write_text(json.dumps({"n-1": {"title": "А"}}), encoding="utf-8")
            work, answers = t.load_work(folder, None)
        self.assertEqual([item_id for _, item_id, _, _ in work], ["n-2"])
        self.assertEqual(answers["ru-000"], {"n-1": {"title": "А"}})


if __name__ == "__main__":
    unittest.main()
