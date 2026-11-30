"""A remotely updated data catalog must survive outages and never become a command source."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from happy_bot import starter_catalog as catalog
from happy_bot.setup_options import describe, GIB


class StarterCatalogTests(unittest.TestCase):
    def test_updated_feature_thresholds_change_future_suggestions(self):
        thresholds = catalog.thresholds({})
        thresholds["potion_8m"]["ram_mib"] = 2048
        feed = {"schema":1, "revision":self.bundle["revision"] + 1, "models":[self.model], "feature_thresholds":thresholds}
        with patch.object(catalog,"_fetch",side_effect=lambda url: feed if url == catalog.FEED else {"layers":[{"size":5_000_000_000}]}):
            saved = catalog.catalog(self.root,refresh=True)
        rule = saved["feature_thresholds"]["potion_8m"]
        self.assertFalse(catalog.fits(rule,1024**3,4,2*1024**3))
        self.assertTrue(catalog.fits(rule,2*1024**3,4,2*1024**3))
        self.assertEqual(catalog.catalog(self.root)["feature_thresholds"],thresholds)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.bundle = json.loads(catalog.BUNDLED.read_bytes())
        self.model = {"model": "future:35b", "download_gb": 25, "memory_gib": 36, "cpu_threads": 0, "vision": True}

    def fetch(self, url):
        if url == catalog.FEED:
            return {"schema": 1, "revision": self.bundle["revision"] + 1, "models": [self.model]}
        return {"layers": [{"size": 25000000000}]}

    def test_new_model_without_app_update_and_offline_reuse(self):
        with patch.object(catalog, "_fetch", side_effect=self.fetch) as online:
            result = catalog.catalog(self.root, refresh=True)
            self.assertEqual(result["source"], "project")
            self.assertEqual(result["models"][0]["download_gb"], 25)
            self.assertEqual(catalog.catalog(self.root, refresh=True), result)
            self.assertEqual(online.call_count, 2)
        suggestion = describe({}, "x86_64", 16, {"MemAvailable": 16*GIB}, False, False,
                              48*GIB, models=result["models"])
        self.assertEqual(suggestion["chat"]["model"], "future:35b")
        with patch.object(catalog, "_fetch", side_effect=OSError("offline")):
            fallback = catalog.catalog(self.root, refresh=True, force=True)
            self.assertEqual(fallback["models"], result["models"])
            self.assertEqual(fallback["checked_at"], result["checked_at"])
            self.assertTrue(catalog.catalog(self.root)["update_failed"])

    def test_invalid_feed_does_not_query_registry_or_replace_models(self):
        self.model["model"] = "unexpected model"
        with patch.object(catalog, "_fetch", side_effect=self.fetch) as online:
            result = catalog.catalog(self.root, refresh=True)
            self.assertTrue(result["update_failed"])
            self.assertEqual(result["source"], "bundled")
            self.assertEqual(online.call_count, 1)

    def test_install_uses_newer_bundle_over_fresh_registry_cache(self):
        saved = dict(catalog.catalog(self.root), models=[self.model], source="registry",
                     checked_at=1, attempted_at=1)
        saved.pop("revision")
        (self.root / "starter-catalog.json").write_text(json.dumps(saved))
        result = catalog.catalog(self.root)
        self.assertEqual(result["source"], "bundled")
        self.assertEqual(result["models"], self.bundle["models"])

    def test_older_feed_cannot_roll_back_newer_cached_list(self):
        with patch.object(catalog, "_fetch", side_effect=self.fetch):
            catalog.catalog(self.root, refresh=True)
        with patch.object(catalog, "_fetch", return_value=json.loads(catalog.BUNDLED.read_bytes())):
            result = catalog.catalog(self.root, refresh=True, force=True)
        self.assertTrue(result["update_failed"])
        self.assertEqual(result["models"][0]["model"], self.model["model"])

    def test_registry_fallback_works_before_feed_is_published(self):
        def fetch(url):
            if url == catalog.FEED:
                raise HTTPError(url, 404, "", {}, None)
            return {"layers": [{"size": 3000000000}]}
        with patch.object(catalog, "_fetch", side_effect=fetch):
            result = catalog.catalog(self.root, refresh=True)
            self.assertEqual(result["source"], "registry")
            self.assertTrue(result["checked_at"])
