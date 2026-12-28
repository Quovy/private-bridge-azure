#!/usr/bin/env bash
# Approve an open PR as quovy-bot when UMBRELLA_CHECKS are green and reviews are clean; never merges.
# Reviewer bots (REVIEWER_CHECKS, REVIEWER_LOGINS) fail closed as a have-run gate with no deadline; set empty to bypass.
set -euo pipefail

BOT_LOGIN="${BOT_LOGIN:-quovy-bot[bot]}"
THIS_WORKFLOW_NAME="${THIS_WORKFLOW_NAME:-Bot Approve}"
THIS_JOB_NAME="${THIS_JOB_NAME:-Bot Approve}"
UMBRELLA_CHECKS="${UMBRELLA_CHECKS:-Required CI Checks,Required PR Checks}"
# See the stall caveat above before adding a name here: every entry is a
# hard, unbounded block on approval.
REVIEWER_CHECKS="${REVIEWER_CHECKS-Cursor Bugbot}"
REVIEWER_LOGINS="${REVIEWER_LOGINS-devin-ai-integration}"
DEFAULT_BRANCH="${DEFAULT_BRANCH:-main}"

# GitHub's GraphQL user payload identifies App authors inconsistently: the
# review API commonly returns the `[bot]` suffix while GraphQL may omit it.
normalize_login() {
  local login="${1:-}"
  printf '%s' "${login%\[bot\]}"
}

bot_login_matches() {
  [[ "$(normalize_login "${1:-}")" == "$(normalize_login "$BOT_LOGIN")" ]]
}

if [[ -n "${GITHUB_REPOSITORY:-}" && -z "${GH_REPO:-}" ]]; then
  export GH_REPO="$GITHUB_REPOSITORY"
fi
GH_READ_TOKEN="${GH_READ_TOKEN:-${GH_TOKEN:-}}"

APPROVE_BODY="All checks passed and no unresolved review threads."
DISMISS_BODY="Checks are no longer green, or a review thread is unresolved. Re-approves automatically when both are clear."

usage() {
  echo "Usage: $0 --pr <n> | --sha <sha> | --all | --decide [flags]" >&2
  echo "Resolve: pass exactly one of --pr, --sha, --all, or --decide." >&2
  exit 2
}

# Exclude self checks so this workflow never waits on itself; unknown
# conclusions fail closed so new GitHub states are never treated as green.
classify_checkrun() {
  local name="${1:-}" workflow="${2:-}" status="${3:-}" conclusion="${4:-}"
  if [[ "$workflow" == "$THIS_WORKFLOW_NAME" || "$name" == "$THIS_JOB_NAME" ]]; then
    echo self
    return
  fi
  case "$status" in
    COMPLETED | '') ;;
    *)
      echo pending
      return
      ;;
  esac
  case "$conclusion" in
    SUCCESS | NEUTRAL | SKIPPED) echo pass ;;
    FAILURE | TIMED_OUT | CANCELLED | STARTUP_FAILURE | ACTION_REQUIRED | STALE | ERROR) echo fail ;;
    '') echo pending ;;
    *) echo fail ;;
  esac
}

classify_status_context() {
  local context="${1:-}" state="${2:-}"
  if [[ "$context" == "$THIS_JOB_NAME" || "$context" == "$THIS_WORKFLOW_NAME" ]]; then
    echo self
    return
  fi
  case "$state" in
    SUCCESS) echo pass ;;
    PENDING | EXPECTED) echo pending ;;
    ERROR | FAILURE) echo fail ;;
    *) echo fail ;;
  esac
}

