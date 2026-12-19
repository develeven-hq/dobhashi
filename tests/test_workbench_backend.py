"""Real-path tests for workbench DB layer: tombstones, affixes, notes, golden tests, settings."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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


class TestWorkbenchTables(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "workbench_tables_test.db"
        self.db = DobhashiDB(db_path=self.db_path)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_note_dedup_reopen_preserves_comments(self) -> None:
        note, created = self.db.create_or_bump_note(
            bn_word="জরুরি",
            current_pa_clean="جروری",
            current_pa_vocalized="جَرُورِی",
            source_layer="g2p_fallback",
            ipa_guess="dʒoruri",
            context_sentence="এটা খুব জরুরি কাজ।",
            source_page="ঢাকা",
            error_type="wrong_etymology",
            note="Should use ض",
            flagged_by="alice@example.com",
        )
        self.assertTrue(created)
        self.assertEqual(note.flag_count, 1)
        self.assertEqual(note.status, "open")

        comment = self.db.add_note_comment(
            note.id,
            author_email="bob@example.com",
            body="Confirmed Arabic root ض-ر-ر",
        )
        self.assertEqual(comment.note_id, note.id)

        suggested = self.db.save_note_ai_suggestion(
            note.id,
            {
                "pa_clean": "ضروری",
                "pa_vocalized": "ضَرُورِی",
                "ipa": "dʒoruri",
                "origin": "arabic",
                "category": "loanword",
                "save_mode": "exact",
                "root_bn": "জরুরি",
                "root_pa_clean": "ضروری",
                "root_pa_vocalized": "ضَرُورِی",
                "confidence": 0.95,
                "reasoning": "Arabic loanword spelled with dad",
            },
            model="nvidia/llama-3.3-nemotron-super-49b-v1",
        )
        self.assertIsNotNone(suggested)
        assert suggested is not None
        self.assertEqual(suggested.ai_pa_clean, "ضروری")
        self.assertAlmostEqual(suggested.ai_confidence or 0.0, 0.95)

        resolved = self.db.mark_note_resolved(
            note.id,
            resolved_bn_word="জরুরি",
            resolved_pa_clean="ضروری",
            resolved_by="alice@example.com",
        )
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved.status, "resolved")
        self.assertNotIn("জরুরি", self.db.list_flagged_words())

        # Re-flag same bn_word (using vowel variant? No, exact normalized word)
        reopened, created_again = self.db.create_or_bump_note(
            bn_word="জরুরি",
            current_pa_clean="ضروری",
            current_pa_vocalized="ضَرُورِی",
            source_layer="lexicon_exact",
            ipa_guess="dʒoruri",
            context_sentence="আবার জরুরি নোটিশ।",
            source_page="বাংলাদেশ",
            error_type="wrong_diacritics",
            note="Recheck tashdid",
            flagged_by="carol@example.com",
        )
        self.assertFalse(created_again)
        self.assertEqual(reopened.id, note.id)
        self.assertEqual(reopened.flag_count, 2)
        self.assertEqual(reopened.status, "open")
        self.assertEqual(reopened.ai_pa_clean, "")
        self.assertEqual(reopened.ai_pa_vocalized, "")
        self.assertEqual(reopened.ai_ipa, "")
        self.assertEqual(reopened.ai_origin, "")
        self.assertEqual(reopened.ai_category, "")
        self.assertEqual(reopened.ai_save_mode, "")
        self.assertEqual(reopened.ai_root_bn, "")
        self.assertEqual(reopened.ai_root_pa_clean, "")
        self.assertEqual(reopened.ai_root_pa_vocalized, "")
        self.assertIsNone(reopened.ai_confidence)
        self.assertEqual(reopened.ai_reasoning, "")
        self.assertEqual(reopened.ai_model, "")
        self.assertEqual(reopened.ai_error, "")
        self.assertEqual(reopened.context_sentence, "আবার জরুরি নোটিশ।")
        self.assertEqual(reopened.source_page, "বাংলাদেশ")
        self.assertEqual(reopened.error_type, "wrong_diacritics")
        self.assertEqual(reopened.note, "Recheck tashdid")
        self.assertEqual(reopened.flagged_by, "carol@example.com")
        self.assertIn("জরুরি", self.db.list_flagged_words())

        comments = self.db.list_note_comments(note.id)
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0].body, "Confirmed Arabic root ض-ر-ر")
        self.assertEqual(comments[0].author_email, "bob@example.com")

        # Additional note filtering and status counts
        note2, _ = self.db.create_or_bump_note(
            bn_word="কলম",
            current_pa_clean="کلوم",
            current_pa_vocalized="کَلُوم",
            source_layer="g2p_fallback",
            ipa_guess="kɔlom",
            context_sentence="একটি কলম।",
            source_page="ঢাকা",
            error_type="wrong_etymology",
            note="Needs qaf",
            flagged_by="alice@example.com",
        )
        updated = self.db.update_note_status(note2.id, "dismissed", note="False alarm")
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertEqual(updated.status, "dismissed")
        self.assertEqual(updated.note, "False alarm")

        counts_all = self.db.count_notes_by_status()
        self.assertEqual(counts_all["open"], 1)
        self.assertEqual(counts_all["dismissed"], 1)
        counts_dhaka = self.db.count_notes_by_status(source_page="ঢাকা")
        self.assertEqual(counts_dhaka["dismissed"], 1)
        self.assertEqual(counts_dhaka["open"], 0)

        self.assertEqual(len(self.db.list_notes(status="open")), 1)
        self.assertEqual(len(self.db.list_notes(error_type="wrong_diacritics")), 1)
        self.assertEqual(len(self.db.list_notes(flagged_by="carol@example.com")), 1)
        self.assertEqual(len(self.db.list_notes(source_page="বাংলাদেশ")), 1)
        self.assertEqual(len(self.db.list_notes(query="Recheck")), 1)
        self.assertIsNone(self.db.get_note(999_999))

        # Re-flagging a dismissed note also reopens it
        reopened2, created2 = self.db.create_or_bump_note(
            bn_word="কলম",
            current_pa_clean="کلوم",
            current_pa_vocalized="کَلُوم",
            source_layer="g2p_fallback",
            ipa_guess="kɔlom",
            context_sentence="",
            source_page="",
            error_type="",
            note="",
            flagged_by="",
        )
        self.assertFalse(created2)
        self.assertEqual(reopened2.flag_count, 2)
        self.assertEqual(reopened2.status, "open")
        self.assertEqual(reopened2.note, "False alarm")

    def test_settings_never_return_raw_api_key_and_support_fernet(self) -> None:
        from db import DEFAULT_ORTHOGRAPHY_STYLE_GUIDE

        with patch.dict(
            os.environ,
            {"DOBHASHI_SETTINGS_SECRET": "unit-test-master-secret", "NVIDIA_NIM_API_KEY": ""},
            clear=False,
        ):
            defaults = self.db.get_workbench_settings(include_secret=False)
            self.assertEqual(defaults["ai_trigger_mode"], "auto")
            self.assertEqual(defaults["ai_base_url"], "https://integrate.api.nvidia.com/v1")
            self.assertEqual(defaults["ai_model"], "nvidia/llama-3.3-nemotron-super-49b-v1")
            self.assertTrue(defaults["ai_few_shot_enabled"])
            self.assertEqual(defaults["ai_few_shot_count"], 12)
            self.assertEqual(defaults["orthography_style_guide"], DEFAULT_ORTHOGRAPHY_STYLE_GUIDE)
            self.assertFalse(defaults["api_key_configured"])
            self.assertEqual(defaults["api_key_source"], "none")
            self.assertNotIn("ai_api_key", defaults)

            updated = self.db.update_workbench_settings(
                {
                    "ai_api_key": "nvapi-secret-1234",
                    "ai_trigger_mode": "manual",
                    "ai_few_shot_enabled": False,
                    "ai_few_shot_count": 6,
                },
                updated_by="admin@example.com",
            )
            self.assertNotIn("ai_api_key", updated)
            self.assertNotIn("nvapi-secret-1234", str(updated))
            self.assertTrue(updated["api_key_configured"])
            self.assertEqual(updated["api_key_source"], "db")
            self.assertEqual(updated["api_key_hint"], "••••1234")
            self.assertEqual(updated["ai_trigger_mode"], "manual")
            self.assertFalse(updated["ai_few_shot_enabled"])
            self.assertEqual(updated["ai_few_shot_count"], 6)

            # Verify stored ciphertext in SQLite starts with enc: and hides plaintext
            raw_conn = sqlite3.connect(self.db_path)
            try:
                stored_val = raw_conn.execute(
                    "SELECT value FROM workbench_settings WHERE key = 'ai_api_key'"
                ).fetchone()[0]
            finally:
                raw_conn.close()
            self.assertTrue(stored_val.startswith("enc:"))
            self.assertNotIn("nvapi-secret-1234", stored_val)

            masked = self.db.get_workbench_settings(include_secret=False)
            self.assertNotIn("ai_api_key", masked)
            self.assertEqual(masked["api_key_hint"], "••••1234")

            revealed = self.db.get_workbench_settings(include_secret=True)
            self.assertEqual(revealed["ai_api_key"], "nvapi-secret-1234")
            self.assertEqual(revealed["api_key_source"], "db")

            # Clearing DB key falls back to env when present
            self.db.update_workbench_settings({"clear_api_key": True}, updated_by="admin@example.com")
            with patch.dict(os.environ, {"NVIDIA_NIM_API_KEY": "nvapi-env-9876"}, clear=False):
                env_masked = self.db.get_workbench_settings(include_secret=False)
                self.assertNotIn("ai_api_key", env_masked)
                self.assertTrue(env_masked["api_key_configured"])
                self.assertEqual(env_masked["api_key_source"], "env")
                self.assertEqual(env_masked["api_key_hint"], "••••9876")
                env_revealed = self.db.get_workbench_settings(include_secret=True)
                self.assertEqual(env_revealed["ai_api_key"], "nvapi-env-9876")

            # Clearing via empty string works too
            self.db.update_workbench_settings({"ai_api_key": "nvapi-temp-5555"})
            self.assertEqual(self.db.get_workbench_settings(include_secret=True)["api_key_source"], "db")
            self.db.update_workbench_settings({"ai_api_key": ""})
            self.assertEqual(self.db.get_workbench_settings(include_secret=False)["api_key_source"], "none")

        # Without DOBHASHI_SETTINGS_SECRET, include_secret=False still never exposes raw key
        with patch.dict(
            os.environ,
            {"DOBHASHI_SETTINGS_SECRET": "", "NVIDIA_NIM_API_KEY": ""},
            clear=False,
        ):
            self.db.update_workbench_settings({"ai_api_key": "nvapi-plain-4321"})
            masked_no_secret = self.db.get_workbench_settings(include_secret=False)
            self.assertNotIn("ai_api_key", masked_no_secret)
            self.assertNotIn("nvapi-plain-4321", str(masked_no_secret))
            self.assertEqual(masked_no_secret["api_key_hint"], "••••4321")
            self.assertEqual(
                self.db.get_workbench_settings(include_secret=True)["ai_api_key"],
                "nvapi-plain-4321",
            )

    def test_golden_tests_crud(self) -> None:
        created = self.db.upsert_golden_test(
            bn_input="আসসালামু আলাইকুম",
            expected_clean="السلام علیکم",
            expected_vocalized="اَلسَّلامُ عَلَیکُم",
            category="arabic_phrase",
            notes="Standard greeting",
            created_by="alice@example.com",
        )
        self.assertGreater(created.id, 0)
        self.assertEqual(created.category, "arabic_phrase")

        listed = self.db.list_golden_tests()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].expected_clean, "السلام علیکم")
        self.assertEqual(len(self.db.list_golden_tests(category="arabic_phrase")), 1)
        self.assertEqual(len(self.db.list_golden_tests(category="other")), 0)

        # Upsert updates existing record with same bn_input
        updated = self.db.upsert_golden_test(
            bn_input="আসসালামু আলাইকুম",
            expected_clean="السلامُ علیکم",
            expected_vocalized="اَلسَّلامُ عَلَیکُم",
            category="greeting",
            notes="Updated clean form",
            created_by="bob@example.com",
        )
        self.assertEqual(updated.id, created.id)
        self.assertEqual(updated.expected_clean, "السلامُ علیکم")
        self.assertEqual(updated.category, "greeting")
        self.assertEqual(len(self.db.list_golden_tests()), 1)

        self.assertTrue(self.db.delete_golden_test(created.id))
        self.assertFalse(self.db.delete_golden_test(created.id))
        self.assertEqual(self.db.list_golden_tests(), [])


if __name__ == "__main__":
    unittest.main()
