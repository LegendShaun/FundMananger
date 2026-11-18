from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fund_catalog import Catalog, fetch_catalog, read_catalog

PAYLOAD = """var r = [
    ["000001","HXCZHH","华夏成长混合","混合型","HUAXIACHENGZHANGHUNHE"],
    ["000012","HXDZZ","华夏大盘债券","债券型","HUAXIADAPANZHAIQUAN"],
    ["010001","CHCZ","长河成长","股票型","CHANGHECHENGZHANG"],
    ["invalid","BAD","测试","其他","CESHI"]
];"""


class FundCatalogTests(unittest.TestCase):
    @patch("fund_catalog.download", return_value=PAYLOAD)
    def test_download_and_offline_cache(self, download):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            self.assertFalse(read_catalog(path)[1])
            catalog = fetch_catalog(path)
            self.assertEqual(set(catalog.entries), {"000001", "000012", "010001"})
            offline, fresh = read_catalog(path)
            self.assertTrue(fresh)
            self.assertEqual(offline.entries, catalog.entries)
            download.assert_called_once()

    @patch("fund_catalog.download", return_value=PAYLOAD)
    def test_suggest_by_code_name_and_pinyin(self, _):
        catalog = fetch_catalog(None)
        self.assertEqual([row.code for row in catalog.suggest("００００")], ["000001", "000012"])
        self.assertEqual(catalog.suggest("华夏成长")[0].code, "000001")
        self.assertEqual([row.code for row in catalog.suggest("成长")], ["010001", "000001"])
        self.assertEqual(catalog.suggest("hxc")[0].name, "华夏成长混合")
        self.assertEqual(len(catalog.suggest("huaxia", limit=1)), 1)
        self.assertFalse(catalog.suggest(""))

    @patch("fund_catalog.download", return_value="server temporarily unavailable")
    def test_bad_response_leaves_cache_intact(self, _):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_text('[["000001","A","Fund","Mixed","FUND"]]', encoding="utf-8")
            with self.assertRaises(ValueError):
                fetch_catalog(path)
            self.assertEqual(read_catalog(path)[0].entries["000001"].name, "Fund")
