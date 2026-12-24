import copy
from datetime import datetime
import unittest

from market_publication import publication_matches
from market_sessions import (
    completed_session, plan_publication, publication_is_complete,
    RECOVERY_MARKER, recovery_marker_session, require_expected_session,
)


def utc(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


SESSION = "2026-12-07"
CUTOFF = "2026-12-08T21:00:00Z"
NOW = utc("2026-12-07T21:35:00Z")
PRIMARY = "35 21 * * 1-5"
BACKSTOP = "18 22 * * 1-5"


def market(day=SESSION):
    return {
        "date": "fixed",
        "lastTradeDate": day,
        "indexCloseVerified": True,
        "freshUntil": CUTOFF,
        "coreCloseDates": dict.fromkeys(("sp500", "nasdaq", "vix"), day),
        "sp500": 7300,
        "nasdaq": 26800,
        "vix": 21,
        "tlt": 80.51,
        "gld": 346.91,
        "etfQuotes": {
            key: {"close": px, "tradeDate": day, "stale": False, "source": "yahoo_finance_daily_close"}
            for key, px in (("tlt", 80.51), ("gld", 346.91))
        },
    }


class CompletedSessionTests(unittest.TestCase):
    def test_monday_switches_only_when_normal_session_closes(self):
        self.assertEqual(completed_session(utc("2026-12-07T20:59:00Z")),
                         ("2026-12-04", "2026-12-07T21:00:00Z"))
        self.assertEqual(completed_session(utc("2026-12-07T21:35:00Z")), (SESSION, CUTOFF))

    def test_weekend_and_thanksgiving_early_close(self):
        self.assertEqual(completed_session(utc("2026-12-06T12:00:00Z"))[0], "2026-12-04")
        self.assertEqual(completed_session(utc("2026-11-26T23:00:00Z")),
                         ("2026-11-25", "2026-11-27T18:00:00Z"))
        self.assertEqual(completed_session(utc("2026-11-27T18:01:00Z")),
                         ("2026-11-27", "2026-11-30T21:00:00Z"))

    def test_dst_uses_summer_2000_utc_close(self):
        self.assertEqual(completed_session(utc("2026-07-06T20:01:00Z")),
                         ("2026-07-06", "2026-07-07T20:00:00Z"))
        with self.assertRaises(ValueError):
            completed_session(datetime(2026, 7, 6, 20, 1))


class PublicationGuardTests(unittest.TestCase):
    def test_monday_missing_or_friday_data_cannot_pass(self):
        for data in [market("2026-12-04"), {**market(), "indexCloseVerified": False}]:
            with self.assertRaises(ValueError):
                require_expected_session(data, SESSION, CUTOFF)
            self.assertFalse(publication_is_complete(data, SESSION, CUTOFF))

    def test_partial_is_publishable_with_explicit_dates_but_gets_one_retry(self):
        partial = market()
        partial["coreCloseDates"]["vix"] = "2026-12-04"
        partial["gld"] = None
        partial["etfQuotes"]["gld"].update(stale=True, tradeDate="2026-12-04")
        require_expected_session(partial, SESSION, CUTOFF)
        self.assertFalse(publication_is_complete(partial, SESSION, CUTOFF))

    def test_cutoff_and_readback_core_payload_must_match(self):
        data = market()
        self.assertTrue(publication_is_complete(data, SESSION, CUTOFF))
        self.assertTrue(publication_matches(data, copy.deepcopy(data)))
        for edit in [{"freshUntil": "2026-12-09T21:00:00Z"}, {"sp500": 7000}]:
            self.assertFalse(publication_matches(data, {**data, **edit}))


class RecoveryPlanTests(unittest.TestCase):
    def plan(self, event, cron, local, pages):
        return plan_publication(event, cron, NOW, local, pages, SESSION, CUTOFF)

    def test_missing_primary_stale_pages_then_retry_then_skip(self):
        previous = market("2026-12-04")
        self.assertEqual(self.plan("schedule", PRIMARY, previous, previous), (True, True, True))
        self.assertEqual(self.plan("schedule", BACKSTOP, previous, previous), (True, True, False))
        self.assertEqual(self.plan("schedule", BACKSTOP, market(), market()), (False, False, False))
        self.assertEqual(self.plan("schedule", PRIMARY, market(), market()), (False, False, False))

    def test_retries_never_duplicate_a_webhook(self):
        previous = market("2026-12-04")
        self.assertEqual(self.plan("schedule", PRIMARY, market(), previous), (True, False, False))
        self.assertEqual(self.plan("workflow_dispatch", "", previous, previous), (True, True, False))

    def test_external_recovery_is_session_bound_and_does_not_duplicate(self):
        previous = market("2026-12-04")
        def plan(requested, local, published):
            return plan_publication("external_recovery", "", NOW, local, published,
                                    SESSION, CUTOFF, requested_session=requested)
        self.assertEqual(plan(SESSION, previous, previous), (True, True, False))
        self.assertEqual(plan(SESSION, market(), previous), (True, False, False))
        self.assertEqual(plan(SESSION, market(), market()), (False, False, False))
        for date in ("2026-12-04", "2026-12-08", None):
            self.assertEqual(plan(date, previous, previous), (False, False, False))

    def test_only_single_marker_path_can_request_recovery(self):
        marker = '{"session": "2026-12-07"}'
        self.assertEqual(recovery_marker_session([RECOVERY_MARKER], marker), SESSION)
        self.assertIsNone(recovery_marker_session([RECOVERY_MARKER, "index.html"], marker))
        for bad in ('{"session": null}', '{"session": "2026-02-30"}', '{"session":"2026-12-07","x":1}'):
            with self.assertRaises(ValueError):
                recovery_marker_session([RECOVERY_MARKER], bad)

    def test_regular_recovery_republishes_complete_saved_snapshot(self):
        previous = market("2026-12-04")
        partial = market()
        partial["coreCloseDates"]["vix"] = "2026-12-04"
        self.assertEqual(self.plan("schedule", BACKSTOP, market(), previous), (True, False, False))
        self.assertEqual(self.plan("schedule", BACKSTOP, partial, previous), (True, True, False))

    def test_main_push_without_qualifying_snapshot_repairs_before_release(self):
        previous = market("2026-12-04")
        self.assertEqual(self.plan("push", "", previous, {}), (True, True, False))
        self.assertEqual(self.plan("push", "", market(), {}), (True, False, False))


if __name__ == "__main__":
    unittest.main()
