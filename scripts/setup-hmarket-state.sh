#!/usr/bin/env bash
set -euo pipefail

worktree="$RUNNER_TEMP/hmarket-data"
checkpoint="$RUNNER_TEMP/hmarket-checkpoint.sh"
if git ls-remote --exit-code --heads origin refs/heads/hmarket-state; then
  git fetch --no-tags origin refs/heads/hmarket-state
  git update-ref refs/remotes/origin/hmarket-state "$(git rev-parse FETCH_HEAD)"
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
save_state() {
  local diff_status=0 head remote
  git add -- "$(basename "$state")" || return
  git diff --cached --quiet || diff_status=$?
  if [ "$diff_status" -eq 1 ]; then
    git -c user.name=github-actions -c user.email=41898282+github-actions[bot]@users.noreply.github.com commit --quiet -m "Save HungerStation prices and alert status" || return
  elif [ "$diff_status" -ne 0 ]; then
    return "$diff_status"
  fi
  head="$(git rev-parse HEAD)" || return
  remote="$(git rev-parse --verify refs/remotes/origin/hmarket-state 2>/dev/null || true)"
  if [ "$head" = "$remote" ]; then return 0; fi
  git push --quiet origin HEAD:refs/heads/hmarket-state || return
  git update-ref refs/remotes/origin/hmarket-state "$head"
}
for attempt in 1 2 3 4; do
  if save_state; then exit 0; fi
  if [ "$attempt" -lt 4 ]; then
    echo "HungerStation state save failed (attempt $attempt/4); retrying."
    sleep "$((attempt * 2))"
  fi
done
exit 1
SCRIPT
printf '%s\n' "HMARKET_STATE_PATH=$worktree/hmarket-state.json" "HMARKET_CHECKPOINT_SCRIPT=$checkpoint" >> "$GITHUB_ENV"
