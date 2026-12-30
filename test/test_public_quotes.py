import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

path = Path(__file__).parents[1] / "plugins/ashare-live-quotes/skills/ashare-public-quotes/scripts/quote.py"
spec = importlib.util.spec_from_file_location("public_quotes", path)
q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(q)


def line(symbol="sh600519", size=35, **fields):
    row = [""] * size
    for i, v in {"1": "测试", "3": "10", "30": "20261214150000", **fields}.items():
        row[int(i)] = v
    return f'v_{symbol}="{"~".join(row)}";'.encode("gbk")


class PublicQuotesTests(unittest.TestCase):
    def test_short_valid_record_and_unasked_record(self):
        with patch.object(q, "get", return_value=line() + line("sz000001")):
            out = q.quotes(["sh600519"])
        row = out["sh600519"]
        self.assertEqual(list(out), ["sh600519"])
        self.assertEqual(row["price"], 10)
        self.assertIsNone(row["amount_yuan"])
        self.assertIsNone(row["vol_shares"])
        self.assertIsNone(row["volume_ratio"])
        self.assertEqual(row["source_timestamp"], "2026-12-14T15:00:00+08:00")

    def test_true_zero_and_nonfinite(self):
        with patch.object(q, "get", return_value=line(size=52, **{"6": "0", "37": "nan"})):
            row = q.quotes(["sh600519"])["sh600519"]
        self.assertEqual(row["vol_shares"], 0)
        self.assertIsNone(row["amount_yuan"])

    def test_blank_zero_or_nonfinite_prices_do_not_count_as_returned(self):
        for price in ("", "0", "nan"):
            with patch.object(q, "get", return_value=line(**{"3": price})):
                self.assertEqual(q.quotes(["sh600519"]), {})

    def test_clock_normalization(self):
        fetched = q.datetime(2026, 12, 14, 15, 1, tzinfo=q.CN)
        self.assertEqual(q.evidence("20261214150000", True, fetched)["source_age_seconds"], 60)
        self.assertEqual(q.evidence("20261214150000", True, fetched)["freshness"], "recent_unverified")
        for invalid in ["20261214150200", "20260230150100", "15:00:00"]:
            self.assertEqual(q.evidence(invalid, True, fetched)["freshness"], "unknown")
        self.assertIsNone(q.evidence("20261214150000", False, fetched)["source_timestamp"])

    def test_raw_fallback_labeled_and_nulls_kept(self):
        rows = [["2026-12-14", 10, 11, 11, 9, None]]
        body = json.dumps({"data": {"sh600519": {"day": rows}}}).encode()
        with patch.object(q, "get", return_value=body):
            result = q.kline("sh600519")
        self.assertEqual(result[0]["adjustment"], "none")
        self.assertIsNone(result[0]["vol_shares"])

    def test_minute_no_fabricated_volume_or_average(self):
        points = ["0930 10 12", "0931 10 18 18000", "0932 10 1", "0933 10 5"]
        body = json.dumps({"data": {"sh600519": {"data": {"data": points}}}}).encode()
        with patch.object(q, "get", return_value=body):
            result = q.minute("sh600519")
        self.assertEqual([r["vol"] for r in result], [None, 600, None, 400])
        self.assertEqual([r["avg"] for r in result], [None, 10, None, None])

    def test_partial_quote_exit_and_machine_output(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(q, "get", return_value=line()), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = q.main(["quote", "600519", "000001", "--json"])
        self.assertEqual(rc, 2)
        self.assertEqual(list(json.loads(out.getvalue())), ["sh600519"])
        self.assertIn("sz000001", err.getvalue())

    def test_rejects_unknown_code_and_unsupported_bse_flow_before_request(self):
        with patch.object(q, "get") as get, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(q.main(["quote", "fake"]), 1)
            self.assertEqual(q.code_of("920001"), "bj920001")
            self.assertEqual(q.main(["flow", "920001"]), 1)
            get.assert_not_called()



class RawDaily(unittest.TestCase):
    def test_raw(self):
        raw={"data":{"sz002119":{"day":[["2020-01-02","1","1.1","1.2","0.9","77"]]}}}
        with patch.object(q,'get',return_value=json.dumps(raw)):
            a=q.screen_bars('sz002119')
            self.assertEqual(a['bars'][0]['volume_shares'],7700)
            self.assertEqual(a['adjustment'],'none')
            self.assertEqual(a['calendar_basis'],'downstream')
    def test_refuse_adjusted(self):
        raw={"data":{"sz002119":{"qfqday":[]}}}
        with patch.object(q,'get',return_value=json.dumps(raw)):
            self.assertRaises(KeyError,q.screen_bars,'sz002119')
        self.assertRaises(ValueError,q.screen_bars,'sh000300')
        self.assertRaises(ValueError,q.screen_bars,'sz002119',1)
if __name__ == "__main__":
    unittest.main()
