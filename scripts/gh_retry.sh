# Sourced (". scripts/gh_retry.sh") by the workflow steps that read or write the
# data-latest release. Defines two functions.
#
# gh_retry runs its arguments as one command and retries a failure with backoff:
#
#   gh_retry gh release download data-latest --pattern macro_radar.db --dir data --clobber --repo "$DATA_RELEASE_REPO"
#
# gh_upload_retry publishes a file as a release asset, replacing the asset of the
# same name. The call must have exactly this form (--clobber says "replace"; gh is
# never given it):
#
#   gh_upload_retry gh release upload data-latest data/macro_radar.db --clobber --repo "$DATA_RELEASE_REPO"
#
# Why: Refresh Data #2465 (2026-11-17) failed once on "release not found" from a
# release that existed; the next run passed. Every gh release call had a single
# attempt. Four attempts with 5, 10 and 20 s between them (35 s of waiting).
# A view only reads and a download passes --clobber, so both are safe to repeat.
# An upload is not: gh's --clobber deletes the asset before sending the file, so
# a failed or cut-off upload left the release without the asset and the next
# refresh could not read its previous database (PR 77 retried without it; its
# first upload still deleted first). So the real name is never deleted or
# overwritten before its replacement is on the release and checked:
#   1. upload the file under a temporary name, <name>.upload-<id>-<k>, which no
#      reader looks for (each reads its asset by exact name);
#   2. read the release: the temporary asset must be fully uploaded with this
#      file's SHA-256 digest (otherwise it is left and the next try uses k+1);
#   3. rename the current asset to <name>.replaced-<id>;
#   4. rename the checked temporary asset to <name>;
#   5. success once the release lists <name> as that same asset (its id), fully
#      uploaded, with this digest (or none listed: the id was checked in step 2);
#      then the replaced copy and every leftover <name>.upload-* or
#      <name>.replaced-* asset are deleted (best effort).
# GitHub has no atomic replace and two assets of a release cannot share a name,
# so <name> is absent only between steps 3 and 4: two metadata calls, not an
# upload, and a failed or cut-off upload never touches <name>.
# Each step is taken from a fresh read of the release, never from gh's exit code,
# so a call GitHub applied but reported as failed is seen and not repeated.
# Failures (an upload, a read, a rename) wait 5, 10, 20 s and read again. A
# release that cannot be read gets no change. An asset under <name> other than
# the one moved aside (it appeared meanwhile) stops the swap and is left alone.
# On giving up with <name> absent and the replaced copy present, the replaced
# copy is renamed back, so the old asset is what readers find. On failure this
# call's temporary uploads are deleted (best effort) only while <name> is held,
# and the replaced copy is deleted only once <name> holds this file.
#
# gh_retry returns the last failure's exit code and gh_upload_retry returns 1 (2
# for a call in any other form), so `set -e` (the runner's default shell) still
# stops the step, and `if ! gh_retry ...` still sees the failure.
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

_gh_assets() {  # tag repo -> one "id<TAB>name<TAB>state<TAB>digest" line per asset; fails when unreadable
  gh api "repos/$2/releases/tags/$1" \
    --jq '.assets[] | [(.id | tostring), .name, (.state // "none"), (.digest // "none")] | join("\t")'
}

_gh_asset() {  # listing name -> that asset's line; fails when it is not listed
  awk -F'\t' -v n="$2" '$2 == n { print; found = 1 } END { exit !found }' <<<"$1"
}

_gh_rename() {  # repo asset-id new-name
  gh api -X PATCH "repos/$1/releases/assets/$2" -f name="$3" --silent
}

_gh_delete_named() {  # repo listing prefix: delete every listed asset whose name starts with prefix (best effort)
  local aid aname
  while IFS=$'\t' read -r aid aname _; do
    case "$aname" in
      "$3"*) gh api -X DELETE "repos/$1/releases/assets/$aid" --silent </dev/null \
               || echo "gh_upload_retry: could not delete the leftover $aname (harmless: no reader uses that name)" >&2 ;;
    esac
  done <<<"$2"
}

