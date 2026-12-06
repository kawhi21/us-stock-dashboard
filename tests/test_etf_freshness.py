import copy
from datetime import datetime
import unittest

from etf_freshness import dashboard_snapshot_matches, resolve_etf_quote, validate_etf_snapshot


INDEX_SESSION = "2026-12-04"
PRIOR_SESSION = "2026-12-03"
AFTER_CLOSE = datetime(2026, 12, 4, 16, 40)
BEFORE_CLOSE = datetime(2026, 12, 4, 15, 59)


def market_with(tlt, gld):
    return {
        "date": "fixed",
        "lastTradeDate": INDEX_SESSION,
        "etfQuotes": {"tlt": tlt, "gld": gld},
        "tlt": None if tlt["stale"] else tlt["close"],
        "gld": None if gld["stale"] else gld["close"],
    }


class FreshnessTests(unittest.TestCase):
    def quote(self, rows, *, fallback=None, confirmed=True, clock=AFTER_CLOSE):
        return resolve_etf_quote(rows, INDEX_SESSION, confirmed, fallback, clock)

    def test_december_4_index_with_december_3_etfs_and_missing_close(self):
        tlt = self.quote([(PRIOR_SESSION, 79.87), (INDEX_SESSION, float("nan"))])
        gld = self.quote([], fallback={"tradeDate": PRIOR_SESSION, "close": 342.82})
        self.assertEqual(tlt, {"close": 79.87, "tradeDate": PRIOR_SESSION, "stale": True,
                               "source": "yahoo_finance_daily_close"})
        self.assertEqual(gld, {"close": 342.82, "tradeDate": PRIOR_SESSION, "stale": True,
                               "source": "previous_snapshot"})
        snapshot = market_with(tlt, gld)
        self.assertIsNone(snapshot["tlt"])
        self.assertIsNone(snapshot["gld"])
        validate_etf_snapshot(snapshot)

    def test_fresh_and_stale_can_coexist(self):
        tlt = self.quote([(INDEX_SESSION, 80.51), (PRIOR_SESSION, 79.87)])
        gld = self.quote([(PRIOR_SESSION, 342.82)])
        snapshot = market_with(tlt, gld)
        validate_etf_snapshot(snapshot)
        self.assertEqual(snapshot["tlt"], 80.51)
        self.assertIsNone(snapshot["gld"])

    def test_same_day_intraday_and_future_bars_are_not_current_close(self):
        rows = [(INDEX_SESSION, 80.51), (PRIOR_SESSION, 79.87), ("2026-12-05", 99.0)]
        self.assertEqual(self.quote(rows, clock=BEFORE_CLOSE)["tradeDate"], PRIOR_SESSION)
        self.assertTrue(self.quote(rows, clock=BEFORE_CLOSE)["stale"])
        self.assertEqual(self.quote(rows)["tradeDate"], INDEX_SESSION)
        self.assertFalse(self.quote(rows)["stale"])

    def test_missing_index_and_same_session_cache_fail_closed(self):
        market = {"tradeDate": INDEX_SESSION, "close": 80.51}
        self.assertTrue(self.quote([(INDEX_SESSION, 80.51)], confirmed=False)["stale"])
        self.assertTrue(self.quote([], fallback=market)["stale"])
        for legacy in [79.87, {"close": 79.87}, None]:
            self.assertIsNone(self.quote([], fallback=legacy)["close"])

    def test_schema_rejects_undated_stale_top_level_and_mislabeled_fresh(self):
        prior = self.quote([(PRIOR_SESSION, 79.87)])
        fresh = self.quote([(INDEX_SESSION, 346.91)])
        for kind in ["undated", "exposed", "mislabeled"]:
            with self.subTest(kind=kind):
                snapshot = market_with(copy.deepcopy(prior), fresh)
                if kind == "undated":
                    del snapshot["etfQuotes"]["tlt"]["tradeDate"]
                else:
                    snapshot["tlt"] = 79.87
                    if kind == "mislabeled":
                        snapshot["etfQuotes"]["tlt"]["stale"] = False
                with self.assertRaises(ValueError):
                    validate_etf_snapshot(snapshot)

    def test_public_comparison_rejects_correct_snapshot_dates_with_wrong_etf(self):
        good = market_with(self.quote([(INDEX_SESSION, 80.51)]),
                           self.quote([(INDEX_SESSION, 346.91)]))
        self.assertTrue(dashboard_snapshot_matches(good, copy.deepcopy(good)))
        wrong_price = copy.deepcopy(good)
        wrong_price["gld"] = wrong_price["etfQuotes"]["gld"]["close"] = 342.82
        self.assertFalse(dashboard_snapshot_matches(good, wrong_price))
        wrong_metadata = copy.deepcopy(good)
        wrong_metadata["tlt"] = None
        wrong_metadata["etfQuotes"]["tlt"]["stale"] = True
        self.assertFalse(dashboard_snapshot_matches(good, wrong_metadata))


if __name__ == "__main__":
    unittest.main()
