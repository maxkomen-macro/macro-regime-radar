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
# Every change is decided on a fresh read of the release, never on gh's exit
# code (gh can report a failure for a change GitHub made, and a listing can lag
# a rename). Two phases:
#
# 1. Upload: nothing under the name changes. The first read records which asset
#    holds the name ("the original"), or that none does. The file goes up as
#    <stem>.upload-<id>-<k><ext> (the extension is kept, so gh keeps the media
#    type; no reader asks for that name). An upload a read shows unfinished or
#    with another digest is never used, and the next one takes k+1; one a read
#    does not show is sent again under the same name, which fails rather than
#    replaces if it did land. A failed upload or read, or a read that does not
#    show the upload as checked before, waits 5, 10, 20 s and reads again; once
#    the waits are used, one last read without a wait. A release that cannot be
#    read gets no upload. Giving up here leaves the name as it was.
# 2. Swap, on a read that shows the upload under its temporary name, with its
#    id, fully uploaded, with this file's SHA-256 digest, and the original still
#    holding the name: the original is renamed <stem>.replaced-<id><ext> (with
#    no original the name was free from the first read, and this step is
#    skipped; a move aside gh reports failed is read again after a wait, as in
#    phase 1). Then at most five reads and three renames, each rename followed
#    by a read and never repeated straight after itself: a read that shows the
#    name free and the upload as checked renames the upload in (at most twice,
#    with a 2 s wait between); from the fourth read, a read that still shows the
#    name free renames the original back (once, by its recorded id, only if that
#    read shows it under its moved-aside name, fully uploaded). A read that
#    still shows the original under the name (a listing can lag the move aside)
#    waits 2 s; from the third such read the original is renamed to the name by
#    its id (once): a no-op if it never moved, a restore if it did.
#
# Success is a read that shows the name held by the upload's own id, fully
# uploaded, with this digest (or with none listed: that id was checked before
# the rename), or the name holding this file's digest (already published).
# A read that shows the name held by any asset other than the original and the
# upload, or free before this call moved the original aside, means another
# publisher is at work: the call stops at once and changes nothing more.
#
# Nothing this call made or moved is ever deleted (excluded by id and by its
# upload names): its moved-aside original is the next rollback copy. A release holds at most 1,000 assets and the workflows
# publish about 25 an hour, so after a success the call deletes, by id from that
# read, the temporary and moved-aside copies of this asset (<stem>.upload-*<ext>,
# <stem>.replaced-*<ext>) that no change has touched for GH_RETRY_PRUNE_AGE
# seconds (default 7200, two hours, far longer than any publish runs), at most
# 20 a call. No copy that a publish could still rename in is that old, and the
# data workflows publish one at a time (the data-write group).
#
# GitHub has no atomic replace, so the name is free from the move aside to the
# rename in: normally two calls; if the runner dies in between, until the next
# publish of that asset or a manual rename (docs/RUNBOOK.md section 5).
#
# GH_RETRY_DEADLINE (epoch seconds, optional) is set by a step with a timeout.
# With it every gh call is cut off at the deadline (`timeout`), and every call
# but the upload also at GH_RETRY_CALL_TIMEOUT seconds (default 6); no wait
# runs past it; and the original is moved aside only while GH_RETRY_RESERVE
# seconds are left (default 9 calls and 8 s of waits: 62 s), enough for the
# whole swap phase, so the step's timeout cannot cut a swap in the middle.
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

_gh_now() { date +%s; }

# The helpers below read gh_upload_retry's locals (bash scopes them dynamically).

_gh_call() {  # cap cmd... -> runs cmd, cut off at the deadline and at cap seconds ("" = none) when a deadline is set
  local cap="$1" lim
  shift
  if [ -z "${deadline:-}" ]; then "$@"; return; fi
  lim=$((deadline - $(_gh_now)))
  if [ -n "$cap" ] && [ "$cap" -lt "$lim" ]; then lim="$cap"; fi
  if [ "$lim" -le 0 ]; then
    echo "gh_upload_retry: no time left before the step's deadline; not running '$1 $2 $3'" >&2
    return 124
  fi
  timeout -k 2 "$lim" "$@"
}

_gh_assets() {  # tag repo -> one "id<TAB>name<TAB>state<TAB>digest<TAB>updated (epoch s)" line per asset; fails when unreadable
  _gh_call "${calltime:-}" gh api "repos/$2/releases/tags/$1" \
    --jq '.assets[] | [(.id | tostring), .name, (.state // "none"), (.digest // "none"), (if .updated_at then (.updated_at | fromdateiso8601 | tostring) else "none" end)] | join("\t")'
}

_gh_read() {  # sets list from a fresh read of the release; fails when it cannot be read
  reads=$((reads + 1))
  list=$(_gh_assets "$tag" "$repo")
}

_gh_row() {  # asset-id -> "id<TAB>name<TAB>state<TAB>digest" of that asset on the last read, or nothing
  awk -F'\t' -v i="$1" '$1 == i { print $1 "\t" $2 "\t" $3 "\t" $4; exit }' <<<"$list"
}