each_csv() {
  local raw="${1:-}" item
  while IFS= read -r item; do
    item="${item#"${item%%[![:space:]]*}"}"
    item="${item%"${item##*[![:space:]]}"}"
    [[ -n "$item" ]] && printf '%s\n' "$item"
  done < <(printf '%s\n' "$raw" | tr ',' '\n')
}

csv_has() {
  local name="$1" raw="${2:-}" item
  while IFS= read -r item; do
    [[ "$name" == "$item" ]] && return 0
  done < <(each_csv "$raw")
  return 1
}

# The ruleset requires the umbrellas, not every leaf job. A missing
# umbrella is pending (CI has not finished), not "vacuously green".
each_umbrella() { each_csv "$UMBRELLA_CHECKS"; }
is_umbrella() { csv_has "$1" "$UMBRELLA_CHECKS"; }

each_reviewer_check() { each_csv "$REVIEWER_CHECKS"; }
each_reviewer_login() { each_csv "$REVIEWER_LOGINS"; }

is_reviewer_check() { csv_has "$1" "$REVIEWER_CHECKS"; }

is_reviewer_login() {
  local login item
  login="$(normalize_login "${1:-}")"
  while IFS= read -r item; do
    [[ "$login" == "$(normalize_login "$item")" ]] && return 0
  done < <(each_reviewer_login)
  return 1
}

# Have-run, not pass/fail: completed reviews with findings block via threads,
# and SKIPPED/NEUTRAL must not block; only CANCELLED/STALE/'' stay pending.
classify_reviewer_checkrun() {
  local status="${1:-}" conclusion="${2:-}"
  case "$status" in
    COMPLETED | '') ;;
    *)
      echo pending
      return
      ;;
  esac
  case "$conclusion" in
    CANCELLED | STALE | '') echo pending ;;
    *) echo ran ;;
  esac
}

# Dependabot and other App-authored PRs are machine-generated churn the
# reviewer bots generally ignore; gating them would stall them forever.
is_bot_pr_author() {
  local author="${1:-}"
  [[ "$author" == *'[bot]' ]] || [[ "$author" == "dependabot" ]]
}

# Pending keeps an existing approval (re-runs should not flicker reviews),
# but blocks a new approval until CI finishes.
decide() {
  local state="$1" draft="$2" author="$3"
  local pending="$4" failing="$5" unresolved="$6" changes="$7"
  local bot_review="$8"

  if [[ "$state" != "OPEN" ]]; then
    echo skip_closed
    return
  fi
  if bot_login_matches "$author"; then
    echo skip_self
    return
  fi
  if [[ "$draft" == "true" ]]; then
    if [[ "$bot_review" == "APPROVED" ]]; then
      echo dismiss
    else
      echo skip_draft
    fi
    return
  fi
  if ((failing > 0 || unresolved > 0 || changes > 0)); then
    if [[ "$bot_review" == "APPROVED" ]]; then
      echo dismiss
    else
      echo skip_blocked
    fi
    return
  fi
  if ((pending > 0)); then
    echo wait
    return
  fi
  if [[ "$bot_review" == "APPROVED" ]]; then
    echo noop
    return
  fi
  echo approve
}

run_decide_cli() {
  local state="" draft="false" author=""
  local pending=0 failing=0 unresolved=0 changes=0 bot_review="none"
  shift || true
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --state)
        state="$2"
        shift 2
        ;;
      --draft)
        draft="$2"
        shift 2
        ;;
      --author)
        author="$2"
        shift 2
        ;;
      --pending)
        pending="$2"
        shift 2
        ;;
      --failing)
        failing="$2"
        shift 2
        ;;
      --unresolved)
        unresolved="$2"
        shift 2
        ;;
      --changes-requested)
        changes="$2"
        shift 2
        ;;
      --bot-review)
        bot_review="$2"
        shift 2
        ;;
      *)
        echo "Unknown --decide flag: $1" >&2
        echo "Resolve: use --state --draft --author --pending --failing --unresolved --changes-requested --bot-review." >&2
        exit 2
        ;;
    esac
  done
  decide "$state" "$draft" "$author" "$pending" "$failing" "$unresolved" "$changes" "$bot_review"
}

