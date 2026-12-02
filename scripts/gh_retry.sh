# Sourced (". scripts/gh_retry.sh") by the workflow steps that read or write the
# data-latest release. Defines two functions.
#
# gh_retry runs its arguments as one command and retries a failure with backoff:
#
#   gh_retry gh release download data-latest --pattern macro_radar.db --dir data --clobber --repo "$DATA_RELEASE_REPO"
#
# gh_upload_retry does the same for an upload, which must have exactly this form:
#
#   gh_upload_retry gh release upload data-latest data/macro_radar.db --clobber --repo "$DATA_RELEASE_REPO"
#
# Why: Refresh Data #2465 (2026-11-17) failed once on "release not found" from a
# release that existed; the next run passed. Every gh release call had a single
# attempt. Four attempts with 5, 10 and 20 s between them (35 s of waiting).
# A view only reads and a download passes --clobber, so both are safe to repeat.
# An upload is not: --clobber deletes the asset before sending the file, and gh
# can report a failure for an upload GitHub accepted. Repeating it blindly could
# delete that good copy, and if the next attempt then failed the release would be
# left without the asset, so the next refresh could not read its previous
# database. So after a failed upload gh_upload_retry reads the release: when the
# asset is there, fully uploaded, with this file's SHA-256 digest, it stops with
# success; when the release cannot be read, it does not upload again until it can.
#
# The last failure's exit code is returned, so `set -e` (the runner's default
# shell) still stops the step, and `if ! gh_retry ...` still sees the failure.
# GH_RETRY_ATTEMPTS (default 4) may be lowered by a bounded best-effort step, so
# its retries fit inside its timeout; GH_RETRY_DELAY (first wait, seconds) exists
# for the tests. Prints only the subcommand and the asset name, never --repo.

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

_gh_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

gh_upload_retry() {
  if [ "$#" -ne 8 ] || [ "$1 $2 $3" != "gh release upload" ] || [ "$6" != "--clobber" ] || [ "$7" != "--repo" ]; then
    echo "gh_upload_retry: expects: gh release upload TAG FILE --clobber --repo REPO" >&2
    return 2
  fi
  local tag="$4" file="$5" repo="$8" name="${5##*/}"
  local attempts="${GH_RETRY_ATTEMPTS:-4}" delay="${GH_RETRY_DELAY:-5}" n=1 rc=1 upload=1 want got
  want="sha256:$(_gh_sha256 "$file")" || return 1
  while :; do
    if [ "$upload" = 1 ]; then
      gh release upload "$tag" "$file" --clobber --repo "$repo" && return 0
      rc=$?
    fi
    if got=$(gh api "repos/$repo/releases/tags/$tag" \
               --jq ".assets[] | select(.name == \"$name\" and .state == \"uploaded\") | .digest"); then
      if [ "$got" = "$want" ]; then
        echo "gh_upload_retry: $name is on the release with this file's digest; not uploading again" >&2
        return 0
      fi
      upload=1
    else
      upload=0  # cannot see the release: never delete an asset that may be the good copy
    fi
    if [ "$n" -ge "$attempts" ]; then
      echo "gh_upload_retry: upload of $name failed $n times (last exit $rc); giving up" >&2
      return "$rc"
    fi
    echo "gh_upload_retry: upload of $name not confirmed (attempt $n of $attempts); checking again in ${delay}s" >&2
    sleep "$delay"
    n=$((n + 1))
    delay=$((delay * 2))
  done
}
