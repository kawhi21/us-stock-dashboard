#!/usr/bin/env bash
set -euo pipefail
artifact_id=${1:?missing upload artifact ID}
[[ "$artifact_id" =~ ^[0-9]+$ ]]
for attempt in {1..8}; do
  if gh api "/repos/${GITHUB_REPOSITORY:?}/actions/runs/${GITHUB_RUN_ID:?}/artifacts?name=github-pages" \
    | jq -e --arg id "$artifact_id" \
      '.artifacts | any(.name == "github-pages" and (.id|tostring) == $id and .expired == false)' >/dev/null; then
    echo "PAGES_ARTIFACT_READY id=$artifact_id attempt=$attempt"
    exit 0
  fi
  echo "PAGES_ARTIFACT_NOT_READY id=$artifact_id attempt=$attempt"
  if [[ "$attempt" -lt 8 ]]; then sleep 5; fi
done
echo '::error::Uploaded github-pages artifact did not become visible within 8 checks.'
exit 1
