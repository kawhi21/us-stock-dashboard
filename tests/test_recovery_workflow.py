"""Exercise the actual inline workflow entry point, not just its planner."""
import json
import os
from pathlib import Path
import tempfile
import textwrap
import unittest
from unittest.mock import patch

import market_sessions as ms
from test_market_sessions import market, SESSION, CUTOFF


class RecoveryWorkflowTests(unittest.TestCase):
    def test_marker_push_partial_retries_complete_skips_and_wrong_day_skips(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/daily-sync.yml").read_text()
        script = textwrap.dedent(workflow.split("python3 - <<'PY'\n", 1)[1].split("\n          PY", 1)[0])
        partial = market()
        partial["coreCloseDates"]["nasdaq"] = None
        for ticker in ("tlt", "gld"):
            partial[ticker] = None
            partial["etfQuotes"][ticker].update(stale=True, tradeDate="2026-12-04")

        for requested, snapshot, expected in (
            (SESSION, partial, "true"),
            (SESSION, market(), "false"),
            ("2026-12-04", partial, "false"),
        ):
            with self.subTest(requested=requested, ready=ms.publication_is_complete(snapshot, SESSION, CUTOFF)):
                with tempfile.TemporaryDirectory() as directory:
                    old_cwd = os.getcwd()
                    try:
                        os.chdir(directory)
                        Path("market_data.json").write_text(json.dumps({"market": snapshot}))
                        out = Path(directory) / "output"
                        env = {
                            "EVENT_NAME": "push", "EVENT_BEFORE": "a" * 40, "GITHUB_SHA": "b" * 40,
                            "SCHEDULE_CRON": "", "RUN_ATTEMPT": "1", "GITHUB_OUTPUT": str(out),
                        }
                        with patch.dict(os.environ, env), \
                             patch.object(ms, "completed_session", return_value=(SESSION, CUTOFF)), \
                             patch.object(ms, "read_public_market", return_value=snapshot), \
                             patch("subprocess.check_output", side_effect=[
                                 ms.RECOVERY_MARKER + "\n", json.dumps({"session": requested})
                             ]):
                            exec(compile(script, "daily-sync-plan", "exec"), {})
                        result = dict(line.split("=", 1) for line in out.read_text().splitlines())
                        self.assertEqual(result["deploy"], expected)
                        self.assertEqual(result["sync"], expected)
                        self.assertEqual(result["notify"], "false")
                    finally:
                        os.chdir(old_cwd)