gh_upload_retry() {
  if [ "$#" -ne 8 ] || [ "$1 $2 $3" != "gh release upload" ] || [ "$6" != "--clobber" ] || [ "$7" != "--repo" ]; then
    echo "gh_upload_retry: expects: gh release upload TAG FILE --clobber --repo REPO" >&2
    return 2
  fi
  local tag="$4" file="$5" repo="$8" name="${5##*/}"
  local attempts="${GH_RETRY_ATTEMPTS:-4}" delay="${GH_RETRY_DELAY:-5}" n=1 rc=0 uploads=0 reads=0
  local id="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$$-$RANDOM" k=1
  local want stage tmp aside tid="" moved="" send=1 turns next list real ours line
  want="sha256:$(_gh_sha256 "$file")" || return 1
  stage=$(mktemp -d) || return 1
  tmp="$name.upload-$id-$k"
  aside="$name.replaced-$id"
  turns=$((attempts * 4 + 4))  # a hard stop: each turn either fails (counted) or moves one step on
  while [ "$turns" -gt 0 ]; do
    turns=$((turns - 1))
    if [ "$send" = 1 ]; then
      send=0
      uploads=$((uploads + 1))
      cp "$file" "$stage/$tmp" || { rm -rf "$stage"; return 1; }
      if ! gh release upload "$tag" "$stage/$tmp" --repo "$repo"; then rc=1; fi
      rm -f "$stage/$tmp"
    fi
    next=fail
    reads=$((reads + 1))
    if list=$(_gh_assets "$tag" "$repo"); then
      real=$(_gh_asset "$list" "$name" || true)
      if [ -z "$tid" ]; then
        if line=$(_gh_asset "$list" "$tmp"); then
          if [ "$(cut -f3,4 <<<"$line")" = "uploaded"$'\t'"$want" ]; then
            tid=$(cut -f1 <<<"$line")
          else  # unfinished or not this file: never used; the next upload takes a new name
            echo "gh_upload_retry: the upload of $name did not finish as this file ($(cut -f3,4 <<<"$line" | tr '\t' ' ')); sending it again" >&2
            k=$((k + 1)); tmp="$name.upload-$id-$k"; send=1; rc=1
          fi
        else
          send=1  # it did not land: send it again (under a name nothing else uses, so nothing is replaced)
        fi
      fi
      if [ -n "$tid" ]; then
        ours=$(awk -F'\t' -v i="$tid" '$1 == i { print $2 }' <<<"$list")
        if [ "$ours" = "$name" ]; then
          # the same asset id that was checked by digest before the rename; a rename keeps the bytes, so
          # a listing that drops the digest still names this file (any other digest stops)
          if [ "$(cut -f1,3,4 <<<"$real")" = "$tid"$'\t'"uploaded"$'\t'"$want" ] \
             || [ "$(cut -f1,3,4 <<<"$real")" = "$tid"$'\t'"uploaded"$'\t'"none" ]; then
            next=done
          else
            echo "gh_upload_retry: $name is this upload but not shown as complete ($(cut -f3,4 <<<"$real" | tr '\t' ' ')); stopping" >&2
            next=stop
          fi
        elif [ "$ours" = "$tmp" ]; then
          if [ -z "$real" ]; then  # the name is free: the checked upload takes it
            if _gh_rename "$repo" "$tid" "$name"; then next=go; else rc=1; fi
          elif { [ -n "$moved" ] && [ "$(cut -f1 <<<"$real")" != "$moved" ]; } \
               || { [ -z "$moved" ] && _gh_asset "$list" "$aside" >/dev/null; }; then
            echo "gh_upload_retry: another $name appeared after the old one was moved aside; leaving it in place" >&2
            next=stop
          else  # move the current asset aside (again, if a read still shows it under the name)
            moved=$(cut -f1 <<<"$real")
            if _gh_rename "$repo" "$moved" "$aside"; then next=go; else rc=1; fi
          fi
        else  # the checked upload is gone: start again under a new name
          echo "gh_upload_retry: the checked upload of $name is no longer on the release; sending it again" >&2
          tid=""; k=$((k + 1)); tmp="$name.upload-$id-$k"; send=1; rc=1
        fi
      fi
    fi
    case "$next" in
      done)
        echo "gh_upload_retry: $name replaced on the release and checked by its digest" >&2
        _gh_delete_named "$repo" "$list" "$name.replaced-"
        _gh_delete_named "$repo" "$list" "$name.upload-"
        rm -rf "$stage"
        return 0 ;;
      go) continue ;;
      stop) break ;;
    esac
    if [ "$n" -ge "$attempts" ]; then break; fi
    echo "gh_upload_retry: $name not confirmed (attempt $n of $attempts); checking again in ${delay}s" >&2
    sleep "$delay"
    n=$((n + 1))
    delay=$((delay * 2))
  done
  rm -rf "$stage"
  echo "gh_upload_retry: $name not confirmed after $uploads upload(s) and $reads read(s) of the release; giving up" >&2
  # Never leave the name empty: if the old asset was moved aside and nothing took its place, move it back.
  if list=$(_gh_assets "$tag" "$repo"); then
    local named=1
    if ! _gh_asset "$list" "$name" >/dev/null; then
      named=0
      if line=$(_gh_asset "$list" "$aside"); then
        if _gh_rename "$repo" "$(cut -f1 <<<"$line")" "$name"; then
          named=1
          echo "gh_upload_retry: the previous $name is back under its name" >&2
        else
          echo "gh_upload_retry: could not move the previous $name back; it is on the release as $aside" >&2
        fi
      fi
    fi
    # this call's temporary uploads go only while the name is held: one of them may be the only good copy
    if [ "$named" = 1 ]; then _gh_delete_named "$repo" "$list" "$name.upload-$id-"; fi
  fi
  [ "$rc" != 0 ] || rc=1
  return "$rc"
}
