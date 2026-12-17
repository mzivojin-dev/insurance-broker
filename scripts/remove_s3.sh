#!/usr/bin/env bash
# Delete S3 buckets and everything in them: every object version and delete marker,
# so it works on versioned buckets (like a Terraform state bucket) as well as plain ones.
#
# Usage:
#   scripts/remove_s3.sh BUCKET [BUCKET ...]      # asks you to type each bucket name to confirm
#   scripts/remove_s3.sh --prefix ai4all-prod-    # every bucket whose name starts with the prefix
#   scripts/remove_s3.sh --dry-run BUCKET         # show what would be deleted, delete nothing
#   scripts/remove_s3.sh --yes BUCKET             # no confirmation prompt
#
# Needs only the AWS CLI v2 (no jq). Uses the current AWS profile/credentials.
# Warning: deleting a Terraform state bucket loses the state; destroy the stack first.
# Buckets with Object Lock retention cannot be emptied until the retention expires.
set -euo pipefail

# Run aws, print its stdout without CRs (the Windows CLI prints CRLF), and on failure print
# the CLI's error and return non-zero. Callers must check the status: `set -e` does not
# apply inside remove_bucket because it is called as `remove_bucket ... || status=1`.
awsq() {
  local out err rc=0
  err=$(mktemp)
  out=$(aws "$@" 2>"$err") || rc=$?
  if ((rc)); then
    local msg; msg=$(tr -d '\r' <"$err")
    echo "aws $1 $2 failed (exit $rc): ${msg:-no error output}" >&2
    if [[ "$msg" == *"badly formed help string"* ]]; then
      echo "hint: this AWS CLI build is broken (Ubuntu-packaged aws on Python 3.14, e.g. in WSL)." >&2
      echo "      Run from Git Bash with the Windows CLI, or install AWS CLI v2 from aws.amazon.com/cli." >&2
    fi
  fi
  rm -f "$err"
  out=${out//$'\r'/}
  [[ -z "$out" ]] || printf '%s\n' "$out"
  return "$rc"
}

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

yes=false dry_run=false prefix="" buckets=()
while (($#)); do
  case "$1" in
    --yes|-y)    yes=true ;;
    --dry-run|-n) dry_run=true ;;
    --prefix)    prefix="${2:?--prefix needs a value}"; shift ;;
    -h|--help)   usage 0 ;;
    -*)          echo "unknown option: $1" >&2; usage 1 ;;
    *)           buckets+=("$1") ;;
  esac
  shift
done

if [[ -n "$prefix" ]]; then
  matched=$(awsq s3api list-buckets --output text \
    --query "Buckets[?starts_with(Name, '${prefix}')].Name") || exit 1
  # shellcheck disable=SC2206
  buckets+=($matched)
fi
((${#buckets[@]})) || { echo "no buckets given or matched" >&2; usage 1; }

# Up to 500 versions + 500 delete markers per page keeps each delete-objects call
# under the API limit of 1000 keys.
PAGE=500
OBJECTS_QUERY='{Objects: [not_null(Versions, `[]`)[].{Key: Key, VersionId: VersionId}, not_null(DeleteMarkers, `[]`)[].{Key: Key, VersionId: VersionId}][], Quiet: `true`}'
COUNT_QUERY='length([not_null(Versions, `[]`)[], not_null(DeleteMarkers, `[]`)[]][])'

remove_bucket() {
  local bucket="$1" region page count deleted=0 errors

  if ! aws s3api head-bucket --bucket "$bucket" >/dev/null 2>&1; then
    echo "skip  $bucket: not found or no access"
    return 0
  fi
  region=$(awsq s3api get-bucket-location --bucket "$bucket" --output text \
    --query LocationConstraint) || return 1
  [[ "$region" == "None" || -z "$region" ]] && region=us-east-1

  count=$(awsq s3api list-object-versions --bucket "$bucket" --region "$region" \
    --output text --query "$COUNT_QUERY") || return 1
  [[ "$count" =~ ^[0-9]+$ ]] || { echo "error $bucket: unexpected count '$count'" >&2; return 1; }
  echo "bucket $bucket ($region): $count object versions and delete markers"

  if $dry_run; then
    awsq s3api list-object-versions --bucket "$bucket" --region "$region" --max-items 20 \
      --output text --query 'not_null(Versions, `[]`)[].[Key, VersionId]' | sed 's/^/        /'
    ((count <= 20)) || echo "        ... and $((count - 20)) more"
    return 0
  fi

  if ! $yes; then
    read -r -p "Type the bucket name to delete it and everything in it: " answer
    [[ "$answer" == "$bucket" ]] || { echo "skip  $bucket: not confirmed"; return 0; }
  fi

  while :; do
    page=$(awsq s3api list-object-versions --bucket "$bucket" --region "$region" \
      --max-items "$PAGE" --output json --query "$OBJECTS_QUERY") || return 1
    [[ "$page" == *'"Key"'* ]] || break
    # Prints one line per key that failed; empty output means the whole page was deleted.
    errors=$(awsq s3api delete-objects --bucket "$bucket" --region "$region" --delete "$page" \
      --output text --query 'not_null(Errors, `[]`)[].[Key, Code, Message]') || return 1
    if [[ -n "$errors" ]]; then
      echo "error $bucket: some keys could not be deleted (Object Lock or permissions?):" >&2
      head -5 <<<"$errors" | sed 's/^/        /' >&2
      return 1
    fi
    deleted=$((deleted + $(grep -o '"Key"' <<<"$page" | wc -l)))
    echo "        deleted $deleted so far"
  done

  awsq s3api delete-bucket --bucket "$bucket" --region "$region" >/dev/null || return 1
  echo "done  $bucket: deleted $deleted versions/markers and the bucket"
}

failed=()
for b in "${buckets[@]}"; do
  remove_bucket "$b" || failed+=("$b")
done
if ((${#failed[@]})); then
  echo "FAILED: ${failed[*]} (bucket kept; see errors above)" >&2
  exit 1
fi
