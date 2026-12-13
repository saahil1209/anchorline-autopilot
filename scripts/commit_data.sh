#!/usr/bin/env bash
# Commit data/ back to the branch after a run, retrying if the push races another one.
# usage: scripts/commit_data.sh <label> [branch]
set -u
label="${1:-run}"
branch="${2:-$(git rev-parse --abbrev-ref HEAD)}"
git add data
if git diff --cached --quiet; then exit 0; fi
git -c user.name="autopilot" -c user.email="autopilot@users.noreply.github.com" commit -q -m "data: ${label}"
for attempt in 1 2 3 4 5; do
  if git -c user.name="autopilot" -c user.email="autopilot@users.noreply.github.com" pull -q --rebase origin "$branch" \
     && git push -q origin "HEAD:$branch"; then
    exit 0
  fi
  git rebase --abort >/dev/null 2>&1 || true
  sleep "${COMMIT_RETRY_SLEEP:-$((attempt * 4))}"
done
echo "could not push data/ after 5 attempts" >&2
exit 1
