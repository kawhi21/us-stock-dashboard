"""Independent exchange-session and Pages publication checks for the dashboard."""

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from etf_freshness import ETF_KEYS, date_or_none, validate_etf_snapshot

NY = ZoneInfo("America/New_York")
PUBLIC_MARKET_URL = "https://kawhi21.github.io/us-stock-dashboard/market_data.json"
CORE_KEYS = ("sp500", "nasdaq", "vix")
RECOVERY_MARKER = "ops/market-sync-recovery.json"


@lru_cache(maxsize=1)
def nyse_calendar():
    import pandas_market_calendars as market_calendars
    return market_calendars.get_calendar("NYSE")


def completed_session(now=None, calendar=None):
    """Return (latest completed NYSE session, next NYSE close UTC)."""
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("A timezone-aware clock is required")
    today = now.astimezone(NY).date()
    cal = calendar if calendar is not None else nyse_calendar()
    schedule = cal.schedule(
        start_date=today - timedelta(days=21),
        end_date=today + timedelta(days=21),
    )
    last, next_close = None, None
    for session, stamp in schedule["market_close"].items():
        close = stamp.to_pydatetime()
        if close <= now:
            last = session.strftime("%Y-%m-%d")
        elif next_close is None:
            next_close = close.astimezone(timezone.utc)
    if last is None or next_close is None:
        raise ValueError("Calendar does not bracket the latest and next NYSE sessions")
    return last, next_close.isoformat(timespec="seconds").replace("+00:00", "Z")


def valid_cutoff(cutoff):
    if not isinstance(cutoff, str) or not cutoff.endswith("Z"):
        return False
    try:
        parsed = datetime.fromisoformat(cutoff)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() == timedelta(0)


def require_expected_session(market, session, next_close_utc):
    """Reject wrong dates or a same-date index copied from a fallback."""
    validate_etf_snapshot(market)
    observed = market.get("lastTradeDate")
    if not date_or_none(session) or observed != session:
        raise ValueError(f"Expected completed NYSE session {session}; snapshot has {observed}")
    if market.get("indexCloseVerified") is not True:
        raise ValueError(f"S&P 500 lacks an actual closing bar for {session}")
    if not valid_cutoff(next_close_utc) or market.get("freshUntil") != next_close_utc:
        raise ValueError("Missing or invalid next NYSE close cutoff")
    dates = market.get("coreCloseDates")
    if not isinstance(dates, dict) or set(dates) != set(CORE_KEYS) or dates["sp500"] != session:
        raise ValueError("Missing or invalid core closing dates")
    for observation in dates.values():
        if observation is not None and (
            date_or_none(observation) is None or observation > session
        ):
            raise ValueError("Invalid core closing observation")


def decisions_ready(market, session):
    dates = market.get("coreCloseDates")
    return isinstance(dates, dict) and all(dates.get(key) == session for key in CORE_KEYS)


def publication_is_complete(market, session, next_close_utc):
    """A verified deployment can still be partial; only skip when fully caught up."""
    if not isinstance(market, dict):
        return False
    try:
        require_expected_session(market, session, next_close_utc)
    except (TypeError, ValueError):
        return False
    return decisions_ready(market, session) and all(
        market["etfQuotes"][key]["stale"] is False for key in ETF_KEYS
    )


def read_public_market(url=PUBLIC_MARKET_URL):
    # Both workflows using the same origin can fail together; this is readback,
    # not an independent monitor. Cache-busting makes a stale edge detectable.
    nonce = int(datetime.now(timezone.utc).timestamp() * 1000)
    req = Request(f"{url}?qa={nonce}", headers={"Cache-Control": "no-cache"})
    with urlopen(req, timeout=10) as response:
        market = json.load(response)["market"]
    if not isinstance(market, dict):
        raise ValueError("Pages did not return a market object")
    return market


def recovery_marker_session(changed, marker_text):
    """Recognize only marker-only pushes, and reject malformed marker writes."""
    if changed != [RECOVERY_MARKER]:
        return None
    data = json.loads(marker_text)
    if not isinstance(data, dict) or set(data) != {"session"} or not date_or_none(data["session"]):
        raise ValueError("Recovery marker must contain a valid ISO session date")
    return data["session"]


def plan_publication(event, cron, now, local, published, session, cutoff,
                     requested_session=None):
    """Plan a repeatable sync without sending an alert from recovery runs."""
    if event == "external_recovery" and requested_session != session:
        return False, False, False
    deploy = event == "push" or not publication_is_complete(published, session, cutoff)
    # A failed Pages deployment may already have saved a complete snapshot on main.
    # Republish it without depending on another provider fetch.
    sync = deploy and not publication_is_complete(local, session, cutoff)
    if event == "push":
        try:
            require_expected_session(local, session, cutoff)
        except (TypeError, ValueError):
            pass
        else:
            sync = False
    notify = (
        sync and event == "schedule" and cron == "35 21 * * 1-5"
        and session == now.astimezone(NY).date().isoformat()
        and local.get("lastTradeDate") != session and published.get("lastTradeDate") != session
    )
    return deploy, sync, notify
