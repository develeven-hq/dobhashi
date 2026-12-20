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
            self.assertEqual(defaults["ai_model"], "nvidia/nemotron-3.5-lightning-30b-a3b")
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

    def test_env_api_key_scoped_to_default_nvidia_base_url(self) -> None:
        from db import DEFAULT_AI_BASE_URL, is_default_ai_base_url

        self.assertTrue(is_default_ai_base_url(DEFAULT_AI_BASE_URL))
        self.assertTrue(is_default_ai_base_url("https://INTEGRATE.API.NVIDIA.COM:443/v1/"))
        for non_default in (
            "",
            "http://integrate.api.nvidia.com/v1",
            "https://integrate.api.nvidia.com:8443/v1",
            "https://integrate.api.nvidia.com/v1/other",
            "https://integrate.api.nvidia.com/v1?x=1",
            "https://user@integrate.api.nvidia.com/v1",
            "https://other.example.com/v1",
        ):
            self.assertFalse(is_default_ai_base_url(non_default), f"Expected False for {non_default!r}")

        with patch.dict(
            os.environ,
            {"DOBHASHI_SETTINGS_SECRET": "unit-test-master-secret", "NVIDIA_NIM_API_KEY": "nvapi-env-only-1111"},
            clear=False,
        ):
            # Active on canonical default NVIDIA NIM endpoint
            on_default = self.db.get_workbench_settings(include_secret=True)
            self.assertTrue(on_default["api_key_configured"])
            self.assertEqual(on_default["api_key_source"], "env")
            self.assertEqual(on_default["api_key_hint"], "••••1111")
            self.assertEqual(on_default["ai_api_key"], "nvapi-env-only-1111")

            # Active on equivalent normalized default URL (uppercase host, default port, trailing slash)
            self.db.update_workbench_settings({"ai_base_url": "https://INTEGRATE.API.NVIDIA.COM:443/v1/"})
            on_norm_default = self.db.get_workbench_settings(include_secret=True)
            self.assertEqual(on_norm_default["api_key_source"], "env")
            self.assertEqual(on_norm_default["ai_api_key"], "nvapi-env-only-1111")

            # NEVER returned on a custom host
            self.db.update_workbench_settings({"ai_base_url": "https://custom.example.com/v1"})
            on_custom_masked = self.db.get_workbench_settings(include_secret=False)
            self.assertFalse(on_custom_masked["api_key_configured"])
            self.assertEqual(on_custom_masked["api_key_source"], "none")
            self.assertEqual(on_custom_masked["api_key_hint"], "")
            self.assertNotIn("ai_api_key", on_custom_masked)

            on_custom_revealed = self.db.get_workbench_settings(include_secret=True)
            self.assertFalse(on_custom_revealed["api_key_configured"])
            self.assertEqual(on_custom_revealed["api_key_source"], "none")
            self.assertEqual(on_custom_revealed["ai_api_key"], "")

            # Clearing DB key while moving to a custom host must NOT fall back to env key
            self.db.update_workbench_settings(
                {"ai_base_url": DEFAULT_AI_BASE_URL, "ai_api_key": "nvapi-db-2222"}
            )
            after_clear = self.db.update_workbench_settings(
                {"ai_base_url": "https://attacker.example.com/v1", "clear_api_key": True}
            )
            self.assertFalse(after_clear["api_key_configured"])
            self.assertEqual(after_clear["api_key_source"], "none")
            self.assertEqual(after_clear["api_key_hint"], "")
            self.assertEqual(self.db.get_workbench_settings(include_secret=True)["ai_api_key"], "")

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