_gh_holder() {  # sets canon (the row under the name, or nothing) and cid (its id) from the last read
  canon=$(awk -F'\t' -v n="$name" '$2 == n { print $1 "\t" $2 "\t" $3 "\t" $4; exit }' <<<"$list")
  cid=$(cut -f1 <<<"$canon")
}

_gh_published() {  # the last read shows the name held by this file: its digest, or the checked upload's id
  [ -n "$canon" ] || return 1
  [ "$(cut -f3,4 <<<"$canon")" = "uploaded"$'\t'"$want" ] && return 0
  [ -n "$tid" ] && [ "$cid" = "$tid" ] && [ "$(cut -f3,4 <<<"$canon")" = "uploaded"$'\t'"none" ]
}

_gh_checked() {  # the last read shows the upload exactly as checked: its id, temporary name, finished, this digest
  [ -n "$tid" ] && [ "$(_gh_row "$tid")" = "$tid"$'\t'"$tmp"$'\t'"uploaded"$'\t'"$want" ]
}

_gh_rename() {  # asset-id new-name
  _gh_call "$calltime" gh api -X PATCH "repos/$repo/releases/assets/$1" -f name="$2" --silent </dev/null
}

_gh_plan() {  # phase 1: from the last read, sets act: success | stop | upload | wait | swap | fill
  local t
  _gh_holder
  if _gh_published; then act=success; return; fi
  if [ "$origknown" = 0 ]; then orig="${cid:-none}"; origknown=1; fi
  if [ -z "$canon" ] && [ "$asided" = 1 ]; then act=fill; return; fi  # a move aside reported failed had landed
  if [ "${cid:-none}" != "$orig" ]; then
    echo "gh_upload_retry: the name $name changed hands since this call's first read (another publisher); leaving the release as it is" >&2
    act=stop; return
  fi
  if [ -z "$tid" ]; then
    t=$(awk -F'\t' -v n="$tmp" '$2 == n { print $1 "\t" $2 "\t" $3 "\t" $4; exit }' <<<"$list")
    if [ -z "$t" ]; then act=upload; return; fi  # not sent yet, or it did not land: (re)send under the same name
    if [ "$(cut -f3,4 <<<"$t")" != "uploaded"$'\t'"$want" ]; then  # unfinished or not this file: never used
      echo "gh_upload_retry: the upload of $name did not finish as this file ($(cut -f3,4 <<<"$t" | tr '\t' ' ')); sending it again" >&2
      k=$((k + 1)); tmp="$stem.upload-$id-$k$ext"; act=upload; return
    fi
    tid=$(cut -f1 <<<"$t")
  fi
  if ! _gh_checked; then
    echo "gh_upload_retry: this read does not show the checked upload of $name as before; reading again" >&2
    act=wait; return
  fi
  if [ "$orig" = none ]; then act=fill; return; fi
  if [ -n "$deadline" ] && [ $(($(_gh_now) + reserve)) -gt "$deadline" ]; then
    echo "gh_upload_retry: too little time left in this step to swap $name safely" >&2
    act=stop; return
  fi
  act=swap
}

_gh_swap() {  # phase 2: at most five reads and three renames after the move aside; returns 0 on success
  local r=0 filled=0 restored=0 held=0 last=unread prev=""
  while [ "$r" -lt 5 ]; do
    r=$((r + 1))
    act=wait
    if _gh_read; then
      _gh_holder
      if _gh_published; then _gh_prune; return 0; fi
      if [ -n "$canon" ] && [ "$cid" != "$orig" ] && [ "$cid" != "$tid" ]; then
        echo "gh_upload_retry: another asset now holds the name $name (another publisher); leaving it in place" >&2
        last=other; break
      fi
      if [ -z "$canon" ]; then
        last=free
        if [ "$filled" -lt 2 ] && [ "$prev" != fill ] && _gh_checked; then
          filled=$((filled + 1)); act=fill
        elif [ "$r" -ge 4 ] && [ "$restored" = 0 ] && [ "$orig" != none ] \
             && [ "$(_gh_row "$orig" | cut -f2,3)" = "$aside"$'\t'"uploaded" ]; then
          restored=1; act=restore
        fi
      elif [ "$cid" = "$orig" ]; then
        last=orig
        if [ "$restored" = 1 ]; then break; fi  # the original is back under the name
        held=$((held + 1))
        if [ "$held" -ge 3 ] && [ "$(cut -f3 <<<"$canon")" = uploaded ]; then
          restored=1; act=restore  # a lagging listing: put the original back by id (a no-op if it never moved)
        fi
      fi
    else
      last=unread
    fi
    if [ "$r" -ge 5 ]; then break; fi  # every rename is followed by a read
    prev="$act"
    case "$act" in
      fill) _gh_rename "$tid" "$name" || echo "gh_upload_retry: renaming the upload to $name reported a failure; the next read decides" >&2 ;;
      restore) _gh_rename "$orig" "$name" || echo "gh_upload_retry: renaming the previous $name back reported a failure; the next read decides" >&2 ;;
      *) sleep "$settle" ;;
    esac
  done
  case "$last" in
    orig) echo "gh_upload_retry: the previous $name stays under the name; this file was not published" >&2 ;;
    other) ;;
    *) echo "gh_upload_retry: $name was not confirmed under the name; nothing was deleted (recovery: docs/RUNBOOK.md section 5)" >&2 ;;
  esac
  return 1
}

