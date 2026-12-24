# Market data publication recovery

- The primary is **21:35 UTC Monday–Friday** and the retry is **22:18 UTC Monday–Friday** (05:35 and 06:18 the next day in UTC+8). Both are on GitHub Actions: the second can recover a single missed/delayed event, not a GitHub-wide scheduling or Pages outage.
- Both calculate the most recent completed NYSE session from the exchange calendar (including DST, holidays and shortened sessions). If Pages already has qualifying data for that session, a scheduled or manual run skips writes. The retry and a manual **Run workflow → main** do not fire market webhooks. A main code push with an older unqualified snapshot attempts the same no-webhook refresh before release.
- If Yahoo has no S&P 500 daily bar for the expected session, do not commit or deploy an older session as if it were current. When S&P 500 is current but another core series or ETF is behind, preserve its labeled date or unavailable status. A partial core input disables current action/alert display; a stale ETF is omitted as a decision price. No required same-session row is fabricated.
- To diagnose a missed run, open **Actions → Daily US Market Data Sync & Pages Deploy**. No run row means no observed execution, not that Yahoo failed. In a run with rows, check `EXPECTED_NYSE`, `SNAPSHOT_OK`, and `PUBLIC_PAGES_VERIFIED`. A green skipped deploy only means the preflight verified a complete public snapshot. Compare public `market_data.json` against the expected session, its component dates, and the next-session cutoff. The dashboard flags expiry even if the old public JSON remains available.
- GitHub's [scheduled workflow documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) notes runs can be delayed or dropped. Keep any independent external freshness check separate and alert-only.

## Independent recovery trigger

An off-GitHub scheduler checks the NYSE close, public Pages, and Actions.
Only if the current session is still missing and no recent run is active,
it may update just `ops/market-sync-recovery.json` on main to
`{"session":"YYYY-MM-DD"}`. Use the existing GitHub connector, the current
file SHA, and at most one write per NYSE session. Do not create the file at
runtime. Do not write on a failed public read or a closed exchange day.
No checkout credentials, price values, or URLs go in this file.

An exact marker-only push is not a normal deploy: Actions independently
checks the requested session against NYSE, skips already-current Pages,
and never sends a trading webhook. A complete snapshot already on main
is republished without fetching it again. A missing or partial snapshot
runs the existing producer and verification gates. A delayed marker for
another session is a no-op. To turn off off-GitHub recovery, pause its
scheduler; the normal cron and manual workflow dispatch remain available.
This arrangement bypasses the GitHub cron scheduler, not an outage of
GitHub's push, runners or Pages.

Before deployment, poll GitHub's run-artifact list for this run's exact
unexpired upload ID. If it never becomes visible, fail the run rather
than reporting publication. Verify the public JSON after every deploy.