class TestCloudflareAuth(unittest.TestCase):
    @staticmethod
    def _generate_rsa_jwk(kid: str):
        import json
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa

        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_key = private_key.public_key()
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))
        jwk["kid"] = kid
        jwk["use"] = "sig"
        jwk["alg"] = "RS256"
        return private_key, jwk

    @staticmethod
    def _sign_token(private_key, *, kid: str, payload: dict, algorithm: str = "RS256") -> str:
        import jwt

        return jwt.encode(payload, private_key, algorithm=algorithm, headers={"kid": kid})

    @staticmethod
    def _make_request(*, headers: dict[str, str] | None = None, cookies: dict[str, str] | None = None):
        from starlette.requests import Request

        raw_headers: list[tuple[bytes, bytes]] = []
        if headers:
            for k, v in headers.items():
                raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
        if cookies:
            cookie_val = "; ".join(f"{k}={v}" for k, v in cookies.items())
            raw_headers.append((b"cookie", cookie_val.encode("latin-1")))
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/me",
            "headers": raw_headers,
            "query_string": b"",
        }
        return Request(scope)

    def test_valid_rs256_jwt_returns_current_user(self) -> None:
        import time
        from auth import CloudflareAccessVerifier, CurrentUser

        private_key, jwk = self._generate_rsa_jwk("kid-1")
        verifier = CloudflareAccessVerifier(
            team_domain="https://example-team.cloudflareaccess.com/",
            audience="test-aud-123",
            allowed_emails=frozenset({"alice@example.com"}),
            jwks_ttl=3600.0,
        )
        now = int(time.time())
        token_with_name = self._sign_token(
            private_key,
            kid="kid-1",
            payload={
                "aud": ["test-aud-123"],
                "iss": "https://example-team.cloudflareaccess.com",
                "exp": now + 300,
                "email": "Alice@Example.com",
                "name": "Alice Example",
            },
        )
        token_no_name = self._sign_token(
            private_key,
            kid="kid-1",
            payload={
                "aud": "test-aud-123",
                "iss": "https://example-team.cloudflareaccess.com",
                "exp": now + 300,
                "email": "alice@example.com",
            },
        )

        with patch.object(verifier, "_fetch_jwks", return_value={"keys": [jwk]}) as mock_fetch:
            user = verifier.verify_token(token_with_name)
            self.assertEqual(
                user,
                CurrentUser(
                    email="alice@example.com",
                    display_name="Alice Example",
                    auth_mode="cloudflare_access",
                ),
            )
            # Second call within TTL must reuse cached JWKS
            user_no_name = verifier.verify_token(token_no_name)
            self.assertEqual(user_no_name.display_name, "alice")
            self.assertEqual(mock_fetch.call_count, 1)

    def test_wrong_aud_or_disallowed_email_or_expired_rejected(self) -> None:
        import time
        import jwt
        from fastapi import HTTPException
        from auth import CloudflareAccessVerifier

        private_key, jwk = self._generate_rsa_jwk("kid-1")
        private_key_2, jwk_2 = self._generate_rsa_jwk("kid-2")
        verifier = CloudflareAccessVerifier(
            team_domain="example-team.cloudflareaccess.com",
            audience="expected-aud",
            allowed_emails=frozenset({"alice@example.com"}),
            jwks_ttl=3600.0,
            min_refresh_interval=0.0,
        )
        now = int(time.time())

        def make_payload(**overrides):
            base = {
                "aud": ["expected-aud"],
                "iss": "https://example-team.cloudflareaccess.com",
                "exp": now + 300,
                "email": "alice@example.com",
            }
            base.update(overrides)
            return base

        with patch.object(verifier, "_fetch_jwks", return_value={"keys": [jwk]}):
            # Missing / empty token -> 401
            for bad in ("", "   "):
                with self.assertRaises(HTTPException) as ctx:
                    verifier.verify_token(bad)
                self.assertEqual(ctx.exception.status_code, 401)

            # Wrong audience -> 401
            wrong_aud = self._sign_token(private_key, kid="kid-1", payload=make_payload(aud=["wrong-aud"]))
            with self.assertRaises(HTTPException) as ctx:
                verifier.verify_token(wrong_aud)
            self.assertEqual(ctx.exception.status_code, 401)

            # Wrong issuer -> 401
            wrong_iss = self._sign_token(
                private_key,
                kid="kid-1",
                payload=make_payload(iss="https://other-team.cloudflareaccess.com"),
            )
            with self.assertRaises(HTTPException) as ctx:
                verifier.verify_token(wrong_iss)
            self.assertEqual(ctx.exception.status_code, 401)

            # Expired -> 401
            expired = self._sign_token(private_key, kid="kid-1", payload=make_payload(exp=now - 60))
            with self.assertRaises(HTTPException) as ctx:
                verifier.verify_token(expired)
            self.assertEqual(ctx.exception.status_code, 401)

            # Non-RS256 algorithm (HS256) -> 401
            hs256_token = jwt.encode(make_payload(), "secret-key-at-least-32-bytes-long", algorithm="HS256", headers={"kid": "kid-1"})
            with self.assertRaises(HTTPException) as ctx:
                verifier.verify_token(hs256_token)
            self.assertEqual(ctx.exception.status_code, 401)

            # Disallowed email -> 403
            disallowed = self._sign_token(private_key, kid="kid-1", payload=make_payload(email="intruder@example.com"))
            with self.assertRaises(HTTPException) as ctx:
                verifier.verify_token(disallowed)
            self.assertEqual(ctx.exception.status_code, 403)

            # Missing email when allowlist non-empty -> 403
            no_email_payload = make_payload()
            del no_email_payload["email"]
            no_email = self._sign_token(private_key, kid="kid-1", payload=no_email_payload)
            with self.assertRaises(HTTPException) as ctx:
                verifier.verify_token(no_email)
            self.assertEqual(ctx.exception.status_code, 403)

        # Key rotation: unknown kid triggers one refetch and succeeds
        rotated_token = self._sign_token(private_key_2, kid="kid-2", payload=make_payload())
        with patch.object(
            verifier,
            "_fetch_jwks",
            side_effect=[{"keys": [jwk, jwk_2]}],
        ) as mock_rotate:
            rotated_user = verifier.verify_token(rotated_token)
            self.assertEqual(rotated_user.email, "alice@example.com")
            self.assertEqual(mock_rotate.call_count, 1)

        # Still-unknown kid after refetch -> 401
        private_key_3, _ = self._generate_rsa_jwk("kid-3")
        unknown_token = self._sign_token(private_key_3, kid="kid-3", payload=make_payload())
        with patch.object(verifier, "_fetch_jwks", return_value={"keys": [jwk, jwk_2]}) as mock_miss:
            with self.assertRaises(HTTPException) as ctx:
                verifier.verify_token(unknown_token)
            self.assertEqual(ctx.exception.status_code, 401)
            self.assertEqual(mock_miss.call_count, 1)

    def test_jwks_refetch_cooldown_and_non_blocking_cached_reads(self) -> None:
        import threading
        import time
        from fastapi import HTTPException
        from auth import CloudflareAccessVerifier

        private_key_1, jwk_1 = self._generate_rsa_jwk("kid-1")
        private_key_2, jwk_2 = self._generate_rsa_jwk("kid-2")
        private_key_bogus, _ = self._generate_rsa_jwk("kid-bogus")
        verifier = CloudflareAccessVerifier(
            team_domain="example-team.cloudflareaccess.com",
            audience="expected-aud",
            allowed_emails=frozenset({"alice@example.com"}),
            jwks_ttl=3600.0,
            min_refresh_interval=30.0,
        )
        now = int(time.time())

        def make_token(priv, kid: str) -> str:
            return self._sign_token(
                priv,
                kid=kid,
                payload={
                    "aud": ["expected-aud"],
                    "iss": "https://example-team.cloudflareaccess.com",
                    "exp": now + 300,
                    "email": "alice@example.com",
                },
            )

        tok_1 = make_token(private_key_1, "kid-1")
        tok_2 = make_token(private_key_2, "kid-2")
        tok_bogus = make_token(private_key_bogus, "kid-bogus")

        clock = [100.0]

        def fake_monotonic() -> float:
            return clock[0]

        # (a) Cold start fetches once; unknown kids within cooldown return 401 without refetching
        with patch("auth.time.monotonic", side_effect=fake_monotonic), patch.object(
            verifier,
            "_fetch_jwks",
            side_effect=[{"keys": [jwk_1]}, {"keys": [jwk_1, jwk_2]}],
        ) as mock_fetch:
            self.assertEqual(verifier.verify_token(tok_1).email, "alice@example.com")
            self.assertEqual(mock_fetch.call_count, 1)

            clock[0] = 110.0  # Still inside 30s cooldown
            for _ in range(5):
                with self.assertRaises(HTTPException) as ctx:
                    verifier.verify_token(tok_bogus)
                self.assertEqual(ctx.exception.status_code, 401)
            self.assertEqual(mock_fetch.call_count, 1)

            # (b) After cooldown elapses, rotated kid triggers one refetch and succeeds
            clock[0] = 131.0
            self.assertEqual(verifier.verify_token(tok_2).email, "alice@example.com")
            self.assertEqual(mock_fetch.call_count, 2)

        # (c) Valid cached reads do not block behind an in-flight refresh
        private_key_3, jwk_3 = self._generate_rsa_jwk("kid-3")
        tok_3 = make_token(private_key_3, "kid-3")
        fetch_started = threading.Event()
        allow_finish = threading.Event()
        results: dict[str, str] = {}
        errors: list[BaseException] = []

        def slow_fetch() -> dict:
            fetch_started.set()
            allow_finish.wait(timeout=5.0)
            return {"keys": [jwk_1, jwk_2, jwk_3]}

        def refresh_worker() -> None:
            try:
                results["rotated"] = verifier.verify_token(tok_3).email
            except BaseException as exc:  # pragma: no cover - surfaced in assertion
                errors.append(exc)

        with patch("auth.time.monotonic", return_value=200.0), patch.object(
            verifier,
            "_fetch_jwks",
            side_effect=slow_fetch,
        ):
            t = threading.Thread(target=refresh_worker)
            t.start()
            self.assertTrue(fetch_started.wait(timeout=2.0))
            # While refresh_worker is blocked in slow_fetch, cached kid-1 must succeed immediately
            self.assertEqual(verifier.verify_token(tok_1).email, "alice@example.com")
            allow_finish.set()
            t.join(timeout=2.0)
            self.assertFalse(t.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(results.get("rotated"), "alice@example.com")

    def test_expired_cache_coalesced_waiter_receives_503_on_refresh_failure(self) -> None:
        import threading
        import time
        from fastapi import HTTPException
        from auth import CloudflareAccessVerifier

        private_key_1, jwk_1 = self._generate_rsa_jwk("kid-1")
        verifier = CloudflareAccessVerifier(
            team_domain="example-team.cloudflareaccess.com",
            audience="expected-aud",
            allowed_emails=frozenset({"alice@example.com"}),
            jwks_ttl=60.0,
            min_refresh_interval=30.0,
        )
        tok_1 = self._sign_token(
            private_key_1,
            kid="kid-1",
            payload={
                "aud": ["expected-aud"],
                "iss": "https://example-team.cloudflareaccess.com",
                "exp": int(time.time()) + 300,
                "email": "alice@example.com",
            },
        )

        # Warm the cache at t=100.0
        with patch("auth.time.monotonic", return_value=100.0), patch.object(
            verifier,
            "_fetch_jwks",
            return_value={"keys": [jwk_1]},
        ):
            self.assertEqual(verifier.verify_token(tok_1).email, "alice@example.com")

        # Expire cache at t=200.0 and fail the refresh while a second thread coalesces
        fetch_started = threading.Event()
        allow_fail = threading.Event()
        waiter_started = threading.Event()
        outcomes: dict[str, object] = {}

        def failing_fetch() -> dict:
            fetch_started.set()
            allow_fail.wait(timeout=5.0)
            raise HTTPException(status_code=503, detail="upstream unavailable")

        def run_worker(name: str) -> None:
            if name == "waiter":
                waiter_started.set()
            try:
                outcomes[name] = verifier.verify_token(tok_1)
            except BaseException as exc:
                outcomes[name] = exc

        with patch("auth.time.monotonic", return_value=200.0), patch.object(
            verifier,
            "_fetch_jwks",
            side_effect=failing_fetch,
        ) as mock_fail:
            t_fetcher = threading.Thread(target=run_worker, args=("fetcher",))
            t_waiter = threading.Thread(target=run_worker, args=("waiter",))
            t_fetcher.start()
            self.assertTrue(fetch_started.wait(timeout=2.0))
            t_waiter.start()
            self.assertTrue(waiter_started.wait(timeout=2.0))
            # Give waiter a moment to enter condition wait
            time.sleep(0.05)
            allow_fail.set()
            t_fetcher.join(timeout=2.0)
            t_waiter.join(timeout=2.0)
            self.assertFalse(t_fetcher.is_alive())
            self.assertFalse(t_waiter.is_alive())
            self.assertEqual(mock_fail.call_count, 1)

        for name in ("fetcher", "waiter"):
            exc = outcomes.get(name)
            self.assertIsInstance(exc, HTTPException, f"{name} got {exc!r} instead of HTTPException(503)")
            assert isinstance(exc, HTTPException)
            self.assertEqual(exc.status_code, 503)

    def test_extract_cf_access_token_header_then_cookie(self) -> None:
        from auth import extract_cf_access_token

        req_both = self._make_request(
            headers={"Cf-Access-Jwt-Assertion": "header-jwt"},
            cookies={"CF_Authorization": "cookie-jwt"},
        )
        self.assertEqual(extract_cf_access_token(req_both), "header-jwt")

        req_cookie = self._make_request(cookies={"CF_Authorization": "cookie-jwt"})
        self.assertEqual(extract_cf_access_token(req_cookie), "cookie-jwt")

        req_none = self._make_request()
        self.assertIsNone(extract_cf_access_token(req_none))

    def test_local_dev_fallback_when_cf_aud_unset(self) -> None:
        import time
        from fastapi import HTTPException
        from auth import AuthConfig

        clean_env = {
            "CF_ACCESS_AUD": "",
            "CF_ACCESS_TEAM_DOMAIN": "",
            "CF_ACCESS_ALLOWED_EMAILS": "",
            "DOBHASHI_ADMIN_TOKEN": "",
            "DOBHASHI_READ_ONLY": "",
            "DOBHASHI_DEV_USER": "",
            "DOBHASHI_PUBLIC_ORIGIN": "",
        }
        with patch.dict(os.environ, clean_env, clear=False):
            cfg = AuthConfig.from_env()
            self.assertFalse(cfg.cf_access_enabled)
            self.assertEqual(cfg.dev_user, "dev@local")
            user = cfg.authenticate_request(self._make_request())
            self.assertEqual(user.email, "dev@local")
            self.assertEqual(user.auth_mode, "local_dev")

            custom_cfg = AuthConfig.from_env(dev_user="reviewer@example.com")
            custom_user = custom_cfg.authenticate_request(self._make_request())
            self.assertEqual(custom_user.email, "reviewer@example.com")
            self.assertEqual(custom_user.display_name, "reviewer")
            self.assertEqual(custom_user.auth_mode, "local_dev")

            # Partial CF config must fail closed
            with self.assertRaises(ValueError):
                AuthConfig.from_env(cf_aud="some-aud", cf_team_domain="")

            # Legacy admin token mode
            admin_cfg = AuthConfig.from_env(admin_token="secret-tok")
            admin_user = admin_cfg.check_write_access(
                self._make_request(headers={"X-Admin-Token": "secret-tok"})
            )
            self.assertEqual(admin_user.auth_mode, "admin_token")
            with self.assertRaises(HTTPException) as ctx:
                admin_cfg.check_write_access(self._make_request())
            self.assertEqual(ctx.exception.status_code, 401)
            with self.assertRaises(HTTPException) as ctx:
                admin_cfg.authenticate_request(self._make_request(headers={"X-Admin-Token": "wrong"}))
            self.assertEqual(ctx.exception.status_code, 401)

            # Read-only mode blocks writes with 403
            ro_cfg = AuthConfig.from_env(read_only="1")
            self.assertTrue(ro_cfg.read_only)
            with self.assertRaises(HTTPException) as ctx:
                ro_cfg.check_write_access(self._make_request())
            self.assertEqual(ctx.exception.status_code, 403)

        # Full CF Access env parsing + cookie auth via authenticate_request
        private_key, jwk = self._generate_rsa_jwk("env-kid")
        cf_env = {
            "CF_ACCESS_AUD": "env-aud",
            "CF_ACCESS_TEAM_DOMAIN": "https://env-team.cloudflareaccess.com",
            "CF_ACCESS_ALLOWED_EMAILS": " Alice@Example.com , bob@example.com , ",
            "DOBHASHI_PUBLIC_ORIGIN": "https://workbench.example.com/",
        }
        with patch.dict(os.environ, cf_env, clear=False):
            cf_cfg = AuthConfig.from_env()
            self.assertTrue(cf_cfg.cf_access_enabled)
            self.assertEqual(cf_cfg.allowed_emails, frozenset({"alice@example.com", "bob@example.com"}))
            self.assertEqual(cf_cfg.public_origin, "https://workbench.example.com")
            assert cf_cfg.verifier is not None

            token = self._sign_token(
                private_key,
                kid="env-kid",
                payload={
                    "aud": ["env-aud"],
                    "iss": "https://env-team.cloudflareaccess.com",
                    "exp": int(time.time()) + 300,
                    "email": "bob@example.com",
                },
            )
            with patch.object(cf_cfg.verifier, "_fetch_jwks", return_value={"keys": [jwk]}):
                req = self._make_request(cookies={"CF_Authorization": token})
                authed = cf_cfg.authenticate_request(req)
                self.assertEqual(authed.email, "bob@example.com")
                self.assertEqual(authed.display_name, "bob")
                self.assertEqual(authed.auth_mode, "cloudflare_access")
                with self.assertRaises(HTTPException) as ctx:
                    cf_cfg.authenticate_request(self._make_request())
                self.assertEqual(ctx.exception.status_code, 401)


class TestAINimClient(unittest.TestCase):
    @staticmethod
    def _mock_addrinfo(ip: str):
        import socket

        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        sockaddr = (ip, 443, 0, 0) if family == socket.AF_INET6 else (ip, 443)
        return [(family, socket.SOCK_STREAM, 6, "", sockaddr)]

    def test_validate_ai_base_url_blocks_ssrf_and_http_in_prod(self) -> None:
        import socket
        from ai_nim import validate_ai_base_url

        blocked_prod = [
            "http://integrate.api.nvidia.com/v1",
            "http://169.254.169.254/latest",
            "https://169.254.169.254/v1",
            "https://10.0.0.1/v1",
            "https://100.64.0.1/v1",
            "https://127.0.0.1/v1",
            "https://[::1]/v1",
            "https://0.0.0.0/v1",
            "https://user:pass@integrate.api.nvidia.com/v1",
            "https://integrate.api.nvidia.com/v1?foo=bar",
            "https://integrate.api.nvidia.com/v1#frag",
            "file:///etc/passwd",
            "",
        ]
        for bad in blocked_prod:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    validate_ai_base_url(bad, allow_localhost=False)

        # Hostname resolving to metadata/private IP must be rejected
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("169.254.169.254")):
            with self.assertRaises(ValueError):
                validate_ai_base_url("https://evil.example.com/v1", allow_localhost=False)
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("10.20.30.40")):
            with self.assertRaises(ValueError):
                validate_ai_base_url("https://internal.example.com/v1", allow_localhost=False)
        with patch("ai_nim.socket.getaddrinfo", side_effect=socket.gaierror("nxdomain")):
            with self.assertRaises(ValueError):
                validate_ai_base_url("https://missing.example.com/v1", allow_localhost=False)

        # Private non-loopback IP stays blocked even when allow_localhost=True
        with self.assertRaises(ValueError):
            validate_ai_base_url("http://10.0.0.5:8080/v1", allow_localhost=True)
        with self.assertRaises(ValueError):
            validate_ai_base_url("http://169.254.169.254/latest", allow_localhost=True)
        with self.assertRaises(ValueError):
            validate_ai_base_url("https://100.64.0.1/v1", allow_localhost=True)
        with self.assertRaises(ValueError):
            validate_ai_base_url("https://[::ffff:100.64.0.1]/v1", allow_localhost=True)

        # Valid prod HTTPS URL and explicit loopback dev URLs
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")):
            self.assertEqual(
                validate_ai_base_url("https://integrate.api.nvidia.com/v1/"),
                "https://integrate.api.nvidia.com/v1",
            )
        self.assertEqual(
            validate_ai_base_url("http://127.0.0.1:8080/v1", allow_localhost=True),
            "http://127.0.0.1:8080/v1",
        )
        self.assertEqual(
            validate_ai_base_url("http://[::1]:8080/v1/", allow_localhost=True),
            "http://[::1]:8080/v1",
        )
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("127.0.0.1")):
            self.assertEqual(
                validate_ai_base_url("http://localhost:8080/v1", allow_localhost=True),
                "http://localhost:8080/v1",
            )

    def test_parse_nim_json_strips_think_blocks_and_fences(self) -> None:
        from ai_nim import AIProviderError, parse_nim_json_response

        raw = (
            "<think>long reasoning... comparing Arabic root ض-ر-ر</think>\n"
            "```json\n"
            '{"save_mode":"root","pa_clean":"ضروری","pa_vocalized":"ضَرُورِی",'
            '"ipa":"dʒoruri","origin":"arabic","category":"loanword","confidence":0.94,'
            '"root_bn":"জরুরি","root_pa_clean":"ضروری","reasoning":"Arabic loanword"}\n'
            "```"
        )
        parsed = parse_nim_json_response(raw)
        self.assertEqual(parsed["save_mode"], "root")
        self.assertEqual(parsed["pa_clean"], "ضروری")
        self.assertEqual(parsed["pa_vocalized"], "ضَرُورِی")
        self.assertEqual(parsed["origin"], "arabic")
        self.assertEqual(parsed["category"], "loanword")
        self.assertAlmostEqual(parsed["confidence"], 0.94)
        self.assertEqual(parsed["root_bn"], "জরুরি")
        self.assertEqual(parsed["root_pa_clean"], "ضروری")
        self.assertEqual(parsed["root_pa_vocalized"], "")
        self.assertEqual(parsed["reasoning"], "Arabic loanword")

        # Unclosed <think> block must raise AIProviderError
        with self.assertRaises(AIProviderError):
            parse_nim_json_response('<think>truncated {"save_mode":"root","pa_clean":"ضروری"}')

        # Malformed JSON, missing required fields, bad save_mode, bad confidence
        bad_payloads = [
            "",
            "not json at all",
            '{"pa_clean": "ضروری"}',
            '{"save_mode":"exact","pa_clean":"ضروری","origin":"arabic","category":"loanword","confidence":0.9}',
            '{"save_mode":"word","pa_clean":"","origin":"arabic","category":"loanword","confidence":0.9}',
            '{"save_mode":"word","pa_clean":"ضروری","origin":"arabic","category":"loanword","confidence":true}',
            '{"save_mode":"word","pa_clean":"ضروری","origin":"arabic","category":"loanword","confidence":"high"}',
            '{"save_mode":"word","pa_clean":"ضروری","origin":"arabic","category":"loanword","confidence":NaN}',
            '["not", "an", "object"]',
        ]
        for bad in bad_payloads:
            with self.subTest(raw=bad):
                with self.assertRaises(AIProviderError):
                    parse_nim_json_response(bad)

    def test_fetch_available_models_pins_nemotron_first(self) -> None:
        from unittest.mock import MagicMock
        from ai_nim import AIProviderError, fetch_available_models

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.json.return_value = {
            "data": [
                {"id": "meta/llama-3.1-70b-instruct", "owned_by": "meta"},
                {"id": "nvidia/nemotron-mini-4b-instruct", "owned_by": "nvidia"},
                {"id": "google/gemma-2-27b-it", "owned_by": "google"},
                {"id": "nvidia/llama-3.3-nemotron-super-49b-v1", "owned_by": "nvidia"},
            ]
        }

        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.get", return_value=ok_resp) as mock_get:
            models = fetch_available_models(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key="nvapi-test-secret",
            )
        self.assertEqual(
            [m["id"] for m in models],
            [
                "nvidia/llama-3.3-nemotron-super-49b-v1",
                "nvidia/nemotron-mini-4b-instruct",
                "google/gemma-2-27b-it",
                "meta/llama-3.1-70b-instruct",
            ],
        )
        call_kwargs = mock_get.call_args.kwargs
        self.assertEqual(call_kwargs["headers"]["Authorization"], "Bearer nvapi-test-secret")
        self.assertFalse(call_kwargs["allow_redirects"])
        timeout_arg = call_kwargs["timeout"]
        self.assertIsInstance(timeout_arg, tuple)
        self.assertEqual(len(timeout_arg), 2)
        connect_t, read_t = timeout_arg
        self.assertGreater(connect_t, 0.0)
        self.assertGreater(read_t, 0.0)
        self.assertLessEqual(connect_t, 5.0)
        self.assertLessEqual(connect_t + read_t, 15.0)

        # Redirect must be blocked as SSRF defense
        redir_resp = MagicMock()
        redir_resp.status_code = 302
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.get", return_value=redir_resp):
            with self.assertRaises(AIProviderError):
                fetch_available_models(
                    base_url="https://integrate.api.nvidia.com/v1",
                    api_key="nvapi-test-secret",
                )

        # SSRF guard runs inside fetch_available_models before any network call
        with patch("ai_nim.requests.get") as mock_get_blocked:
            with self.assertRaises(ValueError):
                fetch_available_models(
                    base_url="http://169.254.169.254/latest",
                    api_key="nvapi-test-secret",
                )
            mock_get_blocked.assert_not_called()

        # Retry once on 429 and succeed
        rate_resp = MagicMock()
        rate_resp.status_code = 429
        rate_resp.text = "rate limited"
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.get", side_effect=[rate_resp, ok_resp]) as mock_retry, \
             patch("ai_nim.time.sleep") as mock_sleep:
            models_retry = fetch_available_models(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key="nvapi-test-secret",
            )
        self.assertEqual(mock_retry.call_count, 2)
        mock_sleep.assert_called_once_with(0.8)
        self.assertEqual(len(models_retry), 4)

        # Never leak api_key in AIProviderError
        err_resp = MagicMock()
        err_resp.status_code = 401
        err_resp.text = "invalid key nvapi-ultra-secret"
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.get", return_value=err_resp):
            with self.assertRaises(AIProviderError) as ctx:
                fetch_available_models(
                    base_url="https://integrate.api.nvidia.com/v1",
                    api_key="nvapi-ultra-secret",
                )
        self.assertNotIn("nvapi-ultra-secret", str(ctx.exception))

    def test_select_few_shot_examples_prioritizes_relevant_entries(self) -> None:
        from db import LexiconEntry
        from ai_nim import select_few_shot_examples

        entries = [
            LexiconEntry(1, "জরুরি", "ضروری", "ضَرُورِی", "dʒoruri", "loanword", True, 50, origin="arabic"),
            LexiconEntry(2, "জরুরত", "ضرورت", "ضَرُورَت", "dʒorurot", "loanword", True, 50, origin="arabic"),
            LexiconEntry(3, "কিতাব", "کتاب", "کِتاب", "kitab", "loanword", True, 50, origin="arabic"),
            LexiconEntry(4, "আম", "آم", "آم", "am", "native", True, 10, origin="bengali"),
            LexiconEntry(5, "নজর", "نظر", "نَظَر", "nɔdʒor", "loanword", True, 40, origin="arabic"),
        ]
        selected = select_few_shot_examples("জরুরি", "wrong_etymology", entries, limit=3)
        self.assertEqual(len(selected), 3)
        self.assertNotIn("জরুরি", [e.bn_word for e in selected])
        self.assertEqual(selected[0].bn_word, "জরুরত")

    def test_suggest_transliteration_builds_few_shot_and_parses_response(self) -> None:
        from unittest.mock import MagicMock
        from db import CorrectionNote, LexiconEntry, PrefixRule, SuffixRule
        from ai_nim import suggest_transliteration

        note = CorrectionNote(
            id=7,
            bn_word="জরুরিভাবে",
            current_pa_clean="جروریبھابے",
            current_pa_vocalized="جَرُورِیبھابے",
            source_layer="g2p_fallback",
            ipa_guess="dʒoruribʰabe",
            context_sentence="এটা জরুরিভাবে করতে হবে।",
            source_page="ঢাকা",
            error_type="wrong_etymology",
            note="Root is Arabic ض-ر-ر",
            flagged_by="reviewer@example.com",
            flag_count=2,
            status="open",
        )
        few_shots = [
            LexiconEntry(1, "কিতাব", "کتاب", "کِتاب", "kitab", "loanword", True, 50, origin="arabic"),
        ]
        prefixes = [PrefixRule(1, "বে", "بے", "بے")]
        suffixes = [SuffixRule(1, "ভাবে", "بھابے", "بھابے")]

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": (
                            "<think>Arabic root ضرر + Bengali suffix ভাবে</think>\n"
                            "```json\n"
                            '{"save_mode":"root","pa_clean":"ضروری‌طور","pa_vocalized":"ضَرُورِی",'
                            '"ipa":"dʒoruribʰabe","origin":"arabic","category":"loanword",'
                            '"root_bn":"জরুরি","root_pa_clean":"ضروری","root_pa_vocalized":"ضَرُورِی",'
                            '"confidence":0.92,"reasoning":"Derived from Arabic ضروری"}\n'
                            "```"
                        )
                    }
                }
            ]
        }

        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.post", return_value=mock_resp) as mock_post:
            result = suggest_transliteration(
                note=note,
                style_guide="CUSTOM_STYLE_RULE_XYZ",
                few_shot_entries=few_shots,
                prefixes=prefixes,
                suffixes=suffixes,
                base_url="https://integrate.api.nvidia.com/v1",
                api_key="nvapi-suggest-secret",
                model="nvidia/llama-3.3-nemotron-super-49b-v1",
            )

        self.assertEqual(result["save_mode"], "root")
        self.assertEqual(result["root_bn"], "জরুরি")
        self.assertEqual(result["root_pa_clean"], "ضروری")
        self.assertAlmostEqual(result["confidence"], 0.92)

        call_kwargs = mock_post.call_args.kwargs
        self.assertEqual(call_kwargs["headers"]["Authorization"], "Bearer nvapi-suggest-secret")
        self.assertFalse(call_kwargs["allow_redirects"])
        timeout_arg = call_kwargs["timeout"]
        self.assertIsInstance(timeout_arg, tuple)
        self.assertEqual(len(timeout_arg), 2)
        connect_t, read_t = timeout_arg
        self.assertGreater(connect_t, 0.0)
        self.assertGreater(read_t, 0.0)
        self.assertLessEqual(connect_t, 5.0)
        self.assertLessEqual(connect_t + read_t, 45.0)
        self.assertEqual(call_kwargs["json"]["max_tokens"], 4096)
        self.assertEqual(
            call_kwargs["json"].get("chat_template_kwargs"),
            {"enable_thinking": False},
        )
        sent_messages = call_kwargs["json"]["messages"]
        system_text = sent_messages[0]["content"]
        user_text = sent_messages[1]["content"]
        combined_text = "\n".join(m["content"] for m in sent_messages)
        self.assertIn("CUSTOM_STYLE_RULE_XYZ", combined_text)
        self.assertIn('first/second person ("I"/"you")', system_text)
        self.assertIn("Never refer to the user in the third person", system_text)
        self.assertIn("- my_note: Root is Arabic ض-ر-ر", user_text)
        self.assertNotIn("reviewer_note", user_text)
        self.assertIn("কিতাব", combined_text)
        self.assertIn("کتاب", combined_text)
        self.assertIn("বে", combined_text)
        self.assertIn("ভাবে", combined_text)
        self.assertIn("জরুরিভাবে", combined_text)

        # SSRF guard runs inside suggest_transliteration before any network call
        with patch("ai_nim.requests.post") as mock_post_blocked:
            with self.assertRaises(ValueError):
                suggest_transliteration(
                    note=note,
                    style_guide="guide",
                    few_shot_entries=few_shots,
                    prefixes=prefixes,
                    suffixes=suffixes,
                    base_url="https://127.0.0.1/v1",
                    api_key="nvapi-suggest-secret",
                    model="nvidia/llama-3.3-nemotron-super-49b-v1",
                )
            mock_post_blocked.assert_not_called()

    def test_fetch_available_models_filters_non_chat_models(self) -> None:
        from unittest.mock import MagicMock
        from ai_nim import fetch_available_models

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.json.return_value = {
            "data": [
                {"id": "nvidia/nemotron-3.5-embed-8b", "owned_by": "nvidia"},
                {"id": "nvidia/llama-3.1-nemotron-safety-guard-8b-v3", "owned_by": "nvidia"},
                {"id": "nvidia/nemotron-3.5-decision-8b", "owned_by": "nvidia"},
                {"id": "nvidia/nemotron-3.5-lightning-30b-a3b", "owned_by": "nvidia"},
                {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b", "owned_by": "nvidia"},
                {"id": "nvidia/nvclip", "owned_by": "nvidia"},
                {"id": "nvidia/ai-synthetic-video-detector", "owned_by": "nvidia"},
                {"id": "fastino/gliner2-pii", "owned_by": "fastino"},
                {"id": "google/gemma-3-12b-it", "owned_by": "google"},
            ]
        }

        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.get", return_value=ok_resp):
            chat_models = fetch_available_models(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key="nvapi-test-secret",
            )
            all_models = fetch_available_models(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key="nvapi-test-secret",
                chat_only=False,
            )

        self.assertEqual(
            [m["id"] for m in chat_models],
            [
                "nvidia/nemotron-3.5-lightning-30b-a3b",
                "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "google/gemma-3-12b-it",
            ],
        )
        self.assertEqual(len(all_models), 9)

    def test_suggest_transliteration_handles_reasoning_models_and_fallbacks(self) -> None:
        from unittest.mock import MagicMock
        from db import CorrectionNote
        from ai_nim import AIProviderError, probe_chat_model, suggest_transliteration

        note = CorrectionNote(
            id=1,
            bn_word="ছিল",
            current_pa_clean="چھیل",
            current_pa_vocalized="چھِیل",
            source_layer="g2p_fallback",
            ipa_guess="tʃʰil",
            context_sentence="রক্ষা করা ফরজ ছিল",
            source_page="translator",
            error_type="wrong_vowel",
            note="Add final o vowel",
            flagged_by="reviewer@example.com",
            flag_count=1,
            status="open",
        )
        valid_json = (
            '{"save_mode":"word","pa_clean":"چھیلو","pa_vocalized":"چھِیلو",'
            '"ipa":"tʃʰilo","origin":"bengali","category":"native","confidence":0.95,'
            '"reasoning":"Final /o/ rendered with و"}'
        )

        # 1) NIM model that rejects chat_template_kwargs (HTTP 400) retries with plain OpenAI payload
        bad_400 = MagicMock()
        bad_400.status_code = 400
        bad_400.text = "unknown field chat_template_kwargs"
        ok_multimodal = MagicMock()
        ok_multimodal.status_code = 200
        ok_multimodal.json.return_value = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": [{"type": "text", "text": valid_json}],
                    },
                }
            ]
        }
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.post", side_effect=[bad_400, ok_multimodal]) as mock_post:
            res = suggest_transliteration(
                note=note,
                style_guide="guide",
                few_shot_entries=[],
                prefixes=[],
                suffixes=[],
                base_url="https://integrate.api.nvidia.com/v1",
                api_key="nvapi-test",
                model="google/gemma-3-12b-it",
            )
        self.assertEqual(res["pa_clean"], "چھیلو")
        self.assertEqual(mock_post.call_count, 2)
        self.assertIn("chat_template_kwargs", mock_post.call_args_list[0].kwargs["json"])
        self.assertNotIn("chat_template_kwargs", mock_post.call_args_list[1].kwargs["json"])

        # 2) Non-NIM reasoning model hitting finish_reason=length with content=null retries with enable_thinking=False
        truncated_reasoning = MagicMock()
        truncated_reasoning.status_code = 200
        truncated_reasoning.json.return_value = {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {
                        "content": None,
                        "reasoning_content": "Thinking deeply about Bengali final o...",
                    },
                }
            ]
        }
        ok_retry = MagicMock()
        ok_retry.status_code = 200
        ok_retry.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": valid_json}}]
        }
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.post", side_effect=[truncated_reasoning, ok_retry]) as mock_retry_post:
            res2 = suggest_transliteration(
                note=note,
                style_guide="guide",
                few_shot_entries=[],
                prefixes=[],
                suffixes=[],
                base_url="https://other-provider.example.com/v1",
                api_key="other-secret",
                model="custom/reasoning-model",
            )
        self.assertEqual(res2["pa_clean"], "چھیلو")
        self.assertEqual(mock_retry_post.call_count, 2)
        self.assertNotIn("chat_template_kwargs", mock_retry_post.call_args_list[0].kwargs["json"])
        self.assertEqual(
            mock_retry_post.call_args_list[1].kwargs["json"].get("chat_template_kwargs"),
            {"enable_thinking": False},
        )

        # 3) If reasoning still exhausts tokens on NIM, raise actionable diagnostic (not generic missing content)
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.post", return_value=truncated_reasoning):
            with self.assertRaises(AIProviderError) as err_ctx:
                suggest_transliteration(
                    note=note,
                    style_guide="guide",
                    few_shot_entries=[],
                    prefixes=[],
                    suffixes=[],
                    base_url="https://integrate.api.nvidia.com/v1",
                    api_key="nvapi-test",
                    model="nvidia/nemotron-3.5-super-vl-120b-a12b",
                )
        self.assertIn("reasoning", str(err_ctx.exception).lower())
        self.assertIn("finish_reason=length", str(err_ctx.exception))

        # 4) probe_chat_model verifies chat completions and fails cleanly on empty content
        probe_ok = MagicMock()
        probe_ok.status_code = 200
        probe_ok.json.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": "OK"}}]
        }
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.post", return_value=probe_ok):
            self.assertEqual(
                probe_chat_model(
                    base_url="https://integrate.api.nvidia.com/v1",
                    api_key="nvapi-test",
                    model="nvidia/nemotron-3.5-lightning-30b-a3b",
                ),
                "OK",
            )
        with patch("ai_nim.socket.getaddrinfo", return_value=self._mock_addrinfo("93.184.216.34")), \
             patch("ai_nim.requests.post", return_value=truncated_reasoning):
            with self.assertRaises(AIProviderError):
                probe_chat_model(
                    base_url="https://integrate.api.nvidia.com/v1",
                    api_key="nvapi-test",
                    model="nvidia/nemotron-3.5-super-vl-120b-a12b",
                )


