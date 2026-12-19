"""Real-path unit and integration tests for the Dobhashi transliteration engine."""

from __future__ import annotations

import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import requests
import uvicorn
from bs4 import BeautifulSoup

from db import DobhashiDB, resolve_storage_config
from engine import DobhashiEngine
from g2p import bengali_to_ipa, canonicalize_bn_variants, g2p_phonemes, normalize_bengali
from renderer import DO_CHASHMI_HE, NOON_GHUNNA, TASHDID, render_phonemes
from web_app import create_app
from wiki_demo import convert_wiki_html


class TestNormalizationAndG2P(unittest.TestCase):
    def test_nukta_and_nfc_normalization(self) -> None:
        # Decomposed য+়, ড+়, ঢ+় -> canonical precomposed U+09DF, U+09DC, U+09DD
        raw = "দুনিয\u09bcা ড\u09bcাল ঢ\u09bcোল"
        norm = normalize_bengali(raw)
        self.assertEqual(norm, "দুনি\u09dfা \u09dcাল \u09ddোল")
        self.assertIn("\u09df", norm)
        self.assertIn("\u09dc", norm)
        self.assertIn("\u09dd", norm)

    def test_word_final_inherent_deletion_and_medial_rounding(self) -> None:
        self.assertEqual(bengali_to_ipa("কলম"), "kɔlom")
        self.assertEqual(bengali_to_ipa("আকাশ"), "akaʃ")

    def test_vowel_harmony(self) -> None:
        self.assertEqual(bengali_to_ipa("অতি"), "oti")
        self.assertEqual(bengali_to_ipa("মধু"), "modʰu")
        self.assertEqual(bengali_to_ipa("রক্ষা"), "rokkʰa")
        self.assertEqual(bengali_to_ipa("সত্য"), "ʃotto")

    def test_conjunct_and_phala_rules(self) -> None:
        # ক্ষ: initial /kʰ/, medial /kkʰ/
        self.assertEqual(bengali_to_ipa("ক্ষমা"), "kʰɔma")
        self.assertEqual(bengali_to_ipa("ক্ষতি"), "kʰoti")
        self.assertEqual(bengali_to_ipa("রক্ষা"), "rokkʰa")
        # জ্ঞ: initial /gæ̃/, medial /ggɔ̃/ (or /ggæ̃/ with া)
        self.assertEqual(bengali_to_ipa("জ্ঞান"), "gæ̃n")
        self.assertEqual(bengali_to_ipa("অজ্ঞ"), "ɔggɔ̃")
        self.assertEqual(bengali_to_ipa("বিজ্ঞান"), "biggæ̃n")
        # য-ফলা: initial /æ/, medial gemination
        self.assertEqual(bengali_to_ipa("ব্যথা"), "bætʰa")
        self.assertEqual(bengali_to_ipa("সত্য"), "ʃotto")
        # ব-ফলা: initial silent, medial gemination
        self.assertEqual(bengali_to_ipa("স্বাধীন"), "ʃadʰin")
        self.assertEqual(bengali_to_ipa("বিশ্ব"), "biʃʃo")
        # ম-ফলা: nasalized gemination (except after ন/ম/ল etc.)
        self.assertEqual(bengali_to_ipa("পদ্ম"), "pɔddõ")
        self.assertEqual(bengali_to_ipa("আত্মা"), "attã")
        self.assertEqual(bengali_to_ipa("জন্ম"), "dʒɔnmo")

    def test_sibilant_assimilation(self) -> None:
        self.assertEqual(bengali_to_ipa("বিস্তার"), "bistar")
        self.assertEqual(bengali_to_ipa("স্থান"), "stʰan")
        self.assertEqual(bengali_to_ipa("স্নান"), "snan")
        self.assertEqual(bengali_to_ipa("স্রোত"), "srot")
        self.assertEqual(bengali_to_ipa("আকাশ"), "akaʃ")


