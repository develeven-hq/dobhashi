"""Real-path tests for Task 1: affix seeds, tombstones, revision coherence, and seed diffs."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from db import DEFAULT_AFFIX_JSON, DobhashiDB
from engine import DobhashiEngine


class TestSeedTombstonesAndAffixCRUD(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "workbench_test.db"
        self.db = DobhashiDB(db_path=self.db_path)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_deleted_seed_lexicon_and_suffix_do_not_resurrect_on_reseed(self) -> None:
        self.assertTrue(DEFAULT_AFFIX_JSON.exists())
        self.assertIsNotNone(self.db.get_lexicon_entry("জরুরি"))
        self.assertIn("ভাবে", {s.bn_suffix for s in self.db.get_suffix_rules()})

        rev0 = self.db.get_lexicon_revision()
        self.assertTrue(self.db.delete_lexicon_entry("জরুরি", deleted_by="tester"))
        rev1 = self.db.get_lexicon_revision()
        self.assertGreater(rev1, rev0)

        self.assertTrue(self.db.delete_suffix_rule("ভাবে", deleted_by="tester"))
        rev2 = self.db.get_lexicon_revision()
        self.assertGreater(rev2, rev1)

        # Force re-seed must honor tombstones for both lexicon and suffix rules
        self.assertTrue(self.db.seed_defaults(force=True))
        self.assertIsNone(self.db.get_lexicon_entry("জরুরি"))
        self.assertNotIn("ভাবে", {s.bn_suffix for s in self.db.get_suffix_rules()})

        # Re-upserting 'জরুরি' clears its tombstone and keeps it present across reseed
        restored = self.db.upsert_lexicon_entry(
            "জরুরি",
            "ضروری",
            "ضَرُورِی",
            "dʒoruri",
            category="loanword",
            origin="arabic",
        )
        self.assertEqual(restored.pa_clean, "ضروری")
        self.assertTrue(self.db.seed_defaults(force=True))
        self.assertIsNotNone(self.db.get_lexicon_entry("জরুরি"))

    def test_prefix_and_suffix_crud_updates_revision_and_engine(self) -> None:
        with DobhashiDB(db_path=self.db_path) as db2, \
             DobhashiEngine(db=self.db) as eng1, \
             DobhashiEngine(db=db2) as eng2:
            # Warm both engines' caches
            self.assertEqual(eng1.transliterate("খুশখবর", log_unknown=False).tokens[0]["source_layer"], "g2p_fallback")
            self.assertEqual(eng2.transliterate("খুশখবর", log_unknown=False).tokens[0]["source_layer"], "g2p_fallback")

            rev_start = self.db.get_lexicon_revision()

            pref = self.db.upsert_prefix_rule("খুশ", "خوش", "خُوش", updated_by="tester")
            self.assertEqual(pref.bn_prefix, "খুশ")
            rev_after_pref = self.db.get_lexicon_revision()
            self.assertGreater(rev_after_pref, rev_start)

            suff = self.db.upsert_suffix_rule("খানাটি", "خانہ\u200cٹی", "خانَہ\u200cٹِی", updated_by="tester")
            self.assertEqual(suff.bn_suffix, "খানাটি")
            rev_after_suff = self.db.get_lexicon_revision()
            self.assertGreater(rev_after_suff, rev_after_pref)

            # Second engine with its OWN DobhashiDB connection must see updates without manual refresh_cache()
            res_pref = eng2.transliterate("খুশখবর", log_unknown=False)
            self.assertEqual(res_pref.tokens[0]["source_layer"], "affix+root")
            self.assertEqual(res_pref.tokens[0]["clean"], "خوش\u200cخبر")

            res_suff = eng2.transliterate("কিতাবখানাটি", log_unknown=False)
            self.assertEqual(res_suff.tokens[0]["source_layer"], "stem+suffix")
            self.assertIn("خانہ\u200cٹی", res_suff.tokens[0]["clean"])

            # Delete both custom affixes and verify revision bumps + second engine updates
            self.assertTrue(self.db.delete_prefix_rule("খুশ", deleted_by="tester"))
            self.assertTrue(self.db.delete_suffix_rule("খানাটি", deleted_by="tester"))
            self.assertGreater(self.db.get_lexicon_revision(), rev_after_suff)
            self.assertFalse(self.db.delete_prefix_rule("খুশ"))
            self.assertFalse(self.db.delete_suffix_rule("খানাটি"))

            self.assertEqual(
                eng2.transliterate("খুশখবর", log_unknown=False).tokens[0]["source_layer"],
                "g2p_fallback",
            )

    def test_preview_with_candidate_simulates_root_without_persisting(self) -> None:
        with DobhashiEngine(db=self.db) as engine:
            orig_entry = self.db.get_lexicon_entry("কিতাব")
            self.assertIsNotNone(orig_entry)
            assert orig_entry is not None
            orig_clean = orig_entry.pa_clean

            # Warm cache
            before = engine.transliterate("কিতাবগুলোতে", log_unknown=False)
            self.assertIn(orig_clean, before.clean)

            preview = engine.preview_with_candidate(
                "কিতাবগুলোতে",
                {
                    "bn_word": "কিতাব",
                    "pa_clean": "کتاب_TEST",
                    "pa_vocalized": "کِتاب_TEST",
                    "ipa": "kitab",
                    "origin": "arabic",
                    "category": "loanword",
                    "allow_suffix_split": True,
                },
            )
            self.assertEqual(preview.tokens[0]["source_layer"], "stem+suffix")
            self.assertIn("کتاب_TEST", preview.clean)
            self.assertIn("کِتاب_TEST", preview.vocalized)

            # Neither DB nor cached engine state changed
            after_entry = self.db.get_lexicon_entry("কিতাব")
            self.assertIsNotNone(after_entry)
            assert after_entry is not None
            self.assertEqual(after_entry.pa_clean, orig_clean)

            after = engine.transliterate("কিতাবগুলোতে", log_unknown=False)
            self.assertNotIn("کتاب_TEST", after.clean)
            self.assertIn(orig_clean, after.clean)

            # Previewing an unseen word does not log it to review_queue
            engine.preview_with_candidate(
                "অদেখাশব্দপ্রিভিউ",
                {"bn_word": "অন্যশব্দ", "pa_clean": "دیگر"},
            )
            self.assertNotIn(
                "অদেখাশব্দপ্রিভিউ",
                {item.bn_word for item in self.db.get_review_queue(limit=200)},
            )

    def test_get_seed_diff_reports_added_modified_and_deleted(self) -> None:
        # Clean seed state should have empty diffs across all buckets
        clean_diff = self.db.get_seed_diff()
        for section in ("lexicon", "prefixes", "suffixes"):
            self.assertEqual(clean_diff[section]["added"], [])
            self.assertEqual(clean_diff[section]["modified"], [])
            self.assertEqual(clean_diff[section]["deleted"], [])

        # Add new word, modify seeded word, delete seeded word
        self.db.upsert_lexicon_entry("নতুনকাস্টম", "نتن", "نَتُن", "notun", category="custom", origin="custom")
        self.db.upsert_lexicon_entry("কলম", "قلم_MOD", "قَلَم_MOD", "kɔlom", category="loanword", origin="arabic", priority=35)
        self.db.delete_lexicon_entry("জরুরি", deleted_by="tester")

        # Affix add, modify, delete
        self.db.upsert_prefix_rule("খুশ", "خوش", "خُوش")
        self.db.upsert_suffix_rule("ভাবে", "بھابے_MOD", "بھابے_MOD")
        self.db.delete_prefix_rule("লা", deleted_by="tester")

        diff = self.db.get_seed_diff()
        self.assertEqual([r["bn_word"] for r in diff["lexicon"]["added"]], ["নতুনকাস্টম"])
        self.assertEqual([r["bn_word"] for r in diff["lexicon"]["modified"]], ["কলম"])
        self.assertEqual(diff["lexicon"]["modified"][0]["pa_clean"], "قلم_MOD")
        self.assertEqual([r["bn_word"] for r in diff["lexicon"]["deleted"]], ["জরুরি"])

        self.assertEqual([r["bn_prefix"] for r in diff["prefixes"]["added"]], ["খুশ"])
        self.assertEqual([r["bn_prefix"] for r in diff["prefixes"]["deleted"]], ["লা"])
        self.assertEqual([r["bn_suffix"] for r in diff["suffixes"]["modified"]], ["ভাবে"])

    def test_update_by_id_and_review_queue_cleanup(self) -> None:
        entry = self.db.upsert_lexicon_entry("পরীক্ষাশব্দ", "پریکشا", "پَرِیکشا", "porikkʰa", category="custom", origin="custom")
        updated = self.db.update_lexicon_entry_by_id(
            entry.id,
            bn_word="পরীক্ষানতুন",
            pa_clean="پریکشا_نیا",
            pa_vocalized="پَرِیکشا_نَیا",
            ipa="porikkʰa_new",
            category="loanword",
            origin="persian",
            allow_suffix_split=False,
            updated_by="editor",
        )
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertEqual(updated.id, entry.id)
        self.assertEqual(updated.bn_word, "পরীক্ষানতুন")
        self.assertEqual(updated.pa_clean, "پریکشا_نیا")
        self.assertEqual(updated.origin, "persian")
        self.assertFalse(updated.allow_suffix_split)
        self.assertIsNone(self.db.get_lexicon_entry("পরীক্ষাশব্দ"))
        self.assertIsNone(
            self.db.update_lexicon_entry_by_id(
                999_999,
                bn_word="নাই",
                pa_clean="نہ",
                pa_vocalized="نَہ",
                ipa="",
                category="custom",
                origin="custom",
                allow_suffix_split=True,
            )
        )

        # Review queue delete & clear
        self.db.log_review_word("অজানাএক", "اجانا", "odʒana", "sample 1")
        self.db.log_review_word("অজানাদুই", "اجانا2", "odʒana2", "sample 2")
        self.db.log_review_word("অজানাতিন", "اجانا3", "odʒana3", "sample 3")
        self.assertEqual(self.db.count_review_queue(), 3)
        self.assertTrue(self.db.delete_review_word("অজানাএক"))
        self.assertFalse(self.db.delete_review_word("অজানাএক"))
        self.assertEqual(self.db.count_review_queue(), 2)
        cleared = self.db.clear_review_queue()
        self.assertEqual(cleared, 2)
        self.assertEqual(self.db.count_review_queue(), 0)


if __name__ == "__main__":
    unittest.main()
