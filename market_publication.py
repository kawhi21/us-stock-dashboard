"""Validate the exact file to publish, then compare the public readback."""

import argparse
import json
import os
import time

from etf_freshness import dashboard_snapshot_matches
from market_sessions import decisions_ready, read_public_market, require_expected_session


def validated_file(path, session, cutoff):
    with open(path, encoding="utf-8") as file:
        market = json.load(file)["market"]
    require_expected_session(market, session, cutoff)
    if not market.get("sp500", 0) > 0:
        raise ValueError("Invalid S&P 500 level")
    if not market["backtest"]["baseline"]["sp500"]["1y"]["wr"] > 0:
        raise ValueError("Missing baseline stats")
    return market


def publication_matches(local, remote):
    return dashboard_snapshot_matches(local, remote) and all(
        local.get(key) == remote.get(key)
        for key in (
            "indexCloseVerified", "freshUntil", "coreCloseDates", "sp500", "sp500_200ma",
            "nasdaq", "nasdaq_200ma", "vix", "vix_50ma",
        )
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("validate", "verify-pages"))
    args = parser.parse_args()
    session = os.environ["EXPECTED_US_SESSION"]
    cutoff = os.environ["NEXT_US_CLOSE_UTC"]
    local = validated_file("market_data.json", session, cutoff)
    print(f"SNAPSHOT_OK {session} decisions_ready={decisions_ready(local, session)}")
    if args.operation == "validate":
        return
    target = os.environ["PAGE_URL"].rstrip("/") + "/market_data.json"
    for attempt in range(1, 13):
        try:
            remote = read_public_market(target)
            require_expected_session(remote, session, cutoff)
            if publication_matches(local, remote):
                print(f"PUBLIC_PAGES_VERIFIED {session} {target}")
                return
            print(f"PUBLIC_PAGES_MISMATCH attempt={attempt}")
        except (ValueError, KeyError, OSError) as error:
            print(f"PUBLIC_PAGES_NOT_READY attempt={attempt} {type(error).__name__}: {error}")
        if attempt < 12:
            time.sleep(5)
    raise SystemExit("Public market_data.json verification failed after 12 attempts")


if __name__ == "__main__":
    main()
