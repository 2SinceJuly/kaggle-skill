"""Exercise local research and download planning without network access or credentials."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import solution_library as library


class SolutionLibraryTests(unittest.TestCase):
    def test_cards_preserve_sources_and_unique_competition_posts(self):
        raw = [json.loads(line) for path in library.LIBRARY.glob("records-*.jsonl")
               for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        cards = library.records()
        self.assertEqual(len(raw), len(cards))
        keys = set()
        for card in cards:
            slug = card["competition"].casefold()
            key = (slug, card.get("topic_id") or card["url"].rstrip("/").casefold())
            self.assertNotIn(key, keys)
            keys.add(key)
            if card.get("placement") is not None:
                self.assertGreater(card["placement"], 0)
                self.assertTrue(card["evidence"])
        patent = [c for c in cards if c["competition"] == "us-patent-phrase-to-phrase-matching"
                  and c["author"] == "gezi" and c["placement"] == 1]
        self.assertEqual(len(patent), 1)
        self.assertEqual(patent[0]["topic_id"], 332243)
        self.assertTrue(any("uspto.gov/" in url for url in patent[0]["additional_evidence_urls"]))

    def test_manual_writeup_search_and_explicit_request(self):
        card = library.search(["THLUO"])[0]
        self.assertEqual((card["author"], card["placement"]), ("THLUO", 6))
        self.assertNotIn(card["url"], library.source_targets([card]))
        result, = library.sync([card], Path(os.devnull), workers=1, urls=[card["url"]])
        self.assertFalse(result["ok"])
        self.assertIn("topic_id", result["error"])
        self.assertIn("/discussion/", result["error"])

    def test_default_sync_skips_only_the_manual_link(self):
        cards = library.records()
        manual = next(c for c in cards if "/writeups/" in c["url"] and not c.get("topic_id") and c["public_code"])
        numbered = next(c for c in cards if "/writeups/" in c["url"] and c.get("topic_id"))
        with patch.object(library, "snapshot", return_value={"directory": "mock"}) as snapshot:
            results = library.sync([manual, numbered], Path(os.devnull), workers=1)
        urls = {item["url"] for item in results}
        self.assertNotIn(manual["url"], urls)
        self.assertIn(manual["public_code"], urls)
        self.assertIn(numbered["url"], urls)
        self.assertIn((numbered["url"], numbered["topic_id"]), {call.args[:2] for call in snapshot.call_args_list})

    def test_targeted_sync_keeps_metadata_and_accepts_new_discussions(self):
        cards = library.records()
        notebook = next(c for c in cards if c.get("notebook_version"))
        writeup = next(c for c in cards if "/writeups/" in c["url"] and c.get("topic_id"))
        extra = "https://www.kaggle.com/competitions/example/discussion/123"
        targets = library.source_targets(cards, [notebook["url"], writeup["url"], extra])
        self.assertEqual(len(targets), 3)
        self.assertEqual(targets[notebook["url"]][1:], (notebook["notebook_version"], notebook["source_sha256"]))
        self.assertEqual(targets[writeup["url"]][0], writeup["topic_id"])
        self.assertEqual(targets[extra], (None, None, None))

    def test_stats_distinguish_ranks_and_downloadable_urls(self):
        cards = [
            dict(competition="demo", kind="solution", placement=1,
                 url="https://www.kaggle.com/competitions/demo/writeups/first",
                 public_code="https://github.com/example/first"),
            dict(competition="Demo", kind="discussion", placement=154,
                 url="https://www.kaggle.com/competitions/demo/discussion/5", topic_id=5),
            dict(competition="another", kind="solution", placement=None,
                 url="https://www.kaggle.com/code/example/demo", public_code="https://github.com/example/first"),
        ]
        stream = StringIO()
        with patch.object(library, "records", return_value=cards), redirect_stdout(stream), \
                patch.object(sys, "argv", ["library", "stats", "--verify", "--cache", os.devnull]):
            library.main()
        result = json.loads(stream.getvalue())
        self.assertEqual((result["records"], result["competitions"]), (3, 2))
        self.assertEqual((result["ranked"], result["ranked_solutions"]), (2, 1))
        self.assertEqual((result["source_urls"], result["syncable_source_urls"], result["manual_source_urls"]), (4, 3, 1))
        self.assertEqual((result["cached_source_urls"], result["verified_source_urls"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
