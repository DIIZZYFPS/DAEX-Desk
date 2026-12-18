"""How much agents may use (budget.py), and what leads remember (leads.py).

    python -m unittest discover tests
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import budget  # noqa: E402
import leads  # noqa: E402


class BudgetTest(unittest.TestCase):
    def test_a_line_is_read_as_it_is_meant(self):
        for text, limit in {"2h": {"seconds": 7200}, "30m": {"seconds": 1800}, "90 min": {"seconds": 5400}, "20 turns": {"turns": 20},
                            "500k tokens": {"tokens": 500_000}, "1.5M tokens": {"tokens": 1_500_000}, "1,000,000 tokens": {"tokens": 1_000_000},
                            "$5": {"cost": 5}, "2h, 500k tokens and $1.50": {"seconds": 7200, "tokens": 500_000, "cost": 1.5}, "": {}, "off": {}}.items():
            self.assertEqual(budget.parse(text), limit, text)
        for text in ("5", "two hours", "5 apples", "0 turns", "-2h", "500k"):
            with self.assertRaises(ValueError, msg=text):
                budget.parse(text)

    def test_words(self):
        self.assertEqual(budget.words({"turns": 1, "seconds": 5400, "tokens": 12_300, "cost": 0.5}), "1 turn, 1h 30m, 12k tokens, $0.50")
        self.assertEqual(budget.words({}), "nothing")
        self.assertEqual(budget.over({"turns": 2, "cost": 1}, {"turns": 2, "cost": 5}), ["turns"])
        self.assertEqual(budget.over({"turns": 8}, {"turns": 10}, budget.WARN), ["turns"])


class MemoryTest(unittest.TestCase):
    def test_what_is_kept_says_when_its_files_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "a.py").write_text("1")
            (root / "b.py").write_text("1")
            leads.remember(root, "Back End", "the parser is in a.py, as b.py needs it without the server", ["a.py", "b.py", "../x"])
            leads.remember(root, "docs", "one page for each command")
            self.assertEqual(leads.names(root), ["back-end", "docs"])
            self.assertNotIn("changed since", leads.digest(root, "back-end"))
            (root / "a.py").write_text("2")
            (root / "b.py").unlink()
            self.assertIn("a.py (changed since), b.py (gone), ../x", leads.digest(root, "back-end"))
            self.assertIn("back-end", leads.look_up(root, "where is the parser?"))
            self.assertIn("Nothing about that (leads here: back-end, docs)", leads.look_up(root, "zebra"))
            for i in range(400):
                leads.remember(root, "docs", f"note {i} " + "x" * 2000)
            self.assertEqual(len(leads.entries(root, "docs")), leads.KEEP)
            self.assertLessEqual(len(leads.digest(root, "docs")), leads.DIGEST_CHARS)
            self.assertIn("note 399", leads.digest(root, "docs"))
            for name in ("../x", "icarus", ""):
                if name != "../x":
                    with self.assertRaises(ValueError):
                        leads.name_for(name)
            self.assertEqual(leads.name_for("../x"), "x")


if __name__ == "__main__":
    unittest.main()
