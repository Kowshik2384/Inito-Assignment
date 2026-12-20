import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

from crashcat.web import make_server
from tests.helpers import NAN, TIMEOUT, TempDir, report_text


class WebTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.server = make_server(self.tmp.db, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as response:
            return response.read().decode("utf-8")

    def post(self, path, data: bytes, content_type="application/x-www-form-urlencoded"):
        request = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": content_type})
        with urllib.request.urlopen(request) as response:
            return response.read().decode("utf-8")

    def test_ingest_browse_and_reset(self):
        self.assertIn("No issues yet", self.get("/"))
        path = self.tmp.write("w1.txt", report_text("r_1", *NAN) + report_text("r_1", *NAN))
        page = self.post("/ingest", urllib.parse.urlencode({"path": path}).encode())
        self.assertIn("Processed file #1: w1.txt", page)
        self.assertIn("ISSUE-0001", page)
        self.assertIn("IllegalArgumentException in MoodChart.drawAverage", page)

        issue = self.get("/issue/ISSUE-0001")
        for expected in ("Example stack trace", "com.example.insights.MoodChart.drawAverage", "History",
                         "View all 1 reports", "4.1.0"):
            self.assertIn(expected, issue)
        self.assertIn("r_1", self.get("/issue/1/reports"))

        self.post("/reset", b"")
        self.assertIn("No issues yet", self.get("/"))

    def test_upload(self):
        boundary = "----crashcat"
        content = report_text("r_9", *TIMEOUT).encode()
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"week9.txt\"\r\n"
                f"Content-Type: text/plain\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        page = self.post("/upload", body, f"multipart/form-data; boundary={boundary}")
        self.assertIn("Processed file #1: week9.txt", page)
        self.assertIn("SocketTimeoutException", page)

    def test_bad_input_is_handled(self):
        self.assertIn("No such file", self.post("/ingest", b"path=does-not-exist.txt"))

    def test_unknown_pages_are_404(self):
        for path in ("/issue/42", "/issue/42/reports", "/nowhere"):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    self.get(path)
                self.assertEqual(caught.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
