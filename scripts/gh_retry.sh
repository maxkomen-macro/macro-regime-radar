# Sourced (". scripts/gh_retry.sh") by the workflow steps that read or write the
# data-latest release. Defines gh_retry, which runs its arguments as one command
# and retries a failure with backoff:
#
#   gh_retry gh release download data-latest --pattern macro_radar.db --dir data --clobber --repo "$DATA_RELEASE_REPO"
#
# Why: Refresh Data #2465 (2026-11-17) failed once on "release not found" from a
# release that existed; the next run passed. Every gh release call had a single
# attempt. Four attempts with 5, 10 and 20 s between them (35 s of waiting) fit
# inside the one- and two-minute steps that use it. Each call must be safe to
# repeat: downloads and uploads pass --clobber, and a view only reads.
#
# The last failure's exit code is returned, so `set -e` (the runner's default
# shell) still stops the step, and `if ! gh_retry ...` still sees the failure.
# GH_RETRY_ATTEMPTS and GH_RETRY_DELAY (first wait, seconds) exist for the tests;
# the workflows never set them. Prints only the subcommand, never the arguments.

gh_retry() {
  local attempts="${GH_RETRY_ATTEMPTS:-4}" delay="${GH_RETRY_DELAY:-5}" n=1 rc
  while :; do
    "$@" && return 0
    rc=$?
    if [ "$n" -ge "$attempts" ]; then
      echo "gh_retry: '$1 $2 $3' failed $n times (last exit $rc); giving up" >&2
      return "$rc"
    fi
    echo "gh_retry: '$1 $2 $3' failed (attempt $n of $attempts, exit $rc); retrying in ${delay}s" >&2
    sleep "$delay"
    n=$((n + 1))
    delay=$((delay * 2))
  done
}