_gh_prune() {  # after a success: delete, by id, leftovers of this asset no change touched for pruneage seconds
  local now aid aname upd pruned=0
  echo "gh_upload_retry: $name replaced on the release and checked by its digest" >&2
  now=$(_gh_now)
  while IFS=$'\t' read -r aid aname _ _ upd; do
    if [ -z "$aid" ] || [ "$aid" = "$orig" ] || [ "$aid" = "$tid" ] || [ "$aname" = "$name" ]; then continue; fi
    case "$aname" in "$stem".upload-"$id"-*) continue ;; esac  # this call's own uploads, whatever their age
    case "$aname" in "$stem".upload-*"$ext"|"$stem".replaced-*"$ext") ;; *) continue ;; esac
    case "$upd" in ''|*[!0-9]*) continue ;; esac
    if [ $((now - upd)) -le "$pruneage" ] || [ "$pruned" -ge 20 ]; then continue; fi
    pruned=$((pruned + 1))
    _gh_call "$calltime" gh api -X DELETE "repos/$repo/releases/assets/$aid" --silent </dev/null \
      || echo "gh_upload_retry: could not delete the old leftover $aname (harmless: no reader uses that name)" >&2
  done <<<"$list"
}

gh_upload_retry() {
  if [ "$#" -ne 8 ] || [ "$1 $2 $3" != "gh release upload" ] || [ "$6" != "--clobber" ] || [ "$7" != "--repo" ]; then
    echo "gh_upload_retry: expects: gh release upload TAG FILE --clobber --repo REPO" >&2
    return 2
  fi
  local tag="$4" file="$5" repo="$8" name="${5##*/}"
  local attempts="${GH_RETRY_ATTEMPTS:-4}" delay="${GH_RETRY_DELAY:-5}" n=1 uploads=0 reads=0 last=0
  local deadline="${GH_RETRY_DEADLINE:-}" calltime="${GH_RETRY_CALL_TIMEOUT:-6}" reserve settle
  local pruneage="${GH_RETRY_PRUNE_AGE:-7200}"
  local id="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$$-$RANDOM" k=1 stem ext
  local want stage tmp aside list="" canon="" cid="" act turns orig="" origknown=0 tid="" asided=0
  settle=$((delay < 2 ? delay : 2))
  reserve="${GH_RETRY_RESERVE:-$((9 * calltime + 4 * settle))}"
  case "$name" in
    ?*.*) stem="${name%.*}"; ext=".${name##*.}" ;;
    *) stem="$name"; ext="" ;;
  esac
  want="sha256:$(_gh_sha256 "$file")" || return 1
  stage=$(mktemp -d) || return 1
  tmp="$stem.upload-$id-$k$ext"
  aside="$stem.replaced-$id$ext"
  turns=$((attempts * 4 + 4))  # a hard stop: each turn is an upload, a counted wait, or the last read

  while [ "$turns" -gt 0 ]; do
    turns=$((turns - 1))
    act=wait
    if _gh_read; then _gh_plan; fi
    case "$act" in
      success) _gh_prune; rm -rf -- "${stage:?}"; return 0 ;;
      stop) break ;;
      swap)
        if _gh_rename "$orig" "$aside"; then act=fill; else
          asided=1  # it may have landed: the next read decides, after a wait
          echo "gh_upload_retry: moving the previous $name aside reported a failure; the next read decides" >&2
        fi ;;
    esac
    if [ "$act" = fill ]; then
      rm -rf -- "${stage:?}"
      if _gh_swap; then return 0; fi
      return 1
    fi
    case "$act" in
      upload)
        if [ "$last" = 1 ] || [ "$uploads" -ge "$attempts" ]; then break; fi
        uploads=$((uploads + 1))
        cp "$file" "${stage:?}/$tmp" || { rm -rf -- "${stage:?}"; return 1; }
        if _gh_call "" gh release upload "$tag" "${stage:?}/$tmp" --repo "$repo" </dev/null; then act=go; fi
        rm -f -- "${stage:?}/${tmp:?}" ;;
    esac
    [ "$act" = go ] && continue
    if [ "$last" = 1 ]; then break; fi
    if [ "$n" -ge "$attempts" ] || { [ -n "$deadline" ] && [ $(($(_gh_now) + delay)) -gt "$deadline" ]; }; then
      last=1; continue  # one last read, without a wait
    fi
    echo "gh_upload_retry: $name not confirmed (attempt $n of $attempts); checking again in ${delay}s" >&2
    sleep "$delay"
    n=$((n + 1))
    delay=$((delay * 2))
  done
  rm -rf -- "${stage:?}"
  if [ "$asided" = 1 ]; then  # a move aside reported failed may have landed: the swap phase settles it
    if _gh_swap; then return 0; fi
    return 1
  fi
  echo "gh_upload_retry: $name not replaced after $uploads upload(s) and $reads read(s) of the release; giving up (nothing under the name was changed)" >&2
  return 1
}
