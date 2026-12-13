#!/usr/bin/env bash
# Commit tonight's data on top of the latest main. Only the files this run changed are taken from the
# run; everything else (code pushed during the run, other jobs' data) stays as it is on main. A plain
# rebase stops on a file one side deleted and the other changed, which lost a whole night's update.
# Usage: commit-data.sh "<message>" <path>...   (TARGET_BRANCH=<branch> to commit somewhere other than main)
set -euo pipefail
msg="$1"; shift
branch="${TARGET_BRANCH:-main}"
git config user.name "ai-policy-tracker-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
base=$(git rev-parse HEAD)
git add -A -- "$@"
if git diff --cached --quiet; then echo "No data changes."; exit 0; fi
git commit -q -m "$msg"
mine=$(git rev-parse HEAD)
for i in 1 2 3 4 5; do
  git fetch -q origin "$branch"
  git reset -q --hard FETCH_HEAD
  git diff --name-only -z --no-renames --diff-filter=d "$base" "$mine" | xargs -0 -r git checkout -q "$mine" --
  git diff --name-only -z --no-renames --diff-filter=D "$base" "$mine" | xargs -0 -r git rm -q --ignore-unmatch --
  git add -A -- "$@"
  if git diff --cached --quiet; then echo "$branch already has these changes."; exit 0; fi
  git commit -q -m "$msg"
  if git push -q origin "HEAD:$branch"; then echo "Pushed to $branch."; exit 0; fi
  sleep $((i * 10))
done
echo "Could not push after 5 attempts." >&2
exit 1