need_gh() {
  if [[ -z "${GH_TOKEN:-}" ]]; then
    echo "GH_TOKEN is not set. Resolve: mint a quovy-bot installation token (App ID 3567342) and export it." >&2
    exit 1
  fi
  if [[ -z "${GH_REPO:-}" ]]; then
    echo "GITHUB_REPOSITORY / GH_REPO is not set. Resolve: export GITHUB_REPOSITORY=owner/repo." >&2
    exit 1
  fi
  if ! command -v gh >/dev/null || ! command -v jq >/dev/null; then
    echo "gh and jq are required. Resolve: install GitHub CLI and jq on the runner." >&2
    exit 1
  fi
}

_gql_pr() {
  local pr="$1"
  shift
  local owner="${GH_REPO%%/*}"
  local repo="${GH_REPO##*/}"
  # Paginate threads and checks independently so a second page of one does not
  # duplicate the other; GraphQL is single-quoted so bash expands nothing.
  # shellcheck disable=SC2016
  gh api graphql -f query='
    query($owner:String!, $name:String!, $number:Int!, $threadCursor:String, $checkCursor:String) {
      repository(owner:$owner, name:$name) {
        pullRequest(number:$number) {
          number
          url
          state
          isDraft
          author { login }
          latestOpinionatedReviews(first: 50) {
            nodes { databaseId state author { login } }
          }
          # Every review, not just the opinionated ones: the reviewer gate
          # asks "did this login review *this* commit", and a COMMENTED
          # review counts. commit.oid is the SHA the review was left on.
          reviews(last: 100) {
            nodes { author { login } commit { oid } }
          }
          reviewThreads(first: 100, after: $threadCursor) {
            pageInfo { hasNextPage endCursor }
            nodes { isResolved }
          }
          commits(last: 1) {
            nodes {
              commit {
                oid
                statusCheckRollup {
                  contexts(first: 100, after: $checkCursor) {
                    pageInfo { hasNextPage endCursor }
                    nodes {
                      __typename
                      # startedAt (not completedAt) orders re-runs: an
                      # in-progress re-run has no completedAt and would sort
                      # behind the stale run it supersedes. databaseId breaks
                      # same-second ties — it increases monotonically.
                      ... on CheckRun {
                        databaseId
                        name
                        status
                        conclusion
                        startedAt
                        checkSuite { workflowRun { workflow { name } } }
                      }
                      ... on StatusContext {
                        context
                        state
                        createdAt
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }' \
    -F owner="$owner" -F name="$repo" -F number="$pr" \
    "$@"
}

# Installation tokens often cannot read CheckRun nodes. Reads use
# GH_READ_TOKEN (github.token in CI); reviews still use GH_TOKEN.
gql_pr() {
  GH_TOKEN="$GH_READ_TOKEN" _gql_pr "$@"
}

# latestOpinionatedReviews (not latestReviews): a later comment must not
# hide an outstanding CHANGES_REQUESTED.
fetch_pr() {
  local pr="$1"
  local payload
  payload="$(gql_pr "$pr")"

  if ! echo "$payload" | jq -e '.data.repository.pullRequest != null' >/dev/null 2>&1; then
    echo "Could not load PR #${pr} from ${GH_REPO}." >&2
    echo "$payload" | jq -r '.errors[]?.message // "GraphQL returned no pullRequest."' >&2
    echo "Resolve: confirm the PR exists and quovy-bot has Pull requests: Read on this repository." >&2
    return 1
  fi

  local first="$payload"
  local meta reviews all_reviews threads checks
  meta="$(echo "$first" | jq '.data.repository.pullRequest | {number,url,state,isDraft,author,headOid: .commits.nodes[0].commit.oid}')"
  reviews="$(echo "$first" | jq '.data.repository.pullRequest.latestOpinionatedReviews.nodes')"
  all_reviews="$(echo "$first" | jq -c '.data.repository.pullRequest.reviews.nodes // []')"
  threads="$(echo "$first" | jq -c '.data.repository.pullRequest.reviewThreads.nodes // []')"
  checks="$(echo "$first" | jq -c '.data.repository.pullRequest.commits.nodes[0].commit.statusCheckRollup.contexts.nodes // []')"

  local cursor
  payload="$first"
  while [[ "$(echo "$payload" | jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.hasNextPage')" == "true" ]]; do
    cursor="$(echo "$payload" | jq -r '.data.repository.pullRequest.reviewThreads.pageInfo.endCursor')"
    payload="$(gql_pr "$pr" -F threadCursor="$cursor")"
    threads="$(
      jq -c -n --argjson acc "$threads" --argjson payload "$payload" \
        '$acc + ($payload.data.repository.pullRequest.reviewThreads.nodes // [])'
    )"
  done

  payload="$first"
  while [[ "$(echo "$payload" | jq -r '.data.repository.pullRequest.commits.nodes[0].commit.statusCheckRollup.contexts.pageInfo.hasNextPage // "false"')" == "true" ]]; do
    cursor="$(echo "$payload" | jq -r '.data.repository.pullRequest.commits.nodes[0].commit.statusCheckRollup.contexts.pageInfo.endCursor')"
    payload="$(gql_pr "$pr" -F checkCursor="$cursor")"
    checks="$(
      jq -c -n --argjson acc "$checks" --argjson payload "$payload" \
        '$acc + ($payload.data.repository.pullRequest.commits.nodes[0].commit.statusCheckRollup.contexts.nodes // [])'
    )"
  done

  jq -n --argjson meta "$meta" --argjson reviews "$reviews" \
    --argjson allReviews "$all_reviews" \
    --argjson threads "$threads" --argjson checks "$checks" \
    '$meta + {reviews:$reviews, allReviews:$allReviews, threads:$threads, checks:$checks}'
}

# GitHub keeps superseded check runs in the rollup; keep only the newest run
# per name so a re-run that turned green is not blocked by its stale FAILURE.
newest_per_name() {
  jq -c '
    [.[] | select(. != null)]
    | map(. + {
        _name: (.name // .context // ""),
        _at: (.startedAt // .createdAt // ""),
        _seq: (.databaseId // 0)
      })
    # databaseId first: it is monotonic and always present on a CheckRun,
    # whereas startedAt is null on a QUEUED/WAITING re-run and would then
    # coalesce to "" and sort BEFORE the stale run it supersedes — turning
    # a mid-rerun pending into a failing, which dismisses a live approval.
    # StatusContexts carry no databaseId, so they tie at 0 and fall through
    # to createdAt.
    | sort_by(._seq, ._at)
    | group_by(._name)
    | map(last)
    | .[]
  '
}

# Umbrellas absent from the rollup count as pending.
tally_checks() {
  local checks_json="$1"
  local pending=0 failing=0
  local check seen="|"
  while IFS= read -r check; do
    [[ -z "$check" ]] && continue
    local kind name workflow status conclusion context state verdict
    kind="$(echo "$check" | jq -r '.__typename')"
    if [[ "$kind" == "CheckRun" ]]; then
      name="$(echo "$check" | jq -r '.name // ""')"
      workflow="$(echo "$check" | jq -r '.checkSuite.workflowRun.workflow.name // ""')"
      status="$(echo "$check" | jq -r '.status // ""')"
      conclusion="$(echo "$check" | jq -r '.conclusion // ""')"
    else
      name="$(echo "$check" | jq -r '.context // ""')"
      workflow=""
      status="COMPLETED"
      conclusion=""
      context="$name"
      state="$(echo "$check" | jq -r '.state // ""')"
    fi
    is_umbrella "$name" || continue
    seen="${seen}${name}|"
    if [[ "$kind" == "CheckRun" ]]; then
      verdict="$(classify_checkrun "$name" "$workflow" "$status" "$conclusion")"
    else
      verdict="$(classify_status_context "$context" "$state")"
    fi
    case "$verdict" in
      pending) pending=$((pending + 1)) ;;
      fail) failing=$((failing + 1)) ;;
    esac
  done < <(printf '%s' "$checks_json" | newest_per_name)

  local umbrella
  while IFS= read -r umbrella; do
    [[ "$seen" == *"|${umbrella}|"* ]] && continue
    pending=$((pending + 1))
  done < <(each_umbrella)

  echo "pending=${pending} failing=${failing}"
}

# Deliberately skips newest_per_name: "bot looked at this SHA" is monotonic,
# so a later CANCELLED re-trigger must not flap an unbounded gate back to pending.
reviewer_checks_pending() {
  local checks_json="$1"
  local check seen="|"
  while IFS= read -r check; do
    [[ -z "$check" ]] && continue
    local name status conclusion
    [[ "$(echo "$check" | jq -r '.__typename')" == "CheckRun" ]] || continue
    name="$(echo "$check" | jq -r '.name // ""')"
    is_reviewer_check "$name" || continue
    status="$(echo "$check" | jq -r '.status // ""')"
    conclusion="$(echo "$check" | jq -r '.conclusion // ""')"
    if [[ "$(classify_reviewer_checkrun "$status" "$conclusion")" == "ran" ]]; then
      seen="${seen}${name}|"
    fi
  done < <(printf '%s' "$checks_json" | jq -c '.[]? | select(. != null)')

  local pending=0 name
  while IFS= read -r name; do
    [[ "$seen" == *"|${name}|"* ]] && continue
    pending=$((pending + 1))
  done < <(each_reviewer_check)
  echo "$pending"
}

# Only reviews on the exact head SHA count; earlier commits do not carry forward.
reviewer_logins_pending() {
  local reviews_json="$1" head="$2"
  local pending=0 login found
  while IFS= read -r login; do
    if [[ -z "$head" ]]; then
      pending=$((pending + 1))
      continue
    fi
    found="$(
      printf '%s' "$reviews_json" | jq --arg login "$(normalize_login "$login")" --arg head "$head" \
        '[.[]? | select((((.author.login // "") | rtrimstr("[bot]")) == $login) and ((.commit.oid // "") == $head))] | length'
    )"
    [[ "$found" == "0" ]] && pending=$((pending + 1))
  done < <(each_reviewer_login)
  echo "$pending"
}

tally_from_pr() {
  local pr_json="$1"
  local pending failing counts pending_kv failing_kv
  counts="$(tally_checks "$(echo "$pr_json" | jq -c '.checks // []')")"
  read -r pending_kv failing_kv <<<"$counts"
  pending="${pending_kv#pending=}"
  failing="${failing_kv#failing=}"

  # Reviewer gate folds in here so tally_checks() stays pure over the checks array.
  local author
  author="$(echo "$pr_json" | jq -r '.author.login // ""')"
  if ! is_bot_pr_author "$author"; then
    local reviewer_pending login_pending
    reviewer_pending="$(reviewer_checks_pending "$(echo "$pr_json" | jq -c '.checks // []')")"
    login_pending="$(reviewer_logins_pending \
      "$(echo "$pr_json" | jq -c '.allReviews // []')" \
      "$(echo "$pr_json" | jq -r '.headOid // ""')")"
    pending=$((pending + reviewer_pending + login_pending))
  fi

  local unresolved changes bot_review="none" bot_review_id=""
  unresolved="$(echo "$pr_json" | jq '[.threads[] | select(.isResolved|not)] | length')"
  local bot_login_base
  bot_login_base="$(normalize_login "$BOT_LOGIN")"
  changes="$(echo "$pr_json" | jq --arg bot "$bot_login_base" \
    '[.reviews[] | select(((.author.login // "") | rtrimstr("[bot]")) != $bot and .state == "CHANGES_REQUESTED")] | length')"

  local bot_node
  bot_node="$(echo "$pr_json" | jq -c --arg bot "$bot_login_base" \
    '[.reviews[] | select(((.author.login // "") | rtrimstr("[bot]")) == $bot)] | .[0] // null')"
  if [[ "$bot_node" != "null" ]]; then
    bot_review="$(echo "$bot_node" | jq -r '.state')"
    bot_review_id="$(echo "$bot_node" | jq -r '.databaseId')"
  fi

  jq -n \
    --argjson pending "$pending" \
    --argjson failing "$failing" \
    --argjson unresolved "$unresolved" \
    --argjson changes "$changes" \
    --arg bot_review "$bot_review" \
    --arg bot_review_id "$bot_review_id" \
    '{pending:$pending, failing:$failing, unresolved:$unresolved, changes:$changes, bot_review:$bot_review, bot_review_id:$bot_review_id}'
}

approve_pr() {
  local pr="$1"
  if ! gh pr review "$pr" --approve --body "$APPROVE_BODY"; then
    echo "Failed to approve PR #${pr} as ${BOT_LOGIN}." >&2
    echo "Resolve: grant quovy-bot (App ID 3567342) Pull requests: Read and write on ${GH_REPO} and confirm the app is installed." >&2
    return 1
  fi
}

dismiss_pr() {
  local pr="$1" review_id="$2"
  if [[ -z "$review_id" || "$review_id" == "null" ]]; then
    echo "PR #${pr}: wanted to dismiss but no quovy-bot review id was returned. Resolve: check that latestOpinionatedReviews includes the bot approval." >&2
    return 1
  fi
  if ! gh api --method PUT "repos/${GH_REPO}/pulls/${pr}/reviews/${review_id}/dismissals" \
    -f message="$DISMISS_BODY" \
    -f event=DISMISS >/dev/null; then
    echo "Failed to dismiss quovy-bot review ${review_id} on PR #${pr}." >&2
    echo "Resolve: grant quovy-bot Pull requests: Read and write on ${GH_REPO}." >&2
    return 1
  fi
}

evaluate_pr() {
  local pr="$1"
  local pr_json tally
  pr_json="$(fetch_pr "$pr")"
  echo "PR #${pr}: loaded $(echo "$pr_json" | jq '.checks | length') check-rollup node(s)"
  tally="$(tally_from_pr "$pr_json")"

  local state draft author
  state="$(echo "$pr_json" | jq -r '.state')"
  draft="$(echo "$pr_json" | jq -r '.isDraft | tostring')"
  author="$(echo "$pr_json" | jq -r '.author.login // ""')"

  local pending failing unresolved changes bot_review bot_review_id
  pending="$(echo "$tally" | jq -r '.pending')"
  failing="$(echo "$tally" | jq -r '.failing')"
  unresolved="$(echo "$tally" | jq -r '.unresolved')"
  changes="$(echo "$tally" | jq -r '.changes')"
  bot_review="$(echo "$tally" | jq -r '.bot_review')"
  bot_review_id="$(echo "$tally" | jq -r '.bot_review_id')"

  local action
  action="$(decide "$state" "$draft" "$author" "$pending" "$failing" "$unresolved" "$changes" "$bot_review")"

  local detail
  detail="pending=${pending} failing=${failing} unresolved=${unresolved} changes_requested=${changes} bot=${bot_review}"

  case "$action" in
    approve)
      approve_pr "$pr"
      echo "PR #${pr}: approved (${detail})"
      ;;
    dismiss)
      dismiss_pr "$pr" "$bot_review_id"
      echo "PR #${pr}: dismissed (${detail})"
      ;;
    wait)
      echo "PR #${pr}: wait (${detail})"
      ;;
    noop)
      echo "PR #${pr}: already approved (${detail})"
      ;;
    skip_closed | skip_self | skip_draft | skip_blocked)
      echo "PR #${pr}: ${action} (${detail})"
      ;;
    *)
      echo "PR #${pr}: unknown action '${action}'. Resolve: update decide() in scripts/ci/bot-approve.sh." >&2
      return 1
      ;;
  esac
}

prs_for_sha() {
  local sha="$1"
  gh api "repos/${GH_REPO}/commits/${sha}/pulls" --jq \
    '[.[] | select(.state == "open") | .number] | .[]'
}

evaluate_sha() {
  local sha="$1"
  local numbers
  numbers="$(prs_for_sha "$sha" || true)"
  if [[ -z "$numbers" ]]; then
    echo "No open PR for ${sha}; nothing to approve."
    return 0
  fi
  local n
  for n in $numbers; do
    evaluate_pr "$n"
  done
}

evaluate_all() {
  local numbers
  numbers="$(gh pr list --state open --base "$DEFAULT_BRANCH" --limit 100 --json number --jq '.[].number')"
  if [[ -z "$numbers" ]]; then
    echo "No open PRs against ${DEFAULT_BRANCH}."
    return 0
  fi
  local n failed=0
  for n in $numbers; do
    if ! evaluate_pr "$n"; then
      failed=1
    fi
  done
  return "$failed"
}

case "${1:-}" in
  --decide)
    run_decide_cli "$@"
    exit 0
    ;;
  --classify-checkrun)
    classify_checkrun "${2:-}" "${3:-}" "${4:-}" "${5:-}"
    exit 0
    ;;
  --classify-status)
    classify_status_context "${2:-}" "${3:-}"
    exit 0
    ;;
  --bot-login-matches)
    if bot_login_matches "${2:-}"; then
      echo yes
    else
      echo no
    fi
    exit 0
    ;;
  --is-umbrella)
    if is_umbrella "${2:-}"; then echo yes; else echo no; fi
    exit 0
    ;;
  --is-reviewer-check)
    if is_reviewer_check "${2:-}"; then echo yes; else echo no; fi
    exit 0
    ;;
  --is-reviewer-login)
    if is_reviewer_login "${2:-}"; then echo yes; else echo no; fi
    exit 0
    ;;
  --classify-reviewer-checkrun)
    classify_reviewer_checkrun "${2:-}" "${3:-}"
    exit 0
    ;;
  --is-bot-pr-author)
    if is_bot_pr_author "${2:-}"; then echo yes; else echo no; fi
    exit 0
    ;;
  --tally)
    tally_input="${2:-}"
    if [[ -z "$tally_input" ]]; then
      tally_input="$(cat)"
    fi
    if ! printf '%s' "$tally_input" | jq -e 'type == "array"' >/dev/null 2>&1; then
      echo "--tally needs a JSON array of statusCheckRollup context nodes, got: ${tally_input:-<empty>}" >&2
      echo "Resolve: pass the array as the argument after --tally, or pipe it on stdin." >&2
      exit 2
    fi
    tally_checks "$tally_input"
    exit 0
    ;;
  --tally-pr)
    tally_input="${2:-}"
    if [[ -z "$tally_input" ]]; then
      tally_input="$(cat)"
    fi
    if ! printf '%s' "$tally_input" | jq -e 'type == "object"' >/dev/null 2>&1; then
      echo "--tally-pr needs the fetch_pr JSON object (author, headOid, checks, allReviews, reviews, threads), got: ${tally_input:-<empty>}" >&2
      echo "Resolve: pass the object as the argument after --tally-pr, or pipe it on stdin." >&2
      exit 2
    fi
    tally_from_pr "$tally_input"
    exit 0
    ;;
esac

need_gh

mode=""
value=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --pr)
      mode="pr"
      value="$2"
      shift 2
      ;;
    --sha)
      mode="sha"
      value="$2"
      shift 2
      ;;
    --all)
      mode="all"
      shift
      ;;
    *) usage ;;
  esac
done

case "$mode" in
  pr) evaluate_pr "$value" ;;
  sha) evaluate_sha "$value" ;;
  all) evaluate_all ;;
  *) usage ;;
esac
