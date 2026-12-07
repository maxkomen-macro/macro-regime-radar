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
# first upload still deleted first). Since 2026-12-07 the asset under the name
# is never deleted or overwritten: the new file goes up beside it and is renamed
# into place.
#
# Every change is decided on a fresh read of the release that shows it is safe,
# never on gh's exit code (gh can report a failure for a change GitHub made):
#   - The first read records which asset holds the name ("the original"), or
#     that none does. Any read that shows the name held, fully uploaded, with
#     this file's SHA-256 digest is success (the file is already published).
#   - The file goes up as <stem>.upload-<id>-<k><ext> (macro_radar.upload-...db:
#     the extension is kept, so gh keeps the media type). No reader asks for
#     that name; each reads its asset by exact name. An upload a read shows
#     unfinished or with another digest is never used, and the next one takes
#     k+1; one a read does not show is sent again under the same name, which
#     fails rather than replaces if it did land.
#   - The original is renamed aside to <stem>.replaced-<id><ext> only on a read
#     that shows the upload under its temporary name with its id, fully
#     uploaded, with this digest, and the original still holding the name.
#   - The upload is renamed to the name only on a read that shows the same and
#     the name free.
#   - A read that shows the name held by any other asset (it appeared since the
#     first read) stops: that asset is left alone and the step fails.
#   - Success is a read that shows the name held by the upload's own asset id,
#     fully uploaded, with this digest (or with none listed: that id was checked
#     before the rename). Only then is anything deleted, by id and only this
#     call's own assets: the original under its moved-aside name, and uploads
#     that were never renamed to the name. Nothing is deleted on any other path
#     or by name prefix, so another publisher's or an earlier run's assets stay.
# A failed upload, read or rename, or a read that contradicts an earlier one,
# waits 5, 10, 20 s and reads again. A release that cannot be read gets no change.
# On giving up, one last read: success if it shows success; if the name is free,
# the checked upload is renamed to it, or else the original (only if fully
# uploaded) is renamed back. GitHub has no atomic replace, so the name is free
# from moving the original aside until the upload is renamed in: normally two
# calls, but if the runner dies or the release stays unreadable in between,
# until the next publish of that asset or a manual rename (docs/RUNBOOK.md 5).
#
# GH_RETRY_DEADLINE (epoch seconds, optional) is set by a step with a timeout:
# the original is moved aside only while GH_RETRY_RESERVE seconds (default 30)
# are left before it, and no wait runs past it, so the timeout does not cut a
# swap in the middle. Renaming the upload into a free name is always allowed.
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

_gh_asset_id() {  # listing id -> that asset's line; fails when it is not listed
  awk -F'\t' -v i="$2" '$1 == i { print; found = 1 } END { exit !found }' <<<"$1"
}

_gh_rename() {  # repo asset-id new-name
  gh api -X PATCH "repos/$1/releases/assets/$2" -f name="$3" --silent </dev/null
}

_gh_now() { date +%s; }

