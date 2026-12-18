#!/bin/sh
# Keeps Komga in step with Suwayomi's downloads. Two jobs share one loop:
#
# Covers: copies each library entry's cover from Suwayomi's thumbnail cache
# into its download folder as cover.<ext>. Komga uses that file as the series
# poster; without it Komga shows the first page of the first chapter, which
# for a webtoon is one tall strip. An existing cover.* is never overwritten.
#
# Scans: Komga cannot watch the NFS share and Suwayomi has no download hook,
# so this polls Suwayomi's GraphQL API. When the download queue is idle and
# the number of downloaded chapters has changed (or a cover was added), it
# asks Komga to scan the library that holds the Suwayomi folder.
set -u

API="${SUWAYOMI_API:-http://localhost:4567/api/graphql}"
ROOT="${DOWNLOADS_DIR:-/downloads}"
POLL_INTERVAL="${POLL_INTERVAL_SECONDS:-60}"
COVER_INTERVAL="${COVER_INTERVAL_SECONDS:-900}"
KOMGA_URL="${KOMGA_URL:-http://komga.media.svc.cluster.local:8080}"
KOMGA_API_KEY="${KOMGA_API_KEY:-}"
# The Suwayomi download folder as Komga sees it on its own /data mount.
KOMGA_PATH="${KOMGA_LIBRARY_PATH:-/data/suwayomi/mangas}"

COVERS_QUERY='{"query":"{ mangas(condition: {inLibrary: true}) { nodes { id title source { displayName } } } }"}'
STATUS_QUERY='{"query":"{ downloadStatus { state queue { state } } chapters(condition: {isDownloaded: true}, first: 1) { totalCount } }"}'
TAB="$(printf '\t')"

# "safe" mirrors Suwayomi's SafePath.buildValidFilename, which names the
# download folders: trim dots and spaces, then replace characters that are
# invalid on FAT with "_". After it no tab or newline is left, so the fields
# can be read back line by line.
# shellcheck disable=SC2016
ROWS='def safe: sub("^[. ]+"; "") | sub("[. ]+$"; "") | gsub("[\"*/:<>?\\\\|[:cntrl:]]"; "_");
  .data.mangas.nodes[] | "\(.id)\t\(.source.displayName | safe)\t\(.title | safe)"'

# Finished chapters leave the queue and failed ones stay in it as ERROR, so
# only QUEUED and DOWNLOADING count as busy, and only while the downloader is
# STARTED: a stopped downloader with chapters left in the queue must not hold
# back the scan. Prints "<busy> <downloaded>".
# Prints nothing, so jq -e fails, when a field is missing (GraphQL errors).
# shellcheck disable=SC2016
STATE='.data.downloadStatus as $d | ($d.state | strings) as $s
  | (.data.chapters.totalCount | numbers) as $n
  | (if $s == "STARTED" then [$d.queue[] | select(.state == "QUEUED" or .state == "DOWNLOADING")] | length else 0 end) as $busy
  | "\($busy) \($n)"'

# Komga only shows "root" to admins. The library whose root is the longest
# path prefix of KOMGA_PATH wins.
# shellcheck disable=SC2016
LIBRARY='[.[] | select(.root != null) | (.root | rtrimstr("/")) as $r
  | select($p == $r or ($p | startswith($r + "/"))) | {id, n: ($r | length)}]
  | max_by(.n) | .id // empty'

# Returns 0 only when at least one cover was added.
sync_covers() {
  resp="$(curl -fsS -m 30 -H 'Content-Type: application/json' -d "$COVERS_QUERY" "$API")" || {
    echo "Suwayomi API not reachable, retrying later"
    return 1
  }
  printf '%s' "$resp" | jq -r "$ROWS" | (
    added=1
    while IFS="$TAB" read -r id source title; do
      dir="$ROOT/mangas/$source/$title"
      [ -d "$dir" ] || continue
      for existing in "$dir"/cover.*; do
        [ -e "$existing" ] && continue 2
      done
      for thumb in "$ROOT/thumbnails/$id".*; do
        [ -f "$thumb" ] || continue
        cp "$thumb" "$dir/cover.${thumb##*.}" && echo "cover added: $dir" && added=0
        break
      done
    done
    exit "$added"
  )
}

download_state() {
  curl -fsS -m 30 -H 'Content-Type: application/json' -d "$STATUS_QUERY" "$API" | jq -er "$STATE"
}

resolve_library() {
  library_id="$(curl -fsS -m 30 -H "X-API-Key: $KOMGA_API_KEY" "$KOMGA_URL/api/v1/libraries" |
    jq -r --arg p "$KOMGA_PATH" "$LIBRARY")"
  if [ -z "$library_id" ]; then
    echo "no Komga library found whose root contains $KOMGA_PATH"
    return 1
  fi
  echo "Komga library for $KOMGA_PATH: $library_id"
}

# A 404 means the library was recreated under a new id: look it up again once.
trigger_scan() {
  for _ in 1 2; do
    [ -n "$library_id" ] || resolve_library || return 1
    code="$(curl -sS -m 30 -o /dev/null -w '%{http_code}' -X POST \
      -H "X-API-Key: $KOMGA_API_KEY" "$KOMGA_URL/api/v1/libraries/$library_id/scan")"
    case "$code" in
      2??)
        echo "Komga scan requested for library $library_id"
        return 0
        ;;
      404) library_id="" ;;
      *)
        echo "Komga scan request failed with HTTP $code, retrying later"
        return 1
        ;;
    esac
  done
  echo "Komga library $KOMGA_PATH still returns 404, retrying later"
  return 1
}

library_id=""
last_count=""
# Scan once on start: anything downloaded while this container was down, or
# while Komga was unreachable before a restart, would otherwise be missed.
pending=1
status_failing=0
cover_wait=0

if [ -z "$KOMGA_API_KEY" ]; then
  echo "KOMGA_API_KEY is not set: syncing covers only, no Komga scans"
fi

while true; do
  covers_ran=0
  if [ "$cover_wait" -le 0 ]; then
    sync_covers && pending=1
    covers_ran=1
    cover_wait="$COVER_INTERVAL"
  fi

  if [ -n "$KOMGA_API_KEY" ]; then
    if state="$(download_state)"; then
      if [ "$status_failing" -eq 1 ]; then
        echo "Suwayomi download status readable again"
        status_failing=0
      fi
      busy="${state% *}"
      count="${state#* }"
      case "$busy$count" in
        *[!0-9]* | "") echo "unexpected download status from Suwayomi: $state" ;;
        *)
          if [ "$busy" -eq 0 ] && { [ "$count" != "$last_count" ] || [ "$pending" -eq 1 ]; }; then
            # A new series should have its cover.jpg before Komga first sees it.
            [ "$covers_ran" -eq 1 ] || sync_covers || true
            if trigger_scan; then
              last_count="$count"
              pending=0
            fi
          fi
          ;;
      esac
    elif [ "$status_failing" -eq 0 ]; then
      # Logged once per outage. A Suwayomi upgrade that changes the GraphQL
      # schema lands here too, so scans never stop without a trace.
      echo "cannot read Suwayomi download status, Komga scans paused until it recovers"
      status_failing=1
    fi
  fi

  [ -n "${RUN_ONCE:-}" ] && exit 0
  sleep "$POLL_INTERVAL"
  cover_wait=$((cover_wait - POLL_INTERVAL))
done
