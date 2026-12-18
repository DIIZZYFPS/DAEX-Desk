"""web.py: pages as text, searches, and which addresses are opened. Nothing here leaves the machine.

    python -m unittest discover tests
"""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import web  # noqa: E402

PAGE = """<html><head><title>The  Guide</title><style>p{}</style></head><body>
<nav><a href="/menu">Menu</a></nav><h1>Start</h1><p>Read the
<a href="next?a=1&amp;b=2">next <b>part</b></a>.</p><ul><li>one<li>two</ul><ul><li></ul>
<pre>a
  b</pre><script>ignore()</script><p>End &amp; done</p></body></html>"""


class WebTest(unittest.TestCase):
    def setUp(self):
        test, self.got = self, []

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                size = int(self.headers.get("Content-Length") or 0)
                test.got.append((self.path, self.headers.get("Authorization"), self.rfile.read(size).decode()))
                if self.path == "/away":
                    self.send_response(302)
                    self.send_header("Location", "http://169.254.169.254/latest")
                    return self.end_headers()
                kind, body = "text/html", PAGE
                if self.path.startswith("/search"):
                    kind, body = "application/json", json.dumps({"results": [
                        {"title": "The\nGuide", "url": test.url + "/guide", "content": "word " * 200}, {"title": "no address"}]})
                elif self.path == "/extract":
                    kind, body = "application/json", json.dumps({"results": [{"raw_content": "rendered"}]})
                elif self.path == "/image":
                    kind = "image/png"
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.end_headers()
                self.wfile.write(body.encode())
            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.cfg = {"search": "off"}
        self.web = web.Web(lambda: {"web": self.cfg}, lambda: 60)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("TAVILY_API_KEY", None)

    def open(self):
        """The test's server counts as public; the rest is checked as ever."""
        real = web.public
        patch = mock.patch.object(web, "public", lambda url: None if url.startswith(self.url) else real(url))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_page_is_its_words_and_links_a_part_at_a_time(self):
        self.open()
        self.assertEqual(web.fetch(self.url + "/guide"),
                         f"The Guide\n\n# Start\n\nRead the [next part]({self.url}/next?a=1&b=2).\n\n- one\n- two\n\na\n  b\n\nEnd & done")
        self.web.saw(f"see {self.url}/guide.")
        first = self.web.read(self.url + "/guide")
        self.assertTrue(first.startswith(web.MARK))
        self.assertIn("web_read with offset=60", first)
        self.assertIn("end of page]", self.web.read(self.url + "/guide", 60))
        self.assertEqual(len(self.got), 2)  # the second part came from the first fetch
        self.web.saw(self.url + "/image")
        self.assertIn("image/png", self.web.read(self.url + "/image"))

    def test_only_addresses_it_was_shown_are_opened(self):
        self.open()
        self.web.saw(f"see {self.url}/guide")
        self.assertIn("Not opened", self.web.read(self.url + "/guide?what=it-knows"))
        self.assertEqual(self.got, [])
        self.web.page = lambda: 1000
        self.web.read(self.url + "/guide")
        self.assertIn("# Start", self.web.read(self.url + "/next?a=1&b=2"))  # a link on that page

    def test_this_machine_and_its_network_are_not_opened_by_any_road(self):
        for url in (self.url, "http://localhost:1/", "http://10.0.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://100.100.1.1/"):
            self.web.shown.add(web.same(url))
            self.assertIn("only public pages", self.web.read(url), url)
        self.assertEqual(self.got, [])
        self.open()
        self.web.saw(self.url + "/away")
        self.assertIn("only public pages", self.web.read(self.url + "/away"))  # a redirect

    def test_searching(self):
        self.assertIn("not set up", self.web.search("x"))
        self.cfg = {"search": "searxng", "url": self.url}
        found = self.web.search("a b")
        self.assertEqual(self.got[-1][0], "/search?q=a+b&format=json")
        self.assertIn(f"1. The Guide\n   {self.url}/guide\n   word word", found)
        self.assertNotIn("2.", found)
        self.cfg = {"search": "tavily", "url": self.url, "key": "k"}
        self.web.search("a b", 50)
        path, key, body = self.got[-1]
        self.assertEqual((path, key, json.loads(body)), ("/search", "Bearer k", {"query": "a b", "max_results": 10}))
        self.open()
        self.assertIn("rendered", self.web.read(self.url + "/guide"))  # shown by the search
        self.server.shutdown()
        self.server.server_close()
        self.assertIn("The search failed", self.web.search("x"))


if __name__ == "__main__":
    unittest.main()