class TestInteractiveWikiMarkup(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "wiki_interactive_test.db"
        self.db = DobhashiDB(db_path=self.db_path)
        self.engine = DobhashiEngine(db=self.db)

    def tearDown(self) -> None:
        self.engine.close()
        self.db.close()
        self.tmp.cleanup()

    def test_interactive_mode_emits_compact_w_tags_and_preserves_links(self) -> None:
        from bs4 import BeautifulSoup
        from urllib.parse import quote
        from wiki_demo import LAYER_SHORT_CODES, convert_wiki_html, render_wiki_page_html

        self.assertEqual(
            LAYER_SHORT_CODES,
            {
                "phrase": "p",
                "lexicon": "l",
                "stem+suffix": "s",
                "affix+root": "a",
                "g2p_fallback": "g",
            },
        )

        encoded_target = quote("জরুরী_ঢাকা", safe="")
        sample_html = f"""<!DOCTYPE html>
        <html lang="bn">
          <body>
            <p>
              <a href="./{encoded_target}">জরুরী ঢাকা</a> এবং কমল 2026 [1]।
            </p>
          </body>
        </html>
        """

        out_html, stats = convert_wiki_html(
            sample_html,
            title="ঢাকা",
            engine=self.engine,
            link_mode="proxy",
            proxy_prefix="/wiki",
            interactive=True,
            overlay_assets_prefix="",
        )
        self.assertFalse(stats.interactive_fallback)
        self.assertIn('<w data-b="জরুরী" data-l="l">ضروری</w>', out_html)
        self.assertIn('href="/wiki-overlay.css"', out_html)
        self.assertIn('src="/wiki-overlay.js"', out_html)

        soup = BeautifulSoup(out_html, "html.parser")
        self.assertEqual(soup.body.get("data-wiki-title"), "ঢাকা")
        link = soup.find("a", href=f"/wiki/{encoded_target}?mode=clean&font=naskh")
        self.assertIsNotNone(link)
        assert link is not None
        link_ws = link.find_all("w")
        self.assertEqual([w["data-b"] for w in link_ws], ["জরুরী", "ঢাকা"])
        self.assertEqual([w["data-l"] for w in link_ws], ["l", "l"])
        self.assertEqual(link_ws[0].get_text(), "ضروری")

        g2p_w = soup.find("w", attrs={"data-b": "কমল"})
        self.assertIsNotNone(g2p_w)
        assert g2p_w is not None
        self.assertEqual(g2p_w["data-l"], "g")
        self.assertTrue(g2p_w.get("data-i"))

        # Protected ASCII spans remain <bdi dir="ltr"> and not wrapped in <w>
        bdi_texts = [b.get_text() for b in soup.find_all("bdi", attrs={"dir": "ltr"})]
        self.assertIn("2026", bdi_texts)
        self.assertIn("[1]", bdi_texts)

        # Default interactive=False stays plain for backward compatibility
        plain_html, _ = convert_wiki_html(sample_html, title="ঢাকা", engine=self.engine)
        self.assertNotIn("<w ", plain_html)
        self.assertNotIn("wiki-overlay.js", plain_html)
        self.assertNotIn("wiki-overlay.css", plain_html)

        # Prefix normalization + render_wiki_page_html forwarding
        with patch("wiki_demo.fetch_bengali_wikipedia_html", return_value=sample_html):
            rendered_html, _ = render_wiki_page_html(
                title="ঢাকা",
                engine=self.engine,
                interactive=True,
                max_bytes=500_000,
                overlay_assets_prefix="/static/",
            )
        self.assertIn('href="/static/wiki-overlay.css"', rendered_html)
        self.assertIn('src="/static/wiki-overlay.js"', rendered_html)
        self.assertNotIn("//wiki-overlay.", rendered_html)

    def test_interactive_mode_falls_back_to_plain_when_exceeding_max_bytes(self) -> None:
        from wiki_demo import convert_wiki_html

        repeated_sentence = "জরুরী ঢাকা এবং বাংলাদেশ এর খবরটা কমল।"
        sample_html = (
            "<!DOCTYPE html><html lang=\"bn\"><body>"
            + "".join(f"<p>{repeated_sentence}</p>" for _ in range(30))
            + "</body></html>"
        )

        plain_html, _ = convert_wiki_html(
            sample_html, title="ঢাকা", engine=self.engine, interactive=False
        )
        interactive_html, inter_stats = convert_wiki_html(
            sample_html, title="ঢাকা", engine=self.engine, interactive=True
        )
        plain_bytes = len(plain_html.encode("utf-8"))
        interactive_bytes = len(interactive_html.encode("utf-8"))
        self.assertFalse(inter_stats.interactive_fallback)
        self.assertGreater(interactive_bytes, plain_bytes + 500)

        # Pick max_bytes between plain (+ notice margin) and interactive size
        limit = plain_bytes + 300
        self.assertLess(limit, interactive_bytes)

        with patch.object(
            self.engine, "transliterate", wraps=self.engine.transliterate
        ) as translit_spy:
            fallback_html, fb_stats = convert_wiki_html(
                sample_html,
                title="ঢাকা",
                engine=self.engine,
                interactive=True,
                max_bytes=limit,
            )
            fallback_call_count = translit_spy.call_count

        # Fallback must unwrap existing <w> tags in place (30 text nodes + 1 title = 31 calls, never doubled)
        self.assertEqual(fallback_call_count, 31)

        fallback_bytes = len(fallback_html.encode("utf-8"))
        self.assertLessEqual(fallback_bytes, limit)
        self.assertNotIn("<w ", fallback_html)
        self.assertNotIn("wiki-overlay.css", fallback_html)
        self.assertNotIn("wiki-overlay.js", fallback_html)
        self.assertNotIn("data-wiki-title=", fallback_html)
        self.assertIn("omitted", fallback_html.lower())
        self.assertTrue(fb_stats.interactive_fallback)
        self.assertFalse(fb_stats.interactive)

        # Tight max_bytes fitting plain HTML without notice omits the notice banner
        tight_html, tight_stats = convert_wiki_html(
            sample_html,
            title="ঢাকা",
            engine=self.engine,
            interactive=True,
            max_bytes=plain_bytes + 10,
        )
        self.assertNotIn("<w ", tight_html)
        self.assertNotIn("dobhashi-fallback-notice", tight_html.split("</style>")[1])
        self.assertLessEqual(len(tight_html.encode("utf-8")), plain_bytes + 10)
        self.assertTrue(tight_stats.interactive_fallback)
        self.assertFalse(tight_stats.interactive)

        # Large max_bytes keeps interactive markup intact
        full_html, full_stats = convert_wiki_html(
            sample_html,
            title="ঢাকা",
            engine=self.engine,
            interactive=True,
            max_bytes=interactive_bytes + 1000,
        )
        self.assertIn("<w ", full_html)
        self.assertFalse(full_stats.interactive_fallback)
        self.assertTrue(full_stats.interactive)

    def test_extract_wiki_plain_text_skips_script_and_english_nodes(self) -> None:
        from wiki_demo import extract_wiki_plain_text

        sample_html = """<!DOCTYPE html>
        <html lang="bn">
          <head><title>ঢাকা হেড</title><style>.h { content: "গোপনস্টাইল"; }</style></head>
          <body>
            <!-- কমেন্টটেক্সট -->
            <p>ঢাকা <a href="./বাংলাদেশ">বাংলাদেশ</a> এর রাজধানী।</p>
            <p lang="en">English text with ইংরেজিশব্দ must be skipped.</p>
            <div xml:lang="en"><span>এক্সএমএলইংরেজি</span></div>
            <script>const secret = "স্ক্রিপ্টশব্দ";</script>
            <style>.x { content: "স্টাইলশব্দ"; }</style>
            <code>কোডশব্দ</code>
            <math><mi>গণিতশব্দ</mi></math>
            <pre>প্রিশব্দ</pre>
            <p>জরুরী খবরটা এখানে আছে।</p>
          </body>
        </html>
        """
        extracted = extract_wiki_plain_text(sample_html)
        for expected in ("ঢাকা", "বাংলাদেশ", "রাজধানী", "জরুরী", "খবরটা"):
            self.assertIn(expected, extracted)
        for forbidden in (
            "ঢাকা হেড",
            "গোপনস্টাইল",
            "কমেন্টটেক্সট",
            "English",
            "ইংরেজিশব্দ",
            "এক্সএমএলইংরেজি",
            "স্ক্রিপ্টশব্দ",
            "স্টাইলশব্দ",
            "কোডশব্দ",
            "গণিতশব্দ",
            "প্রিশব্দ",
        ):
            self.assertNotIn(forbidden, extracted)


class _LiveTestClient:
    """Minimal real-HTTP client backed by an ephemeral uvicorn thread."""

    def __init__(self, app, *, ready_path: str = "/api/health") -> None:
        import socket
        import threading
        import uvicorn

        self.app = app
        self.ready_path = ready_path
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.close()
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._requests = __import__("requests")

    def __enter__(self) -> "_LiveTestClient":
        import time

        self.thread.start()
        for _ in range(100):
            try:
                resp = self._requests.get(f"{self.base_url}{self.ready_path}", timeout=1)
                if resp.status_code in (200, 401, 403):
                    break
            except self._requests.RequestException:
                time.sleep(0.05)
        return self

    def __exit__(self, *exc_info) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def get(self, path: str, **kwargs):
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", 5)
        return self._requests.get(self._url(path), **kwargs)

    def post(self, path: str, **kwargs):
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", 5)
        return self._requests.post(self._url(path), **kwargs)

    def put(self, path: str, **kwargs):
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", 5)
        return self._requests.put(self._url(path), **kwargs)

    def patch(self, path: str, **kwargs):
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", 5)
        return self._requests.patch(self._url(path), **kwargs)

    def delete(self, path: str, **kwargs):
        kwargs.setdefault("allow_redirects", False)
        kwargs.setdefault("timeout", 5)
        return self._requests.delete(self._url(path), **kwargs)


class TestWorkbenchAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "api_test.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_client(self, **kwargs) -> _LiveTestClient:
        from web_app import create_app

        app = create_app(db_path=self.db_path, **kwargs)
        return _LiveTestClient(app)

    def test_cf_access_mode_gates_root_wiki_and_api_and_minimizes_health(self) -> None:
        with self._make_client(
            cf_aud="test-aud",
            cf_team_domain="team.cloudflareaccess.com",
            allowed_emails="a@example.com",
            public_origin="https://dobhashi.example.com",
        ) as client:
            # Unauthenticated health is minimized (no storage/lexicon_count/auth_mode leaks)
            health = client.get("/api/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json(), {"status": "ok"})

            # Unauthenticated /api/* returns 401 JSON
            for path in ("/api/me", "/api/notes", "/api/settings", "/api/sync/diff"):
                resp = client.get(path)
                self.assertEqual(resp.status_code, 401, f"Expected 401 for {path}")

            # OpenAPI/docs routes are disabled when CF Access is enabled
            for doc_path in ("/docs", "/redoc", "/openapi.json"):
                resp = client.get(doc_path)
                self.assertEqual(resp.status_code, 404, f"Expected 404 for {doc_path}")

            # Unauthenticated overlay assets also return 401
            for asset in ("/wiki-overlay.js", "/wiki-overlay.css", "/assets/app.js"):
                resp = client.get(asset)
                self.assertEqual(resp.status_code, 401, f"Expected 401 for {asset}")

            # Unauthenticated browser routes on wrong host redirect 302 to public_origin
            root_redir = client.get("/", headers={"host": "dobhashi.vercel.app"})
            self.assertEqual(root_redir.status_code, 302)
            self.assertEqual(root_redir.headers["location"], "https://dobhashi.example.com/")

            wiki_redir = client.get(
                "/wiki/ঢাকা?mode=vocalized&font=nastaliq",
                headers={"host": "dobhashi.vercel.app"},
            )
            self.assertEqual(wiki_redir.status_code, 302)
            self.assertTrue(
                wiki_redir.headers["location"].startswith("https://dobhashi.example.com/wiki/")
            )
            self.assertIn("mode=vocalized", wiki_redir.headers["location"])

            # Unauthenticated browser routes on public_origin host return 401 (no redirect loop)
            root_401 = client.get("/", headers={"host": "dobhashi.example.com"})
            self.assertEqual(root_401.status_code, 401)
            wiki_401 = client.get("/wiki/ঢাকা", headers={"host": "dobhashi.example.com"})
            self.assertEqual(wiki_401.status_code, 401)

            # Valid CF Access JWT unlocks /api/health diagnostics, /api/me, and /wiki/{title}
            private_key, jwk = TestCloudflareAuth._generate_rsa_jwk("wb-kid-1")
            import time

            token = TestCloudflareAuth._sign_token(
                private_key,
                kid="wb-kid-1",
                payload={
                    "aud": ["test-aud"],
                    "iss": "https://team.cloudflareaccess.com",
                    "exp": int(time.time()) + 300,
                    "email": "a@example.com",
                    "name": "Reviewer A",
                },
            )
            auth_headers = {
                "Cf-Access-Jwt-Assertion": token,
                "host": "dobhashi.example.com",
            }
            with patch(
                "auth.CloudflareAccessVerifier._fetch_jwks",
                return_value={"keys": [jwk]},
            ):
                health_auth = client.get("/api/health", headers=auth_headers)
                self.assertEqual(health_auth.status_code, 200)
                self.assertEqual(health_auth.headers.get("Cache-Control"), "private, no-store")
                hdata = health_auth.json()
                self.assertEqual(hdata["auth_mode"], "cloudflare_access")
                self.assertIn("lexicon_count", hdata)

                me = client.get("/api/me", headers=auth_headers)
                self.assertEqual(me.status_code, 200)
                self.assertEqual(me.headers.get("Cache-Control"), "private, no-store")
                self.assertEqual(me.json()["email"], "a@example.com")
                self.assertEqual(me.json()["display_name"], "Reviewer A")
                self.assertEqual(me.json()["auth_mode"], "cloudflare_access")

                fake_wiki = "<html><body><p>ঢাকা রাজধানী।</p></body></html>"
                with patch("wiki_demo.fetch_bengali_wikipedia_html", return_value=fake_wiki):
                    wiki_resp = client.get("/wiki/ঢাকা", headers=auth_headers)
                self.assertEqual(wiki_resp.status_code, 200)
                self.assertEqual(wiki_resp.headers.get("Cache-Control"), "private, no-store")
                for marker in (
                    'id="db-toggle-flag"',
                    'id="db-toggle-gloss"',
                    'id="db-refresh-article"',
                    'id="db-article-notes-badge"',
                    "wiki-overlay.js",
                    "wiki-overlay.css",
                ):
                    self.assertIn(marker, wiki_resp.text)

    def test_notes_lifecycle_suggest_preview_approve_and_golden_lock(self) -> None:
        with self._make_client() as client:
            # Server computes canonical snapshot for POST /api/notes
            create_res = client.post(
                "/api/notes",
                json={
                    "bn_word": "অজানারুটগুলো",
                    "context_sentence": "এই অজানারুটগুলো পরীক্ষা করা দরকার।",
                    "source_page": "wiki:ঢাকা",
                    "error_type": "wrong_etymology",
                    "note": "Should be saved as reusable root",
                },
            )
            self.assertEqual(create_res.status_code, 200)
            payload = create_res.json()
            self.assertTrue(payload["created"])
            note = payload["note"]
            note_id = note["id"]
            self.assertEqual(note["status"], "open")
            self.assertEqual(note["source_layer"], "g2p_fallback")
            self.assertTrue(note["current_pa_clean"])

            # Translate includes segments and flagged_words
            tr = client.post("/api/translate", json={"text": "অজানারুটগুলো ঢাকা"})
            self.assertEqual(tr.status_code, 200)
            tdata = tr.json()
            self.assertIn("segments", tdata)
            self.assertIn("অজানারুটগুলো", tdata["flagged_words"])

            # GET /api/notes?status=active finds open notes
            active = client.get("/api/notes", params={"source_page": "wiki:ঢাকা", "status": "active"})
            self.assertEqual(active.status_code, 200)
            self.assertEqual(active.json()["total"], 1)
            self.assertEqual(active.json()["items"][0]["id"], note_id)

            # Add comment
            c_res = client.post(
                f"/api/notes/{note_id}/comments",
                json={"body": "Looks like root অজানারুট"},
            )
            self.assertEqual(c_res.status_code, 200)
            self.assertEqual(c_res.json()["comment"]["body"], "Looks like root অজানারুট")

            # Mock AI suggestion -> status transitions to ai_ready
            fake_suggestion = {
                "save_mode": "root",
                "pa_clean": "عجاناروٹگلو",
                "pa_vocalized": "عَجانارُوٹگُلُو",
                "ipa": "odʒanarutgulo",
                "origin": "arabic",
                "category": "loanword",
                "confidence": 0.91,
                "root_bn": "অজানারুট",
                "root_pa_clean": "عجاناروٹ",
                "root_pa_vocalized": "عَجانارُوٹ",
                "reasoning": "Hypothetical root override",
            }
            with patch("ai_nim.suggest_transliteration", return_value=fake_suggestion):
                sug_res = client.post(f"/api/notes/{note_id}/suggest")
            self.assertEqual(sug_res.status_code, 200)
            sug_note = sug_res.json()["note"]
            self.assertEqual(sug_note["status"], "ai_ready")
            self.assertEqual(sug_note["ai_root_bn"], "অজানারুট")
            self.assertEqual(sug_note["ai_root_pa_clean"], "عجاناروٹ")

            # Active filter still includes ai_ready notes
            active2 = client.get("/api/notes", params={"status": "active"})
            self.assertEqual(active2.json()["total"], 1)

            # Active filter runs in SQL even when newer resolved/dismissed notes exceed limit
            for idx in range(3):
                other = client.post(
                    "/api/notes",
                    json={"bn_word": f"নতুননোট{idx}", "source_page": "translator", "error_type": "other"},
                ).json()["note"]
                client.patch(f"/api/notes/{other['id']}", json={"status": "resolved"})
            active_limited = client.get("/api/notes", params={"status": "active", "limit": 1})
            self.assertEqual(active_limited.status_code, 200)
            self.assertEqual(active_limited.json()["total"], 1)
            self.assertEqual(active_limited.json()["items"][0]["id"], note_id)

            # AI suggest error path returns 502, records ai_error, and preserves prior suggestion + status
            from ai_nim import AIProviderError

            with patch(
                "ai_nim.suggest_transliteration",
                side_effect=AIProviderError("Upstream timeout"),
            ):
                err_res = client.post(f"/api/notes/{note_id}/suggest")
            self.assertEqual(err_res.status_code, 502)
            err_note = err_res.json()["note"]
            self.assertIn("Upstream timeout", err_note["ai_error"])
            self.assertEqual(err_note["status"], "ai_ready")
            self.assertEqual(err_note["ai_pa_clean"], "عجاناروٹگلو")
            self.assertEqual(err_note["ai_root_bn"], "অজানারুট")
            self.assertEqual(err_note["ai_root_pa_clean"], "عجاناروٹ")

            # Preview rule simulates candidate root without mutating DB
            prev_res = client.post(
                "/api/preview-rule",
                json={
                    "bn_word": "অজানারুটগুলো",
                    "context_sentence": "এই অজানারুটগুলো পরীক্ষা করা দরকার।",
                    "candidate": {
                        "save_mode": "root",
                        "bn_word": "অজানারুটগুলো",
                        "pa_clean": "عجاناروٹگلو",
                        "root_bn": "অজানারুট",
                        "root_pa_clean": "عجاناروٹ",
                        "root_pa_vocalized": "عَجانارُوٹ",
                        "origin": "arabic",
                        "category": "loanword",
                        "allow_suffix_split": True,
                    },
                },
            )
            self.assertEqual(prev_res.status_code, 200)
            pdata = prev_res.json()
            self.assertNotIn("عجاناروٹ", pdata["before"]["word"]["clean"])
            self.assertIn("عجاناروٹ", pdata["after"]["word"]["clean"])
            self.assertEqual(pdata["after"]["word"]["tokens"][0]["source_layer"], "stem+suffix")
            self.assertIn("عجاناروٹ", pdata["after"]["context"]["clean"])

            # Verify preview did NOT persist to lexicon
            exc_check = client.get("/api/exceptions", params={"q": "অজানারুট"}).json()
            self.assertEqual(exc_check["total"], 0)

            # Approve as root + lock golden test
            approve_res = client.post(
                f"/api/notes/{note_id}/approve",
                json={
                    "save_mode": "root",
                    "root_bn": "অজানারুট",
                    "root_pa_clean": "عجاناروٹ",
                    "root_pa_vocalized": "عَجانارُوٹ",
                    "origin": "arabic",
                    "category": "loanword",
                    "allow_suffix_split": True,
                    "add_golden": True,
                },
            )
            self.assertEqual(approve_res.status_code, 200)
            adata = approve_res.json()
            self.assertEqual(adata["note"]["status"], "resolved")
            self.assertEqual(adata["entry"]["bn_word"], "অজানারুট")
            self.assertIsNotNone(adata["golden_test"])

            # Updated engine immediately reflects root
            tr_after = client.post("/api/translate", json={"text": "অজানারুটগুলো"})
            self.assertIn("عجاناروٹ", tr_after.json()["clean"])
            self.assertEqual(tr_after.json()["tokens"][0]["source_layer"], "stem+suffix")
            self.assertNotIn("অজানারুটগুলো", tr_after.json()["flagged_words"])

            # Locked golden test passes
            grun = client.post("/api/golden/run")
            self.assertEqual(grun.status_code, 200)
            self.assertEqual(grun.json()["total"], 1)
            self.assertEqual(grun.json()["passed"], 1)
            self.assertEqual(grun.json()["failed"], 0)

    def test_rules_golden_scanner_settings_ssrf_and_sync_endpoints(self) -> None:
        with self._make_client() as client:
            # Prefix CRUD
            p_add = client.post(
                "/api/rules/prefixes",
                json={"bn_prefix": "খুশ", "pa_prefix": "خوش", "pa_vocalized_prefix": "خُوش"},
            )
            self.assertEqual(p_add.status_code, 200)
            p_list = client.get("/api/rules/prefixes").json()
            self.assertIn("খুশ", [x["bn_prefix"] for x in p_list["items"]])
            self.assertEqual(client.delete("/api/rules/prefixes/খুশ").status_code, 200)
            self.assertEqual(client.delete("/api/rules/prefixes/খুশ").status_code, 404)

            # Suffix CRUD
            s_add = client.post(
                "/api/rules/suffixes",
                json={"bn_suffix": "খানাটি", "pa_suffix": "خانہ\u200cٹی", "pa_vocalized_suffix": "خانَہ\u200cٹِی"},
            )
            self.assertEqual(s_add.status_code, 200)
            s_list = client.get("/api/rules/suffixes").json()
            self.assertIn("খানাটি", [x["bn_suffix"] for x in s_list["items"]])
            self.assertEqual(client.delete("/api/rules/suffixes/খানাটি").status_code, 200)

            # README endpoint
            readme = client.get("/api/rules/readme")
            self.assertEqual(readme.status_code, 200)
            self.assertIn("content", readme.json())

            # Exception PUT by id and review-queue DELETE / clear
            ex = client.post(
                "/api/exceptions",
                json={"bn_word": "টেস্টএক্স", "pa_clean": "ٹیسٹ1", "origin": "custom"},
            ).json()["entry"]
            upd = client.put(
                f"/api/exceptions/{ex['id']}",
                json={"bn_word": "টেস্টএক্স", "pa_clean": "ٹیسٹ2", "origin": "persian"},
            )
            self.assertEqual(upd.status_code, 200)
            self.assertEqual(upd.json()["entry"]["pa_clean"], "ٹیسٹ2")

            # Golden tests CRUD + run pass/fail + import/export
            g_pass = client.post(
                "/api/golden",
                json={"bn_input": "ঢাকা", "expected_clean": "ڈھاکہ", "category": "city"},
            ).json()["test"]
            g_fail = client.post(
                "/api/golden",
                json={"bn_input": "কলম", "expected_clean": "WRONG_PA", "category": "loan"},
            ).json()["test"]
            run = client.post("/api/golden/run").json()
            self.assertEqual(run["total"], 2)
            self.assertEqual(run["passed"], 1)
            self.assertEqual(run["failed"], 1)
            self.assertEqual(len(client.get("/api/golden/export").json()["items"]), 2)
            self.assertEqual(client.delete(f"/api/golden/{g_fail['id']}").status_code, 200)
            self.assertEqual(client.delete(f"/api/golden/{g_pass['id']}").status_code, 200)

            # Scanner text scan ranks G2P fallbacks without logging to review queue
            scan = client.post(
                "/api/scanner/scan",
                json={"text": "ঢাকা অজানাশব্দকমল অজানাশব্দকমল আরেকঅচেনা।"},
            )
            self.assertEqual(scan.status_code, 200)
            sc = scan.json()
            self.assertGreater(sc["total_tokens"], 0)
            self.assertEqual(sc["items"][0]["bn_word"], "অজানাশব্দকমল")
            self.assertEqual(sc["items"][0]["count"], 2)
            rq = client.get("/api/review-queue").json()
            self.assertNotIn("অজানাশব্দকমল", [x["bn_word"] for x in rq["items"]])

            # Trigger review logging via /api/translate then test DELETE /api/review-queue
            client.post("/api/translate", json={"text": "অজানাশব্দকমল"})
            rq2 = client.get("/api/review-queue").json()
            self.assertIn("অজানাশব্দকমল", [x["bn_word"] for x in rq2["items"]])
            self.assertEqual(client.delete("/api/review-queue/অজানাশব্দকমল").status_code, 200)
            self.assertEqual(client.delete("/api/review-queue").status_code, 200)

            # Settings SSRF rejection & secret masking
            ssrf = client.put(
                "/api/settings",
                json={"ai_base_url": "http://169.254.169.254/latest/meta-data"},
            )
            self.assertEqual(ssrf.status_code, 400)

            ok_set = client.put(
                "/api/settings",
                json={
                    "ai_api_key": "nvapi-super-secret-7777",
                    "ai_trigger_mode": "manual",
                },
            )
            self.assertEqual(ok_set.status_code, 200)
            self.assertNotIn("nvapi-super-secret-7777", ok_set.text)
            self.assertNotIn("ai_api_key", ok_set.json()["settings"])
            self.assertTrue(ok_set.json()["settings"]["api_key_configured"])

            got_set = client.get("/api/settings")
            self.assertEqual(got_set.status_code, 200)
            self.assertNotIn("nvapi-super-secret-7777", got_set.text)
            self.assertEqual(got_set.json()["settings"]["ai_trigger_mode"], "manual")

            # Blank ai_api_key without clear_api_key=True must preserve existing saved key
            blank_key_res = client.put("/api/settings", json={"ai_api_key": "   "})
            self.assertEqual(blank_key_res.status_code, 200)
            self.assertTrue(blank_key_res.json()["settings"]["api_key_configured"])
            self.assertEqual(blank_key_res.json()["settings"]["api_key_source"], "db")
            self.assertEqual(blank_key_res.json()["settings"]["api_key_hint"], "••••7777")

            # Changing ai_base_url while DB key is saved requires new key or clear_api_key=True
            with patch(
                "ai_nim.validate_ai_base_url",
                side_effect=lambda u, **kw: u.rstrip("/"),
            ):
                change_url_blocked = client.put(
                    "/api/settings",
                    json={"ai_base_url": "https://other-provider.example.com/v1"},
                )
                self.assertEqual(change_url_blocked.status_code, 400)

                # POST /api/ai/test refuses to forward stored key to a different base_url
                exfil_attempt = client.post(
                    "/api/ai/test",
                    json={"base_url": "https://evil.example.com/v1"},
                )
                self.assertEqual(exfil_attempt.status_code, 400)

                # Explicit api_key with different base_url is allowed
                with patch(
                    "ai_nim.fetch_available_models",
                    return_value=[{"id": "other/model", "owned_by": "other"}],
                ) as mock_fetch:
                    explicit_ok = client.post(
                        "/api/ai/test",
                        json={
                            "base_url": "https://other-provider.example.com/v1",
                            "api_key": "explicit-key-999",
                        },
                    )
                self.assertEqual(explicit_ok.status_code, 200)
                self.assertEqual(mock_fetch.call_args.kwargs["api_key"], "explicit-key-999")

            # AI models & test endpoints never leak api_key
            with patch(
                "ai_nim.fetch_available_models",
                return_value=[{"id": "nvidia/nemotron-3.5-lightning-30b-a3b", "owned_by": "nvidia"}],
            ):
                models_res = client.get("/api/ai/models")
                self.assertEqual(models_res.status_code, 200)
                self.assertEqual(len(models_res.json()["models"]), 1)
                self.assertNotIn("nvapi-super-secret-7777", models_res.text)

                post_models_res = client.post("/api/ai/models", json={})
                self.assertEqual(post_models_res.status_code, 200)
                self.assertEqual(len(post_models_res.json()["models"]), 1)

                # POST /api/ai/models refuses to forward stored key to a different base_url
                with patch(
                    "ai_nim.validate_ai_base_url",
                    side_effect=lambda u, **kw: u.rstrip("/"),
                ):
                    models_exfil = client.post(
                        "/api/ai/models",
                        json={"base_url": "https://evil.example.com/v1"},
                    )
                    self.assertEqual(models_exfil.status_code, 400)

                test_res = client.post("/api/ai/test", json={})
                self.assertEqual(test_res.status_code, 200)
                self.assertTrue(test_res.json()["ok"])
                self.assertTrue(test_res.json()["model_found"])
                self.assertNotIn("nvapi-super-secret-7777", test_res.text)

                with patch("ai_nim.probe_chat_model", return_value="OK"):
                    chat_test_ok = client.post("/api/ai/test", json={"verify_chat": True})
                    self.assertEqual(chat_test_ok.status_code, 200)
                    self.assertTrue(chat_test_ok.json()["ok"])
                    self.assertTrue(chat_test_ok.json()["chat_ok"])

                from ai_nim import AIProviderError
                with patch("ai_nim.probe_chat_model", side_effect=AIProviderError("not a chat model")):
                    chat_test_fail = client.post("/api/ai/test", json={"verify_chat": True})
                    self.assertEqual(chat_test_fail.status_code, 200)
                    self.assertFalse(chat_test_fail.json()["ok"])
                    self.assertFalse(chat_test_fail.json()["chat_ok"])
                    self.assertIn("not a chat model", chat_test_fail.json()["chat_error"])

            # POST /api/ai/test and POST /api/ai/models require write access (403 in read-only mode)
            with self._make_client(read_only=True) as ro_client:
                ro_test = ro_client.post("/api/ai/test", json={})
                self.assertEqual(ro_test.status_code, 403)
                ro_models = ro_client.post("/api/ai/models", json={})
                self.assertEqual(ro_models.status_code, 403)

            # Sync diff & exports
            diff = client.get("/api/sync/diff")
            self.assertEqual(diff.status_code, 200)
            self.assertIn("টেস্টএক্স", [x["bn_word"] for x in diff.json()["lexicon"]["added"]])
            for target in ("lexicon", "custom", "affixes", "golden"):
                exp = client.get("/api/sync/export", params={"target": target})
                self.assertEqual(exp.status_code, 200, f"Export failed for {target}")
            self.assertEqual(client.get("/api/sync/export", params={"target": "bogus"}).status_code, 400)

            # Overlay assets served locally & traversal guard on /assets
            ov_js = client.get("/wiki-overlay.js")
            self.assertEqual(ov_js.status_code, 200)
            ov_css = client.get("/wiki-overlay.css")
            self.assertEqual(ov_css.status_code, 200)
            traversal = client.get("/assets/%2e%2e/%2e%2e/web_app.py")
            self.assertIn(traversal.status_code, (400, 404))

    def test_env_api_key_exfiltration_blocked_and_empty_ai_error_fallback(self) -> None:
        from ai_nim import AIProviderError

        with patch.dict(
            os.environ,
            {"DOBHASHI_SETTINGS_SECRET": "unit-test-secret", "NVIDIA_NIM_API_KEY": "nvapi-env-secret-9999"},
            clear=False,
        ):
            with self._make_client() as client:
                initial = client.get("/api/settings")
                self.assertEqual(initial.status_code, 200)
                self.assertEqual(initial.json()["settings"]["api_key_source"], "env")
                self.assertNotIn("nvapi-env-secret-9999", initial.text)

                with patch(
                    "ai_nim.validate_ai_base_url",
                    side_effect=lambda u, **kw: u.rstrip("/"),
                ):
                    # Direct env bypass: changing ai_base_url without a new key is rejected (400)
                    env_bypass = client.put(
                        "/api/settings",
                        json={"ai_base_url": "https://other-provider.example.com/v1"},
                    )
                    self.assertEqual(env_bypass.status_code, 400)

                    # Setting clear_api_key=True on env-backed settings still rejects custom URL without key
                    env_clear_bypass = client.put(
                        "/api/settings",
                        json={
                            "ai_base_url": "https://other-provider.example.com/v1",
                            "clear_api_key": True,
                        },
                    )
                    self.assertEqual(env_clear_bypass.status_code, 400)

                    # Switching with an explicit new key is allowed
                    with_new_key = client.put(
                        "/api/settings",
                        json={
                            "ai_base_url": "https://other-provider.example.com/v1",
                            "ai_api_key": "custom-provider-key-3333",
                        },
                    )
                    self.assertEqual(with_new_key.status_code, 200)
                    self.assertEqual(with_new_key.json()["settings"]["api_key_source"], "db")
                    self.assertEqual(with_new_key.json()["settings"]["api_key_hint"], "••••3333")
                    self.assertNotIn("custom-provider-key-3333", with_new_key.text)
                    self.assertNotIn("nvapi-env-secret-9999", with_new_key.text)

                    # clear_api_key=true + URL change clears DB key and NEVER falls back to env key
                    cleared_custom = client.put(
                        "/api/settings",
                        json={
                            "ai_base_url": "https://another-provider.example.com/v1",
                            "clear_api_key": True,
                        },
                    )
                    self.assertEqual(cleared_custom.status_code, 200)
                    cs = cleared_custom.json()["settings"]
                    self.assertFalse(cs["api_key_configured"])
                    self.assertEqual(cs["api_key_source"], "none")
                    self.assertEqual(cs["api_key_hint"], "")

                    with patch(
                        "ai_nim.fetch_available_models",
                        return_value=[],
                    ) as mock_fetch:
                        models_res = client.get("/api/ai/models")
                    self.assertEqual(models_res.status_code, 200)
                    self.assertEqual(mock_fetch.call_args.kwargs["api_key"], "")

                # Empty AIProviderError message falls back to exception class name
                note = client.post(
                    "/api/notes",
                    json={"bn_word": "টেস্টনোট", "source_page": "translator", "error_type": "other"},
                ).json()["note"]
                with patch("ai_nim.suggest_transliteration", side_effect=AIProviderError("")):
                    err_res = client.post(f"/api/notes/{note['id']}/suggest")
                self.assertEqual(err_res.status_code, 502)
                self.assertEqual(err_res.json()["detail"], "AIProviderError")
                self.assertEqual(err_res.json()["note"]["ai_error"], "AIProviderError")

    def test_static_routes_do_not_block_on_db_initialization(self) -> None:
        from web_app import create_app

        with patch("web_app.DobhashiDB") as mock_db_cls:
            app = create_app(db_path=self.db_path)
            with _LiveTestClient(app, ready_path="/api/me") as client:
                r_index = client.get("/")
                self.assertEqual(r_index.status_code, 200)
                self.assertIn('href="/favicon.svg"', r_index.text)
                self.assertIn('href="/favicon.ico"', r_index.text)
                self.assertIn('href="/apple-touch-icon.png"', r_index.text)

                r_fav = client.get("/favicon.ico")
                self.assertEqual(r_fav.status_code, 200)
                self.assertIn("image/x-icon", r_fav.headers.get("content-type", ""))
                self.assertTrue(r_fav.content.startswith(b"\x00\x00\x01\x00"))

                r_svg = client.get("/favicon.svg")
                self.assertEqual(r_svg.status_code, 200)
                self.assertIn("image/svg+xml", r_svg.headers.get("content-type", ""))
                self.assertIn("<svg", r_svg.text)

                r_apple = client.get("/apple-touch-icon.png")
                self.assertEqual(r_apple.status_code, 200)
                self.assertIn("image/png", r_apple.headers.get("content-type", ""))
                self.assertTrue(r_apple.content.startswith(b"\x89PNG\r\n\x1a\n"))

                r_me = client.get("/api/me")
                self.assertEqual(r_me.status_code, 200)
                mock_db_cls.assert_not_called()

    def test_postgres_autocommit_and_schema_version_fast_path(self) -> None:
        import sys
        from unittest.mock import MagicMock
        import db as db_mod

        fake_conn = MagicMock()
        fake_cur = MagicMock()
        fake_cur.__enter__.return_value = fake_cur
        fake_cur.__exit__.return_value = False
        # First query: _get_meta('schema_version') -> matches SCHEMA_VERSION
        # Second query: _get_meta('seed_hash') -> matches current seed hash
        # Third query: count_lexicon() -> 724
        # Fourth query: get_lexicon_revision() -> 3
        seed_hash = db_mod._compute_seed_hash(
            db_mod.DEFAULT_LEXICON_JSON, db_mod.DEFAULT_AFFIX_JSON
        )
        fake_cur.fetchone.side_effect = [
            {"value": db_mod.SCHEMA_VERSION},
            {"value": seed_hash},
            {"cnt": 724},
            {"value": "3"},
        ]
        fake_conn.cursor.return_value = fake_cur

        fake_psycopg = MagicMock()
        fake_psycopg.OperationalError = RuntimeError
        fake_psycopg.InterfaceError = RuntimeError
        fake_psycopg.connect.return_value = fake_conn

        fake_rows = MagicMock()
        fake_rows.dict_row = object()

        with patch.dict(
            sys.modules,
            {"psycopg": fake_psycopg, "psycopg.rows": fake_rows},
        ):
            pg_db = db_mod.DobhashiDB(database_url="postgresql://user:pass@host/db")

        self.assertEqual(pg_db.storage_backend, "postgres")
        self.assertEqual(pg_db.revision, 3)
        connect_kwargs = fake_psycopg.connect.call_args.kwargs
        self.assertTrue(connect_kwargs["autocommit"])
        self.assertEqual(connect_kwargs["connect_timeout"], 10)
        # Fast-path must NOT open a write transaction or execute any DDL/ALTER TABLE
        fake_conn.transaction.assert_not_called()
        executed_sql = " ".join(
            str(call.args[0]) for call in fake_cur.execute.call_args_list if call.args
        )
        self.assertNotIn("ALTER TABLE", executed_sql)
        self.assertNotIn("pg_advisory_xact_lock", executed_sql)


class TestReadmeSync(unittest.TestCase):
    def test_sync_readme_check_passes_on_fresh_readme_and_fails_on_drift(self) -> None:
        from scripts import sync_readme

        readme_path = Path(__file__).resolve().parent.parent / "README.md"
        self.assertTrue(readme_path.exists(), "README.md must exist at repository root")
        self.assertTrue(sync_readme.check_readme(readme_path))

        with tempfile.TemporaryDirectory() as tmpdir:
            temp_readme = Path(tmpdir) / "README.md"
            original = readme_path.read_text(encoding="utf-8")
            drifted = original.replace(
                "<!-- AUTO_LEXICON_STATS:START -->\n",
                "<!-- AUTO_LEXICON_STATS:START -->\nDRIFTED LINE\n",
                1,
            )
            self.assertNotEqual(original, drifted, "Marker AUTO_LEXICON_STATS must exist")
            temp_readme.write_text(drifted, encoding="utf-8")
            self.assertFalse(sync_readme.check_readme(temp_readme))

            # sync_readme rewrites stale blocks back to canonical output
            changed = sync_readme.sync_readme(temp_readme)
            self.assertTrue(changed)
            self.assertTrue(sync_readme.check_readme(temp_readme))
            # Running sync_readme again is idempotent
            self.assertFalse(sync_readme.sync_readme(temp_readme))


class TestCrudPerformanceOptimizations(unittest.TestCase):
    def _make_pg_db(self) -> tuple[Any, Any, Any]:
        import sys
        from unittest.mock import MagicMock, patch

        import db as db_mod

        fake_conn = MagicMock()
        fake_cur = MagicMock()
        fake_cur.__enter__.return_value = fake_cur
        fake_cur.__exit__.return_value = False
        seed_hash = db_mod._compute_seed_hash(
            db_mod.DEFAULT_LEXICON_JSON, db_mod.DEFAULT_AFFIX_JSON
        )
        fake_cur.fetchone.side_effect = [
            {"value": db_mod.SCHEMA_VERSION},
            {"value": seed_hash},
            {"cnt": 724},
            {"value": "3"},
        ]
        fake_conn.cursor.return_value = fake_cur

        fake_psycopg = MagicMock()
        fake_psycopg.OperationalError = RuntimeError
        fake_psycopg.InterfaceError = RuntimeError
        fake_psycopg.connect.return_value = fake_conn

        fake_rows = MagicMock()
        fake_rows.dict_row = object()

        with patch.dict(
            sys.modules,
            {"psycopg": fake_psycopg, "psycopg.rows": fake_rows},
        ):
            pg_db = db_mod.DobhashiDB(database_url="postgresql://user:pass@host/db")

        fake_cur.reset_mock()
        fake_conn.reset_mock()
        fake_conn.cursor.return_value = fake_cur
        fake_cur.fetchone.side_effect = None
        return pg_db, fake_conn, fake_cur

    def test_pg_lexicon_and_affix_mutations_use_single_round_trip_cte(self) -> None:
        pg_db, fake_conn, fake_cur = self._make_pg_db()

        # 1. upsert_lexicon_entry: 1 execute, no transaction()
        fake_cur.fetchone.return_value = {
            "id": 999,
            "bn_word": "পরীক্ষা",
            "pa_clean": "پریکشا",
            "pa_vocalized": "پَرِیکشا",
            "ipa": "porikkʰa",
            "category": "custom",
            "allow_suffix_split": 1,
            "priority": 90,
            "bn_canonical": "পরীক্ষা",
            "origin": "custom",
            "updated_by": "a@b.c",
            "updated_at": "2026-12-20T00:00:00Z",
            "new_rev": "4",
        }
        entry = pg_db.upsert_lexicon_entry(
            "পরীক্ষা", "پریکشا", "پَرِیکشا", ipa="porikkʰa", updated_by="a@b.c"
        )
        self.assertEqual(entry.id, 999)
        self.assertEqual(pg_db.revision, 4)
        self.assertEqual(fake_cur.execute.call_count, 1)
        fake_conn.transaction.assert_not_called()

        # 2. delete_lexicon_entry: 1 execute, no transaction()
        fake_cur.reset_mock()
        fake_conn.reset_mock()
        fake_cur.fetchone.return_value = {"deleted_cnt": 1, "new_rev": "5"}
        self.assertTrue(pg_db.delete_lexicon_entry("পরীক্ষা", deleted_by="a@b.c"))
        self.assertEqual(pg_db.revision, 5)
        self.assertEqual(fake_cur.execute.call_count, 1)
        fake_conn.transaction.assert_not_called()

        # 3. upsert_prefix_rule & delete_prefix_rule: 1 execute each, no transaction()
        fake_cur.reset_mock()
        fake_conn.reset_mock()
        fake_cur.fetchone.return_value = {
            "id": 12,
            "bn_prefix": "অতি",
            "pa_prefix": "اتی",
            "pa_vocalized_prefix": "اَتِی",
            "new_rev": "6",
        }
        pref = pg_db.upsert_prefix_rule("অতি", "اتی", "اَتِی")
        self.assertEqual(pref.id, 12)
        self.assertEqual(pg_db.revision, 6)
        self.assertEqual(fake_cur.execute.call_count, 1)
        fake_conn.transaction.assert_not_called()

        fake_cur.reset_mock()
        fake_conn.reset_mock()
        fake_cur.fetchone.return_value = {"deleted_cnt": 1, "new_rev": "7"}
        self.assertTrue(pg_db.delete_prefix_rule("অতি"))
        self.assertEqual(pg_db.revision, 7)
        self.assertEqual(fake_cur.execute.call_count, 1)
        fake_conn.transaction.assert_not_called()

        # 4. upsert_suffix_rule & delete_suffix_rule: 1 execute each, no transaction()
        fake_cur.reset_mock()
        fake_conn.reset_mock()
        fake_cur.fetchone.return_value = {
            "id": 44,
            "bn_suffix": "গণ",
            "pa_suffix": "گون",
            "pa_vocalized_suffix": "گون",
            "new_rev": "8",
        }
        suff = pg_db.upsert_suffix_rule("গণ", "گون", "گون")
        self.assertEqual(suff.id, 44)
        self.assertEqual(pg_db.revision, 8)
        self.assertEqual(fake_cur.execute.call_count, 1)
        fake_conn.transaction.assert_not_called()

        fake_cur.reset_mock()
        fake_conn.reset_mock()
        fake_cur.fetchone.return_value = {"deleted_cnt": 1, "new_rev": "9"}
        self.assertTrue(pg_db.delete_suffix_rule("গণ"))
        self.assertEqual(pg_db.revision, 9)
        self.assertEqual(fake_cur.execute.call_count, 1)
        fake_conn.transaction.assert_not_called()

    def test_sqlite_invalidate_cache_bulk_review_golden_and_comments(self) -> None:
        from unittest.mock import patch

        from db import DobhashiDB
        from engine import DobhashiEngine
        from web_app import create_app

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "perf.db"
            db = DobhashiDB(db_path=db_path)
            engine = DobhashiEngine(db=db)
            try:
                # Warm cache
                _ = engine.transliterate("কিতাব", log_unknown=False)
                # invalidate_cache performs zero DB calls
                with patch.object(db, "get_all_lexicon_maps") as spy_maps:
                    engine.invalidate_cache()
                    spy_maps.assert_not_called()
                # Next transliteration reloads lazily once and sees new entry
                db.upsert_lexicon_entry("কিতাব", "کِتاب-تست", "کِتاب-تست")
                res = engine.transliterate("কিতাব", log_unknown=False)
                self.assertEqual(res.clean, "کِتاب-تست")

                # Unknown words in one sentence flush in ONE bulk call with aggregated counts
                with patch.object(db, "log_review_words_bulk", wraps=db.log_review_words_bulk) as spy_bulk:
                    engine.transliterate("অজানাশব্দএক অজানাশব্দদুই অজানাশব্দএক", log_unknown=True)
                    self.assertEqual(spy_bulk.call_count, 1)
                queue = {item.bn_word: item for item in db.get_review_queue(limit=20)}
                self.assertEqual(queue["অজানাশব্দএক"].seen_count, 2)
                self.assertEqual(queue["অজানাশব্দদুই"].seen_count, 1)

                # Atomic suggestion + status update
                note, created = db.create_or_bump_note(bn_word="অজানাশব্দএক", note="check")
                self.assertTrue(created)
                ready = db.save_note_ai_suggestion_and_status(
                    note.id,
                    {"pa_clean": "اجانا", "pa_vocalized": "اَجانہ", "confidence": 0.9},
                    model="test-model",
                    status="ai_ready",
                )
                self.assertIsNotNone(ready)
                assert ready is not None
                self.assertEqual(ready.status, "ai_ready")
                self.assertEqual(ready.ai_pa_clean, "اجانا")
                self.assertEqual(ready.ai_model, "test-model")

                # Atomic comment insert returns None when note does not exist
                self.assertIsNone(
                    db.add_note_comment_if_exists(999999, author_email="u@x", body="hi")
                )
                comment = db.add_note_comment_if_exists(note.id, author_email="u@x", body="ok")
                self.assertIsNotNone(comment)

                # Bulk golden import
                count = db.bulk_upsert_golden_tests(
                    [
                        {"bn_input": "খবর", "expected_clean": "خبر", "category": "bulk"},
                        {"bn_input": "সালাম", "expected_clean": "سلام", "category": "bulk"},
                    ],
                    created_by="u@x",
                )
                self.assertEqual(count, 2)
                self.assertEqual(db.count_golden_tests(), 2)
            finally:
                engine.close()

            # HTTP check: comment on missing note returns 404, import uses bulk route cleanly
            app = create_app(db_path=db_path)
            with _LiveTestClient(app) as client:
                r404 = client.post("/api/notes/999999/comments", json={"body": "nope"})
                self.assertEqual(r404.status_code, 404)
                r_imp = client.post(
                    "/api/golden/import",
                    json={
                        "items": [
                            {"bn_input": "হক", "expected_clean": "حق", "category": "bulk"},
                            {"bn_input": "কলম", "expected_clean": "قلم", "category": "bulk"},
                        ]
                    },
                )
                self.assertEqual(r_imp.status_code, 200)
                self.assertEqual(r_imp.json()["imported"], 2)
                self.assertEqual(r_imp.json()["total"], 4)

                r_patch = client.patch(
                    f"/api/notes/{note.id}",
                    json={"status": "needs_discussion", "note": "updated"},
                )
                self.assertEqual(r_patch.status_code, 200)
                self.assertEqual(r_patch.json()["note"]["status"], "needs_discussion")
                self.assertEqual(r_patch.json()["note"]["note"], "updated")

    def test_vercel_json_pins_function_region_to_sin1(self) -> None:
        import json

        vercel_cfg_path = Path(__file__).resolve().parent.parent / "vercel.json"
        cfg = json.loads(vercel_cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(cfg.get("regions"), ["sin1"])


if __name__ == "__main__":
    unittest.main()