gh_upload_retry() {
  if [ "$#" -ne 8 ] || [ "$1 $2 $3" != "gh release upload" ] || [ "$6" != "--clobber" ] || [ "$7" != "--repo" ]; then
    echo "gh_upload_retry: expects: gh release upload TAG FILE --clobber --repo REPO" >&2
    return 2
  fi
  local tag="$4" file="$5" repo="$8" name="${5##*/}"
  local attempts="${GH_RETRY_ATTEMPTS:-4}" delay="${GH_RETRY_DELAY:-5}" n=1 uploads=0 reads=0
  local deadline="${GH_RETRY_DEADLINE:-}" reserve="${GH_RETRY_RESERVE:-30}"
  local id="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$$-$RANDOM" k=1 stem ext
  local want stage tmp aside list="" canon="" cid="" t act turns fixed=""
  local orig="" origknown=0 tid="" sent=0 mine=""
  case "$name" in
    ?*.*) stem="${name%.*}"; ext=".${name##*.}" ;;
    *) stem="$name"; ext="" ;;
  esac
  want="sha256:$(_gh_sha256 "$file")" || return 1
  stage=$(mktemp -d) || return 1
  tmp="$stem.upload-$id-$k$ext"
  aside="$stem.replaced-$id$ext"
  turns=$((attempts * 6 + 6))  # a hard stop: each turn either fails (counted) or takes one step

  # _gh_decide reads $list and sets act: success | upload | aside | promote | stop | wait
  _gh_decide() {
    canon=$(_gh_asset "$list" "$name" || true)
    cid=$(cut -f1 <<<"$canon")
    if [ -n "$canon" ] && { [ "$(cut -f3,4 <<<"$canon")" = "uploaded"$'\t'"$want" ] \
         || { [ "$cid" = "$tid" ] && [ "$(cut -f3,4 <<<"$canon")" = "uploaded"$'\t'"none" ]; }; }; then
      act=success; return
    fi
    if [ "$origknown" = 0 ]; then orig="${cid:-none}"; origknown=1; fi
    if [ -n "$canon" ] && [ "$cid" != "$orig" ]; then
      echo "gh_upload_retry: another asset holds the name $name ($(cut -f3,4 <<<"$canon" | tr '\t' ' ')); leaving it in place" >&2
      act=stop; return
    fi
    if [ -z "$tid" ]; then
      if t=$(_gh_asset "$list" "$tmp"); then
        if [ "$(cut -f3,4 <<<"$t")" = "uploaded"$'\t'"$want" ]; then
          tid=$(cut -f1 <<<"$t")
        else  # unfinished or not this file: never used; the next upload takes a new name
          echo "gh_upload_retry: the upload of $name did not finish as this file ($(cut -f3,4 <<<"$t" | tr '\t' ' ')); sending it again" >&2
          k=$((k + 1)); tmp="$stem.upload-$id-$k$ext"; sent=0; act=upload; return
        fi
      else
        act=upload; return  # not sent yet, or it did not land: (re)send under the same name, replacing nothing
      fi
    fi
    # the checked upload must look the same on this read: same id, temporary name, finished, this digest
    if ! t=$(_gh_asset_id "$list" "$tid"); then
      echo "gh_upload_retry: the checked upload of $name is not listed on this read; reading again" >&2
      act=wait; return
    fi
    if [ "$t" != "$tid"$'\t'"$tmp"$'\t'"uploaded"$'\t'"$want" ]; then
      echo "gh_upload_retry: this read does not show the checked upload of $name as before ($(cut -f2,3,4 <<<"$t" | tr '\t' ' ')); reading again" >&2
      act=wait; return
    fi
    if [ -z "$canon" ]; then act=promote; return; fi  # fills a free name: always worth doing
    # moving the original aside frees the name until the rename in: only with time left to finish
    if [ -n "$deadline" ] && [ $(($(_gh_now) + reserve)) -gt "$deadline" ]; then
      echo "gh_upload_retry: too little time left in this step to swap $name safely; it stays as it was" >&2
      act=stop; return
    fi
    act=aside
  }

  # _gh_done deletes, by id, only this call's own leftovers, and only once the name holds the checked upload
  _gh_done() {
    echo "gh_upload_retry: $name replaced on the release and checked by its digest" >&2
    if [ -n "$tid" ] && [ "$cid" = "$tid" ]; then
      local aid aname
      while IFS=$'\t' read -r aid aname _; do
        [ -n "$aid" ] || continue
        if { [ "$aid" = "$orig" ] && [ "$aname" = "$aside" ]; } \
           || { [ "$aid" != "$tid" ] && [[ " $mine " == *" $aname "* ]]; }; then
          gh api -X DELETE "repos/$repo/releases/assets/$aid" --silent </dev/null \
            || echo "gh_upload_retry: could not delete $aname (harmless: no reader uses that name)" >&2
        fi
      done <<<"$list"
    fi
    rm -rf -- "${stage:?}"
  }

  while [ "$turns" -gt 0 ]; do
    turns=$((turns - 1))
    act=wait
    reads=$((reads + 1))
    if list=$(_gh_assets "$tag" "$repo"); then _gh_decide; fi
    case "$act" in
      success) _gh_done; return 0 ;;
      stop) break ;;
      upload)
        if [ "$uploads" -ge "$attempts" ]; then break; fi
        uploads=$((uploads + 1)); sent=1
        mine="$mine $tmp"
        cp "$file" "${stage:?}/$tmp" || { rm -rf -- "${stage:?}"; return 1; }
        if gh release upload "$tag" "${stage:?}/$tmp" --repo "$repo" </dev/null; then act=go; fi
        rm -f -- "${stage:?}/${tmp:?}" ;;
      aside) if _gh_rename "$repo" "$orig" "$aside"; then act=go; fi ;;
      promote) if _gh_rename "$repo" "$tid" "$name"; then act=go; fi ;;
    esac
    [ "$act" = go ] && continue
    if [ "$n" -ge "$attempts" ]; then break; fi
    if [ -n "$deadline" ] && [ $(($(_gh_now) + delay)) -gt "$deadline" ]; then break; fi
    echo "gh_upload_retry: $name not confirmed (attempt $n of $attempts); checking again in ${delay}s" >&2
    sleep "$delay"
    n=$((n + 1))
    delay=$((delay * 2))
  done

  # One last read: success if it shows it; if the name is free, fill it with the checked upload, else the original.
  reads=$((reads + 1))
  if list=$(_gh_assets "$tag" "$repo"); then
    act=""; _gh_decide
    if [ "$act" = success ]; then _gh_done; return 0; fi
    canon=$(_gh_asset "$list" "$name" || true)
    if [ -z "$canon" ]; then
      if [ -n "$tid" ] && t=$(_gh_asset_id "$list" "$tid") && [ "$t" = "$tid"$'\t'"$tmp"$'\t'"uploaded"$'\t'"$want" ]; then
        if _gh_rename "$repo" "$tid" "$name"; then fixed="the checked upload was renamed to it"; fi
      fi
      if [ -z "$fixed" ] && t=$(_gh_asset "$list" "$aside") && [ "$(cut -f3 <<<"$t")" = uploaded ]; then
        if _gh_rename "$repo" "$(cut -f1 <<<"$t")" "$name"; then fixed="the previous $name was renamed back"; fi
      fi
      reads=$((reads + 1))
      if [ -n "$fixed" ] && list=$(_gh_assets "$tag" "$repo"); then
        act=""; _gh_decide
        if [ "$act" = success ]; then _gh_done; return 0; fi
      fi
    fi
  else
    list=""
  fi
  rm -rf -- "${stage:?}"
  echo "gh_upload_retry: $name not confirmed after $uploads upload(s) and $reads read(s) of the release; giving up${fixed:+ ($fixed)}" >&2
  if [ -n "$list" ] && ! _gh_asset "$list" "$name" >/dev/null; then
    echo "gh_upload_retry: $name is not listed on the release; nothing was deleted (recovery: docs/RUNBOOK.md section 5)" >&2
  fi
  return 1
}
