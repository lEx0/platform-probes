#!/usr/bin/env bash
# Prepares this test repository for the checks in probes/. Needs gh signed in as the repository admin.
# Usage: setup.sh [APP_ID path/to/private-key.pem]
# Undo: delete the base-* branches and the probe-* rulesets, and switch the Actions approval setting off.
set -euo pipefail
R=lEx0/platform-probes
api() { local path=$1; shift; gh api "repos/$R/$path" "$@"; }

# Base branches: main plus one long file, so a pull request can change its middle only.
head=$(api git/ref/heads/main --jq .object.sha)
if ! api git/ref/heads/base-status >/dev/null 2>&1; then
  tree=$(api git/trees -f base_tree="$head" -f 'tree[][path]=fixture/long.txt' -f 'tree[][mode]=100644' \
    -f 'tree[][type]=blob' -f "tree[][content]=$(seq -f 'line %g' 1 200)" --jq .sha)
  commit=$(api git/commits -f message='Add long fixture' -f tree="$tree" -f "parents[]=$head" --jq .sha)
  for b in status approve classic threads; do
    api git/refs -f ref="refs/heads/base-$b" -f sha="$commit" --silent
  done
fi

ruleset() { # branch, rule as JSON
  api rulesets --jq '.[].name' | grep -x "probe-$1" >/dev/null && return
  printf '{"name":"probe-%s","target":"branch","enforcement":"active","conditions":{"ref_name":{"include":["refs/heads/base-%s"],"exclude":[]}},"rules":[%s]}' "$1" "$1" "$2" |
    api rulesets --input - --silent
}
pr_rule() { # approvals, threads must be resolved
  printf '{"type":"pull_request","parameters":{"required_approving_review_count":%s,"dismiss_stale_reviews_on_push":false,"require_code_owner_review":false,"require_last_push_approval":false,"required_review_thread_resolution":%s}}' "$1" "$2"
}
# 15368 is the App behind GitHub Actions job tokens.
ruleset status '{"type":"required_status_checks","parameters":{"strict_required_status_checks_policy":false,"required_status_checks":[{"context":"probe-gate","integration_id":15368}]}}'
ruleset approve "$(pr_rule 1 false)"
ruleset threads "$(pr_rule 0 true)"
echo '{"required_status_checks":null,"enforce_admins":true,"required_pull_request_reviews":{"required_approving_review_count":1},"restrictions":null}' |
  api branches/base-classic/protection -X PUT --input - --silent

# Lets job tokens approve pull requests in this repository.
api actions/permissions/workflow -X PUT -f default_workflow_permissions=read -F can_approve_pull_request_reviews=true

if [ $# -eq 2 ]; then
  gh secret set PROBE_APP_KEY -R "$R" <"$2"
  gh variable set PROBE_APP_ID -R "$R" --body "$1"
fi
echo "Done."