class TestRendererOrthography(unittest.TestCase):
    def test_aspirates_use_do_chashmi_he(self) -> None:
        rendered = render_phonemes(g2p_phonemes("খবর"))
        self.assertIn("ک" + DO_CHASHMI_HE, rendered.clean)
        rendered_bh = render_phonemes(g2p_phonemes("ভাল"))
        self.assertIn("ب" + DO_CHASHMI_HE, rendered_bh.clean)

    def test_retroflexes_and_nasalization(self) -> None:
        rendered_chand = render_phonemes(g2p_phonemes("চাঁদ"))
        self.assertIn(NOON_GHUNNA, rendered_chand.clean)
        self.assertIn(NOON_GHUNNA, rendered_chand.vocalized)

        rendered_retro = render_phonemes(g2p_phonemes("টাডাড়"))
        self.assertIn("ٹ", rendered_retro.clean)
        self.assertIn("ڈ", rendered_retro.clean)
        self.assertIn("ڑ", rendered_retro.clean)

    def test_initial_vowels_use_alif_carrier(self) -> None:
        self.assertTrue(render_phonemes(g2p_phonemes("আকাশ")).clean.startswith("آ"))
        self.assertTrue(render_phonemes(g2p_phonemes("ইট")).vocalized.startswith("اِ"))
        self.assertTrue(render_phonemes(g2p_phonemes("উপর")).vocalized.startswith("اُ"))
        self.assertTrue(render_phonemes(g2p_phonemes("এলাকা")).clean.startswith("اے"))
        self.assertTrue(render_phonemes(g2p_phonemes("ওজন")).clean.startswith("او"))

    def test_geminate_uses_tashdid_in_vocalized_mode(self) -> None:
        rendered_satya = render_phonemes(g2p_phonemes("সত্য"))
        self.assertNotIn(TASHDID, rendered_satya.clean)
        self.assertIn(TASHDID, rendered_satya.vocalized)

        rendered_rakkha = render_phonemes(g2p_phonemes("রক্ষা"))
        self.assertIn("ک" + TASHDID + DO_CHASHMI_HE, rendered_rakkha.vocalized)


