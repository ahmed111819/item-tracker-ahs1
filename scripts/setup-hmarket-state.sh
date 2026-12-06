#!/usr/bin/env bash
set -euo pipefail

worktree="$RUNNER_TEMP/hmarket-data"
checkpoint="$RUNNER_TEMP/hmarket-checkpoint.sh"
if git ls-remote --exit-code --heads origin refs/heads/hmarket-state; then
  git fetch --no-tags origin refs/heads/hmarket-state
  git worktree add --detach "$worktree" FETCH_HEAD
else
  status=$?
  if [ "$status" -ne 2 ]; then exit "$status"; fi
  git worktree add --detach "$worktree" HEAD
  git -C "$worktree" switch --orphan hmarket-state
fi
cat > "$checkpoint" <<'SCRIPT'
set -euo pipefail
state="$1"
cd "$(dirname "$state")"
git add -- "$(basename "$state")"
if git diff --cached --quiet; then exit 0; fi
git -c user.name=github-actions -c user.email=41898282+github-actions[bot]@users.noreply.github.com commit --quiet -m "Save HungerStation prices and alert status"
git push --quiet origin HEAD:refs/heads/hmarket-state
SCRIPT
printf '%s\n' "HMARKET_STATE_PATH=$worktree/hmarket-state.json" "HMARKET_CHECKPOINT_SCRIPT=$checkpoint" >> "$GITHUB_ENV"
