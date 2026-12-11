"""Exercise the real artifact-wait entrypoint against a mock GitHub CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which("jq"), "jq is installed on the Actions runner")
class ArtifactWaitTests(unittest.TestCase):
    def test_waits_for_exact_unexpired_upload_id(self):
        result = self.run_wait([
            {"artifacts": []},
            {"artifacts": [{"id": 41, "name": "github-pages", "expired": False}]},
            {"artifacts": [{"id": 42, "name": "github-pages", "expired": True}]},
            {"artifacts": [{"id": 42, "name": "github-pages", "expired": False}]},
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PAGES_ARTIFACT_READY id=42 attempt=4", result.stdout)

    def test_timeout_fails_closed(self):
        result = self.run_wait([{"artifacts": []}] * 8)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("NOT_READY id=42 attempt=8", result.stdout)
        self.assertNotIn("PAGES_ARTIFACT_READY", result.stdout)

    def run_wait(self, responses):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            for i, response in enumerate(responses):
                (path / f"{i+1}.json").write_text(json.dumps(response))
            for exe, body in {
                "sleep": "exit 0\n",
                "gh": (
                    '[[ "$*" == "api /repos/test/dashboard/actions/runs/1/artifacts?name=github-pages" ]] || exit 3\n'
                    'count=$(cat "$FIX/count" 2>/dev/null || echo 0)\n'
                    'count=$((count + 1))\n'
                    'echo "$count" > "$FIX/count"\n'
                    'cat "$FIX/$count.json"\n'
                ),
            }.items():
                file = path / exe
                file.write_text("#!/usr/bin/env bash\n" + body)
                file.chmod(0o755)
            return subprocess.run(
                ["bash", "ops/wait-pages-artifact.sh", "42"],
                env={**os.environ, "PATH": root + os.pathsep + os.environ["PATH"],
                     "FIX": root, "GITHUB_REPOSITORY": "test/dashboard", "GITHUB_RUN_ID": "1"},
                capture_output=True, text=True, check=False, timeout=10,
            )