class TestLayeredEngineAndSQLite(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test_dobhashi.db"
        self.db = DobhashiDB(db_path=self.db_path)
        self.engine = DobhashiEngine(db=self.db)

    def tearDown(self) -> None:
        self.engine.close()
        self.db.close()
        self.tmp.cleanup()

    def test_seed_counts(self) -> None:
        self.assertGreaterEqual(self.db.count_lexicon(), 400)
        suffixes = self.db.get_suffix_rules()
        lengths = [len(s.bn_suffix) for s in suffixes]
        self.assertEqual(lengths, sorted(lengths, reverse=True))
        self.assertGreaterEqual(len(self.db.get_prefix_rules()), 5)

    def test_etymological_root_restoration_and_variant_folding(self) -> None:
        expected_roots = {
            "জরুরী": ("ضروری", "arabic"),
            "জরুরি": ("ضروری", "arabic"),
            "জুলুম": ("ظلم", "arabic"),
            "জিকির": ("ذکر", "arabic"),
            "জমিন": ("زمین", "persian"),
            "সবর": ("صبر", "arabic"),
            "সওয়াব": ("ثواب", "arabic"),
            "কলম": ("قلم", "arabic"),
            "গরিব": ("غریب", "arabic"),
            "গরীব": ("غریب", "arabic"),
            "ফকির": ("فقیر", "arabic"),
            "ফকীর": ("فقیر", "arabic"),
            "ইজ্জত": ("عزت", "arabic"),
            "খেয়াল": ("خیال", "arabic"),
            "তরফ": ("طرف", "arabic"),
            "শহীদ": ("شہید", "arabic"),
            "শহিদ": ("شہید", "arabic"),
        }
        for bn_word, (expected_pa, expected_origin) in expected_roots.items():
            res = self.engine.transliterate(bn_word, log_unknown=False)
            tok = res.tokens[0]
            self.assertEqual(tok["clean"], expected_pa, f"Failed for {bn_word}")
            self.assertEqual(tok["source_layer"], "lexicon", f"Layer mismatch for {bn_word}")
            self.assertEqual(tok["origin"], expected_origin, f"Origin mismatch for {bn_word}")

    def test_affix_and_root_decomposition_without_space(self) -> None:
        cases = {
            "জরুরীভাবে": ("ضروری\u200cبھابے", "stem+suffix", "arabic"),
            "খবরদার": ("خبردار", "stem+suffix", "arabic"),
            "বাংলাদেশি": ("بنگلہ دیشی", "stem+suffix", "proper_noun"),
            "বেআইনি": ("بےآئینی", "affix+root", "persian"),
            "গরহাজির": ("غیرحاضر", "affix+root", "arabic"),
            "লাজবাব": ("لاجواب", "affix+root", "arabic"),
            "নামঞ্জুর": ("نامنظور", "affix+root", "arabic"),
        }
        for bn_word, (expected_pa, expected_layer, expected_origin) in cases.items():
            res = self.engine.transliterate(bn_word, log_unknown=False)
            tok = res.tokens[0]
            self.assertEqual(tok["clean"], expected_pa, f"Failed for {bn_word}")
            self.assertEqual(tok["source_layer"], expected_layer, f"Layer mismatch for {bn_word}")
            self.assertEqual(tok["origin"], expected_origin, f"Origin mismatch for {bn_word}")

        # Ensure native Bengali words are never falsely split or corrupted by loanword rules
        for native_word in ("জল", "ফুল", "কমল", "সত্য"):
            res = self.engine.transliterate(native_word, log_unknown=False)
            self.assertEqual(res.tokens[0]["source_layer"], "g2p_fallback", native_word)

    def test_bengali_numeral_conversion_vs_protected_ascii(self) -> None:
        text = "১৯৭১ থেকে ২০২৬ সাল, ১২,৩৪৫.৬৭ টাকা [১২] এবং 2026 [1]।"
        res = self.engine.transliterate(text, log_unknown=False)
        by_orig = {t["original"]: t for t in res.tokens}

        self.assertEqual(by_orig["১৯৭১"]["clean"], "۱۹۷۱")
        self.assertEqual(by_orig["১৯৭১"]["source_layer"], "numeral")
        self.assertEqual(by_orig["২০২৬"]["clean"], "۲۰۲۶")
        self.assertEqual(by_orig["১২,৩৪৫.৬৭"]["clean"], "۱۲,۳۴۵.۶۷")
        self.assertEqual(by_orig["[১২]"]["clean"], "[۱۲]")
        self.assertEqual(by_orig["[১২]"]["source_layer"], "numeral")

        # ASCII digits and citations stay protected
        self.assertEqual(by_orig["2026"]["clean"], "2026")
        self.assertEqual(by_orig["2026"]["source_layer"], "protected")
        self.assertEqual(by_orig["[1]"]["clean"], "[1]")
        self.assertEqual(by_orig["[1]"]["source_layer"], "protected")

    def test_non_destructive_legacy_db_migration(self) -> None:
        legacy_path = Path(self.tmp.name) / "legacy.db"
        conn = sqlite3.connect(legacy_path)
        conn.executescript(
            """
            CREATE TABLE lexicon_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bn_word TEXT NOT NULL UNIQUE,
                pa_clean TEXT NOT NULL,
                pa_vocalized TEXT NOT NULL,
                ipa TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                allow_suffix_split INTEGER NOT NULL DEFAULT 1,
                priority INTEGER NOT NULL DEFAULT 10
            );
            INSERT INTO lexicon_entries (bn_word, pa_clean, pa_vocalized, ipa, category)
            VALUES ('কাস্টমশব্দ', 'کسٹم', 'کَسٹَم', 'kustom', 'custom');
            """
        )
        conn.commit()
        conn.close()

        with DobhashiDB(db_path=legacy_path) as migrated_db:
            custom = migrated_db.get_lexicon_entry("কাস্টমশব্দ")
            self.assertIsNotNone(custom)
            self.assertEqual(custom.pa_clean, "کسٹم")
            self.assertEqual(custom.bn_canonical, canonicalize_bn_variants("কাস্টমশব্দ"))
            # Newly seeded Arabic roots also available after migration
            zaruri = migrated_db.get_lexicon_entry("জরুরী")
            self.assertIsNotNone(zaruri)
            self.assertEqual(zaruri.pa_clean, "ضروری")

    def test_phrase_lexicon_suffix_protected_and_g2p_layers(self) -> None:
        text = "আসসালামু আলাইকুম! কিতাবগুলোতে খবরটা ও কমল https://example.com [1]।"
        res = self.engine.transliterate(text, log_unknown=True)
        by_orig = {t["original"]: t for t in res.tokens}

        self.assertEqual(by_orig["আসসালামু আলাইকুম"]["source_layer"], "phrase")
        self.assertEqual(by_orig["আসসালামু আলাইকুম"]["clean"], "السلام علیکم")

        self.assertEqual(by_orig["কিতাবগুলোতে"]["source_layer"], "stem+suffix")
        self.assertIn("کتاب", by_orig["কিতাবগুলোতে"]["clean"])
        self.assertIn("گلوتے", by_orig["কিতাবগুলোতে"]["clean"])

        self.assertEqual(by_orig["খবরটা"]["source_layer"], "stem+suffix")
        self.assertEqual(by_orig["খবরটা"]["clean"], "خبرٹا")

        self.assertEqual(by_orig["কমল"]["source_layer"], "g2p_fallback")
        self.assertEqual(by_orig["কমল"]["ipa"], "kɔmol")

        self.assertEqual(by_orig["https://example.com"]["source_layer"], "protected")
        self.assertEqual(by_orig["[1]"]["source_layer"], "protected")

        # Review queue logged কমল
        queue_words = {item.bn_word for item in self.db.get_review_queue()}
        self.assertIn("কমল", queue_words)

    def test_iterative_multi_suffix_split(self) -> None:
        res = self.engine.transliterate("কিতাবগুলোকে", log_unknown=False)
        tok = res.tokens[0]
        self.assertEqual(tok["source_layer"], "stem+suffix")
        self.assertIn("کتاب", tok["clean"])
        self.assertIn("گلو", tok["clean"])
        self.assertIn("کے", tok["clean"])

    def test_live_override_takes_effect_immediately(self) -> None:
        before = self.engine.transliterate("কমল", log_unknown=True)
        self.assertEqual(before.tokens[0]["source_layer"], "g2p_fallback")

        self.db.upsert_lexicon_entry("কমল", "کمل", "کَمَل", "kɔmol", category="custom")

        after = self.engine.transliterate("কমল", log_unknown=True)
        self.assertEqual(after.tokens[0]["source_layer"], "lexicon")
        self.assertEqual(after.tokens[0]["clean"], "کمل")
        self.assertEqual(after.tokens[0]["vocalized"], "کَمَل")

        # Removed from review_queue once promoted to lexicon
        queue_words = {item.bn_word for item in self.db.get_review_queue()}
        self.assertNotIn("কমল", queue_words)

    def test_wiki_html_conversion_preserves_exclusions_and_bdi(self) -> None:
        sample_html = """<!DOCTYPE html>
        <html lang="bn">
          <head><base href="//bn.wikipedia.org/wiki/"></head>
          <body>
            <p>ঢাকা <a href="./বাংলাদেশ">বাংলাদেশ</a> এর রাজধানী 2026 [1]।</p>
            <p lang="en">English paragraph with ঢাকা must be skipped.</p>
            <code>বাংলাদেশ_code</code>
            <math><mi>ঢাকা</mi></math>
            <style>.x { content: "ঢাকা"; }</style>
            <script>const s = "ঢাকা";</script>
          </body>
        </html>
        """
        out_html, stats = convert_wiki_html(sample_html, title="ঢাকা", engine=self.engine)
        soup = BeautifulSoup(out_html, "html.parser")

        self.assertEqual(soup.html["dir"], "rtl")
        self.assertIn("Noto Naskh Arabic", out_html)
        self.assertIn("Noto Nastaliq Urdu", out_html)
        self.assertGreater(stats.nodes_converted, 0)

        # Rewritten internal link
        link = soup.find(
            "a",
            href=f"https://bn.wikipedia.org/wiki/{quote('বাংলাদেশ', safe=':/_')}",
        )
        self.assertIsNotNone(link)
        self.assertEqual(link.get_text(), "بنگلہ دیش")

        # Non-Perso-Arabic tokens wrapped in <bdi dir="ltr">
        bdi_texts = [b.get_text() for b in soup.find_all("bdi", attrs={"dir": "ltr"})]
        self.assertIn("2026", bdi_texts)
        self.assertIn("[1]", bdi_texts)

        # Excluded nodes untouched
        en_p = soup.find("p", attrs={"lang": "en"})
        self.assertIn("ঢাকা", en_p.get_text())
        self.assertEqual(soup.find("code").get_text(), "বাংলাদেশ_code")
        self.assertEqual(soup.find("math").get_text(), "ঢাকা")

    def test_wiki_proxy_link_rewriting_preserves_params_and_skips_files(self) -> None:
        encoded_bd = quote("বাংলাদেশ", safe="")
        sample_html = f"""<!DOCTYPE html>
        <html lang="bn">
          <body>
            <p>
              <a href="./{encoded_bd}#ইতিহাস">বাংলাদেশ</a>
              <a href="./File:Dhaka.jpg">ছবি</a>
            </p>
          </body>
        </html>
        """
        out_html, _stats = convert_wiki_html(
            sample_html,
            title="ঢাকা",
            engine=self.engine,
            mode="vocalized",
            font="nastaliq",
            link_mode="proxy",
            proxy_prefix="/wiki",
        )
        soup = BeautifulSoup(out_html, "html.parser")
        self.assertIn("nastaliq", soup.body.get("class", []))

        links = soup.find_all("a")
        hrefs = [a.get("href", "") for a in links]
        expected_proxy = f"/wiki/{encoded_bd}?mode=vocalized&font=nastaliq#ইতিহাস"
        self.assertIn(expected_proxy, hrefs)
        self.assertTrue(
            any(h.startswith("https://bn.wikipedia.org/wiki/File:Dhaka.jpg") for h in hrefs)
        )


class TestWebAppHTTP(unittest.TestCase):
    """End-to-end HTTP tests against a real uvicorn server using an isolated SQLite DB."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "web_test.db"
        cls.app = create_app(db_path=cls.db_path)

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        sock.close()

        cls.config = uvicorn.Config(
            cls.app,
            host="127.0.0.1",
            port=cls.port,
            log_level="error",
        )
        cls.server = uvicorn.Server(cls.config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()

        cls.base_url = f"http://127.0.0.1:{cls.port}"
        for _ in range(50):
            try:
                r = requests.get(f"{cls.base_url}/", timeout=1)
                if r.status_code == 200:
                    break
            except requests.RequestException:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.should_exit = True
        cls.thread.join(timeout=5)
        cls.tmp.cleanup()

    def test_index_and_full_override_lifecycle(self) -> None:
        # 1. GET / serves public/index.html
        idx_res = requests.get(f"{self.base_url}/", timeout=5)
        self.assertEqual(idx_res.status_code, 200)
        self.assertIn("Noto Nastaliq Urdu", idx_res.text)
        self.assertIn("Dobhashi Studio", idx_res.text)

        # 2. POST /api/translate logs unseen native word কমল into review_queue,
        # restores Arabic root জরুরী -> ضروری, and converts Bengali digits ১৯৭১ -> ۱۹۷۱
        tr1 = requests.post(
            f"{self.base_url}/api/translate",
            json={"text": "কমল ও জরুরী খবরটা ১৯৭১"},
            timeout=5,
        )
        self.assertEqual(tr1.status_code, 200)
        data1 = tr1.json()
        by_orig1 = {t["original"]: t for t in data1["tokens"]}
        self.assertEqual(by_orig1["কমল"]["source_layer"], "g2p_fallback")
        self.assertEqual(by_orig1["জরুরী"]["clean"], "ضروری")
        self.assertEqual(by_orig1["জরুরী"]["origin"], "arabic")
        self.assertEqual(by_orig1["খবরটা"]["source_layer"], "stem+suffix")
        self.assertEqual(by_orig1["১৯৭১"]["clean"], "۱۹۷۱")
        self.assertEqual(by_orig1["১৯৭১"]["source_layer"], "numeral")

        # 3. GET /api/review-queue contains কমল
        q_res = requests.get(f"{self.base_url}/api/review-queue", timeout=5)
        self.assertEqual(q_res.status_code, 200)
        q_words = [item["bn_word"] for item in q_res.json()["items"]]
        self.assertIn("কমল", q_words)

        # 4. POST /api/exceptions adds কমল override and removes it from review_queue
        up_res = requests.post(
            f"{self.base_url}/api/exceptions",
            json={
                "bn_word": "কমল",
                "pa_clean": "کمل",
                "pa_vocalized": "کَمَل",
                "ipa": "kɔmol",
                "origin": "custom",
                "category": "custom",
                "allow_suffix_split": True,
            },
            timeout=5,
        )
        self.assertEqual(up_res.status_code, 200)
        self.assertEqual(up_res.json()["entry"]["pa_clean"], "کمل")

        # Search via GET /api/exceptions?q=জরুরি&origin=arabic
        exc_res = requests.get(
            f"{self.base_url}/api/exceptions",
            params={"q": "জরুরী", "origin": "arabic"},
            timeout=5,
        )
        self.assertEqual(exc_res.status_code, 200)
        self.assertTrue(any(i["pa_clean"] == "ضروری" for i in exc_res.json()["items"]))

        # Verify bulk import endpoint
        bulk_res = requests.post(
            f"{self.base_url}/api/exceptions/import",
            json={
                "entries": [
                    {
                        "bn_word": "তাজ্জব",
                        "pa_clean": "تعجب",
                        "pa_vocalized": "تَعَجُّب",
                        "ipa": "taddʒob",
                        "origin": "arabic",
                        "category": "loanword",
                    }
                ]
            },
            timeout=5,
        )
        self.assertEqual(bulk_res.status_code, 200)
        self.assertEqual(bulk_res.json()["imported"], 1)

        # Verify review_queue resolved কমল
        q_after = requests.get(f"{self.base_url}/api/review-queue", timeout=5)
        self.assertNotIn("কমল", [i["bn_word"] for i in q_after.json()["items"]])

        # Re-translate immediately reflects override
        tr2 = requests.post(
            f"{self.base_url}/api/translate",
            json={"text": "কমল"},
            timeout=5,
        )
        self.assertEqual(tr2.json()["tokens"][0]["source_layer"], "lexicon")
        self.assertEqual(tr2.json()["clean"], "کمل")

        # 5. DELETE /api/exceptions/কমল removes override and reverts to g2p_fallback
        del_res = requests.delete(
            f"{self.base_url}/api/exceptions/{quote('কমল', safe='')}",
            timeout=5,
        )
        self.assertEqual(del_res.status_code, 200)
        self.assertTrue(del_res.json()["deleted"])

        tr3 = requests.post(
            f"{self.base_url}/api/translate",
            json={"text": "কমল"},
            timeout=5,
        )
        self.assertEqual(tr3.json()["tokens"][0]["source_layer"], "g2p_fallback")

    def test_health_and_translate_length_cap(self) -> None:
        health = requests.get(f"{self.base_url}/api/health", timeout=5)
        self.assertEqual(health.status_code, 200)
        hdata = health.json()
        self.assertEqual(hdata["status"], "ok")
        self.assertEqual(hdata["storage"], "sqlite")
        self.assertGreaterEqual(hdata["lexicon_count"], 400)
        self.assertTrue(hdata["writes_enabled"])
        self.assertFalse(hdata["requires_admin_token"])

        too_long = requests.post(
            f"{self.base_url}/api/translate",
            json={"text": "ক" * 20_001},
            timeout=5,
        )
        self.assertEqual(too_long.status_code, 422)

    def test_wiki_proxy_cache_header_and_no_review_logging(self) -> None:
        fake_html = "<html><body><p>ঢাকা এবং অপরিচিতকমলশব্দ।</p></body></html>"
        with patch("wiki_demo.fetch_bengali_wikipedia_html", return_value=fake_html):
            resp = requests.get(
                f"{self.base_url}/wiki/{quote('ঢাকা', safe='')}?mode=clean&font=nastaliq",
                timeout=5,
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.headers.get("Cache-Control"),
            "public, s-maxage=3600, stale-while-revalidate=86400",
        )
        self.assertIn("ڈھاکہ", resp.text)

        q_res = requests.get(f"{self.base_url}/api/review-queue", timeout=5)
        q_words = [item["bn_word"] for item in q_res.json()["items"]]
        self.assertNotIn("অপরিচিতকমলশব্দ", q_words)


class TestVercelReadiness(unittest.TestCase):
    def test_resolve_storage_config_precedence(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(resolve_storage_config(), ("sqlite", "dobhashi_demo.db"))
            self.assertEqual(
                resolve_storage_config(db_path="custom.db"), ("sqlite", "custom.db")
            )
            self.assertEqual(
                resolve_storage_config(database_url="postgresql://u:p@h/db"),
                ("postgres", "postgresql://u:p@h/db"),
            )

        with patch.dict(os.environ, {"VERCEL": "1"}, clear=True):
            self.assertEqual(
                resolve_storage_config(), ("sqlite", "/tmp/dobhashi_demo.db")
            )

        with patch.dict(
            os.environ,
            {"VERCEL": "1", "DATABASE_URL": "postgresql://u:p@h/db"},
            clear=True,
        ):
            self.assertEqual(
                resolve_storage_config(), ("postgres", "postgresql://u:p@h/db")
            )

    def test_seed_hash_skips_redundant_reseed_and_preserves_custom_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "seed_test.db"
            with DobhashiDB(db_path=db_path) as db1:
                db1.upsert_lexicon_entry("কাস্টমশব্দ", "کسٹم", "کَسٹَم", "kustom")
                self.assertFalse(db1.seed_defaults())
            with DobhashiDB(db_path=db_path) as db2:
                # Re-opening with unchanged seed files skips re-seeding
                self.assertFalse(db2.seed_defaults())
                custom = db2.get_lexicon_entry("কাস্টমশব্দ")
                self.assertIsNotNone(custom)
                self.assertEqual(custom.pa_clean, "کسٹم")

    def test_engine_cache_invalidates_on_direct_db_upsert(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cache_test.db"
            with DobhashiDB(db_path=db_path) as db, DobhashiEngine(db=db) as eng:
                before = eng.transliterate("কমল", log_unknown=False)
                self.assertEqual(before.tokens[0]["source_layer"], "g2p_fallback")
                with patch.object(
                    db, "get_all_lexicon_maps", wraps=db.get_all_lexicon_maps
                ) as spy:
                    eng.transliterate("জরুরী", log_unknown=False)
                    self.assertEqual(spy.call_count, 0)

                db.upsert_lexicon_entry("কমল", "کمل", "کَمَل", "kɔmol")
                after = eng.transliterate("কমল", log_unknown=False)
                self.assertEqual(after.tokens[0]["source_layer"], "lexicon")
                self.assertEqual(after.tokens[0]["clean"], "کمل")

    def _start_temp_server(self, app):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        for _ in range(50):
            try:
                if requests.get(f"{base}/api/health", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                time.sleep(0.05)
        return server, thread, base

    def test_admin_token_and_read_only_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "auth_test.db"
            app = create_app(db_path=db_path, admin_token="secret-xyz", read_only=False)
            server, thread, base = self._start_temp_server(app)
            try:
                h = requests.get(f"{base}/api/health", timeout=5).json()
                self.assertTrue(h["requires_admin_token"])
                self.assertTrue(h["writes_enabled"])

                unauth = requests.post(
                    f"{base}/api/exceptions",
                    json={"bn_word": "কমল", "pa_clean": "کمل"},
                    timeout=5,
                )
                self.assertEqual(unauth.status_code, 401)

                auth = requests.post(
                    f"{base}/api/exceptions",
                    headers={"X-Admin-Token": "secret-xyz"},
                    json={"bn_word": "কমল", "pa_clean": "کمل"},
                    timeout=5,
                )
                self.assertEqual(auth.status_code, 200)
            finally:
                server.should_exit = True
                thread.join(timeout=5)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ro_test.db"
            app = create_app(db_path=db_path, read_only=True)
            server, thread, base = self._start_temp_server(app)
            try:
                h = requests.get(f"{base}/api/health", timeout=5).json()
                self.assertFalse(h["writes_enabled"])

                ro_post = requests.post(
                    f"{base}/api/exceptions",
                    json={"bn_word": "কমল", "pa_clean": "کمل"},
                    timeout=5,
                )
                self.assertEqual(ro_post.status_code, 403)
            finally:
                server.should_exit = True
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
