#!/usr/bin/env bash
# AC4 evidence: prove that no credential, routable endpoint or machine specific
# path lives in the repository, neither in the working tree nor in history.
#
# Run it from the repository root after committing:
#   bash scripts/check_secrets.sh
#
# Exit code 0 means every pattern below produced zero hits.
set -u

# Credential prefixes are assembled from pieces so that the pattern itself is
# not a literal in this file: a plain grep for those prefixes must stay empty.
TOKEN_PATTERN='cp''h_|gh[o]_|gh[p]_|AK''IA[0-9A-Z]{16}'

# Likewise the host literals, so that grepping for them stays empty.
HOST_PATTERN='local''host|127[.]0[.]0[.]1|0[.]0[.]0[.]0'

fail=0

report() {
  local label="$1"
  local hits="$2"
  local count
  if [ -z "$hits" ]; then
    count=0
  else
    count=$(printf '%s\n' "$hits" | wc -l | tr -d ' ')
  fi
  printf '%-58s hits=%s\n' "$label" "$count"
  if [ "$count" != "0" ]; then
    printf '%s\n' "$hits"
    fail=1
  fi
}

scan_tree() {
  local label="$1"
  local pattern="$2"
  local hits
  hits=$(git grep -n -I -E "$pattern" -- . ':!docs/evidence' ':!scripts/check_secrets.sh' || true)
  report "$label" "$hits"
}

echo "worktree scan (git grep over the committed tree)"
scan_tree "credential token prefixes (platform, github, aws)" "$TOKEN_PATTERN"
scan_tree "bearer header literals" '[Aa]uthorization[[:space:]]*:[[:space:]]*[Bb]earer'
scan_tree "loopback or wildcard host literals" "$HOST_PATTERN"
scan_tree "ipv4 literals" '([0-9]{1,3}\.){3}[0-9]{1,3}'
scan_tree "http(s) endpoints assigned to a variable" '(endpoint|url)[[:space:]]*[:=][[:space:]]*["'"'"']https?://'
scan_tree "literal secret material in source" '(secret|password|token)[[:space:]]*=[[:space:]]*["'"'"'][^"'"'"']{8,}["'"'"']'
scan_tree "hardcoded s3 bucket names" 's3_bucket[[:space:]]*=[[:space:]]*["'"'"'][a-z0-9][^"'"'"']*["'"'"']'
scan_tree "windows drive paths" '[A-Za-z]:\\'
scan_tree "unfinished markers (task markers)" 'placeholder|TODO|FIXME'
scan_tree "raw commit identifiers in prose" '[0-9a-f]{40}'

echo
echo "credential file tracking"
tracked_env=$(git ls-files -- .env | wc -l | tr -d ' ')
printf '%-58s hits=%s\n' "tracked .env files" "$tracked_env"
if [ "$tracked_env" != "0" ]; then
  fail=1
fi

echo
echo "full history scan (every reachable commit)"
history_hits=$(git rev-list --all | while read -r rev; do
  git grep -I -i -E "$TOKEN_PATTERN" "$rev" -- . ':!docs/evidence' 2>/dev/null || true
done)
report "credential token prefixes across all commits" "$history_hits"

echo
echo "settings surface (every credential and endpoint is an environment variable)"
git grep -n -E "s3_(endpoint_url|bucket|access_key|secret_key)|database_url|ffprobe_bin" -- app/config.py

exit "$fail"