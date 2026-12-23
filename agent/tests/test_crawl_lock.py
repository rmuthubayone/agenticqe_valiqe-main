"""Two crawls never write the same output folder at once."""

import json
import subprocess
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402


class CrawlLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "out"
        self.out.mkdir()

    def test_a_second_crawl_of_the_folder_is_refused_in_plain_words(self):
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); import crawler, time; "
             "crawler.hold_output_folder(sys.argv[2]); print('held', flush=True); time.sleep(30)",
             str(Path(crawler.__file__).parent), str(self.out)], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            with self.assertRaises(RuntimeError) as caught:
                crawler.hold_output_folder(self.out)
            self.assertIn("another crawl is writing", str(caught.exception))
        finally:
            holder.kill()
            holder.wait()
        for _ in range(40):                       # the killed crawl left nothing behind (the system lets go)
            try:
                crawler.hold_output_folder(self.out)
                break
            except RuntimeError:
                time.sleep(0.1)
        else:
            self.fail("the lock of a killed crawl was not released")
        crawler._CRAWL_LOCKS.close()

    def test_main_refuses_and_lets_go_when_it_ends(self):
        config = Path(self.tmp.name) / "c.json"
        config.write_text(json.dumps({"app": "x", "pages": []}), encoding="utf-8")
        with crawl_patch.object(crawler, "load_config", return_value={"app": "x"}), \
                crawl_patch.object(crawler, "hold_output_folder", side_effect=RuntimeError("another crawl is writing")):
            self.assertEqual(crawler.main(["--config", str(config), "--out", str(self.out)]), 1)
        with crawl_patch.object(crawler, "load_config", return_value={"app": "x"}), \
                crawl_patch.object(crawler, "crawl_pages", return_value=[]), \
                crawl_patch.object(crawler, "name_pages"), crawl_patch.object(crawler, "write_run_summary"):
            crawler.main(["--config", str(config), "--out", str(self.out), "--no-index"])
        crawler.hold_output_folder(self.out)      # main's own lock was let go at its end
        crawler._CRAWL_LOCKS.close()


if __name__ == "__main__":
    unittest.main()
