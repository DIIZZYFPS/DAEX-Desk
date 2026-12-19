"""What the tools that read without asking keep out of (tools.py).

    python -m unittest tests.test_tools
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO)]

import tools  # noqa: E402


class HomeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        for name, text in {".ssh/id": "needle key", ".netrc": "needle login", ".config/daex/secrets.json": "needle",
                           ".config/app.ini": "needle setting", "Documents/a.txt": "needle here", ".cache/b.txt": "needle cached"}.items():
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text(text)
        (self.home / "Documents/link").symlink_to(self.home / ".ssh/id")
        for patch in (mock.patch.object(Path, "home", lambda: self.home), mock.patch.dict(os.environ)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ.pop("XDG_STATE_HOME", None)
        self.use(self.home)

    def use(self, root):
        self.tools = {t.name: t.run for t in tools.read_only_tools(root)}

    def test_keys_in_a_home_folder_are_closed(self):
        for path in (".ssh/id", ".netrc", ".config/daex/secrets.json", "Documents/../.ssh/id", "Documents/link"):
            with self.assertRaises(tools.OutsideRoot, msg=path):
                self.tools["read_file"](path)
        for tool in ("list_dir", "find_files", "search"):
            with self.assertRaises(tools.OutsideRoot):
                self.tools[tool](**({"path": ".ssh"} | ({} if tool == "list_dir" else {"pattern": "needle"})))
        listed = self.tools["list_dir"](depth=3)
        self.assertIn(".ssh [closed", listed)
        self.assertNotIn("secrets.json", listed)

    def test_searching_home_passes_over_keys_and_caches_and_begins_with_the_users_folders(self):
        lines = self.tools["search"]("needle").splitlines()
        self.assertEqual([line.split(":")[0] for line in lines[1:]], ["Documents/a.txt", ".config/app.ini"])
        self.assertIn("2 files", self.tools["find_files"]("*.[ti]*"))
        self.assertIn("needle cached", self.tools["read_file"](".cache/b.txt"))  # named outright, it is no secret

    def test_a_folder_in_home_is_as_it_was(self):
        self.use(self.home / "Documents")
        self.assertIn("needle here", self.tools["read_file"]("a.txt"))
        self.use(self.home / ".ssh")  # opened as the project itself: that was the user's choice
        self.assertIn("needle key", self.tools["read_file"]("id"))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no pipes here")
    def test_a_pipe_is_not_waited_for(self):
        os.mkfifo(self.home / "Documents/pipe")
        self.assertIn("1 matches", self.tools["search"]("needle", path="Documents"))
        self.assertIn("not a plain file", self.tools["read_file"]("Documents/pipe"))

    def test_a_long_search_stops_and_says_where(self):
        with mock.patch.object(tools, "SEARCH_SECONDS", -1):
            self.assertIn("stopped after", self.tools["search"]("needle"))
            self.assertIn("smaller folder", self.tools["find_files"]("*"))


if __name__ == "__main__":
    unittest.main()
