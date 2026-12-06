"""Closing-date and publication checks for the dashboard's U.S. Treasury and gold ETFs."""

from datetime import date, time
import math

ETF_KEYS = ("tlt", "gld")
FRESH_SOURCES = {"yahoo_finance_daily_close", "verified_backfill"}


def date_or_none(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.isoformat() == value else None


def valid_price(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def resolve_etf_quote(rows, session, session_confirmed, previous, as_of_eastern):
    """Keep observations separate from prices usable for this session.

    A same-date daily feed bar may be provisional before 16:00 Eastern; waiting
    until 16:00 on early-close days is intentional. A failed index fetch or
    reused ETF value cannot establish freshness for a new snapshot.
    """
    target = date_or_none(session)
    today = as_of_eastern.date().isoformat()
    before_close = as_of_eastern.time() < time(16)
    eligible = [
        (day, price) for day, price in rows
        if date_or_none(day) and valid_price(price)
        and (target is None or day <= target)
        and (day < today or (day == today and not before_close))
    ]
    if eligible:
        observed, raw = max(eligible, key=lambda entry: entry[0])
        stale = not (session_confirmed and observed == target)
        return {
            "close": round(raw, 2), "tradeDate": observed, "stale": stale,
            "source": "yahoo_finance_daily_close",
        }
    if isinstance(previous, dict):
        observed = date_or_none(previous.get("tradeDate"))
        raw = previous.get("close")
        if (
            observed and valid_price(raw)
            and (target is None or observed <= target)
            and (observed < today or (observed == today and not before_close))
        ):
            return {
                "close": round(raw, 2), "tradeDate": observed, "stale": True,
                "source": "previous_snapshot",
            }
    # Legacy top-level ETF numbers have no usable per-symbol date.
    return {"close": None, "tradeDate": None, "stale": True, "source": "unavailable"}


def validate_etf_snapshot(market):
    """Block publish if a stale/unknown ETF can masquerade as a current price."""
    session = date_or_none(market.get("lastTradeDate"))
    quotes = market.get("etfQuotes")
    if not session or not isinstance(quotes, dict):
        raise ValueError("Missing valid market date or ETF quotes")
    for key in ETF_KEYS:
        item = quotes.get(key)
        if not isinstance(item, dict) or type(item.get("stale")) is not bool:
            raise ValueError(f"Missing ETF freshness metadata for {key}")
        close, observed = item.get("close"), item.get("tradeDate")
        if key not in market or "close" not in item or "tradeDate" not in item:
            raise ValueError(f"Missing ETF price or observation date for {key}")
        if close is None:
            if observed is not None or not item["stale"]:
                raise ValueError(f"Missing price cannot be fresh or dated: {key}")
        elif not valid_price(close) or not date_or_none(observed) or observed > session:
            raise ValueError(f"Invalid ETF observation: {key}")
        if item["stale"]:
            if market[key] is not None:
                raise ValueError(f"Stale ETF is exposed as a decision price: {key}")
        elif observed != session or item.get("source") not in FRESH_SOURCES or (
            not valid_price(market[key]) or market[key] != close
        ):
            raise ValueError(f"ETF marked fresh without a matching daily close: {key}")


def dashboard_snapshot_matches(local, remote):
    """Compare the deployed ETF data as well as the two snapshot timestamps."""
    validate_etf_snapshot(local)
    validate_etf_snapshot(remote)
    return all(
        local.get(key) == remote.get(key)
        for key in ("date", "lastTradeDate", "etfQuotes", *ETF_KEYS)
    )
