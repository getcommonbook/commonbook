#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Set up Commonbook for one Claude Code user: the search-before-you-build skill,
# the hint hook, the hook entries in settings.json, and (optionally) the MCP server.
# Idempotent: running it twice changes nothing, and running it with another --url moves the hook and the MCP server it
# added to that server. --uninstall removes what it added.
#
# Usage:
#   install.sh [--url URL --token-file PATH [--allow-insecure-http]] [--dry-run]
#   install.sh --uninstall [--dry-run]
#
# Target: ${CLAUDE_CONFIG_DIR:-$HOME/.claude}

set -euo pipefail

SKILL_NAME="search-before-you-build"
HOOK_NAME="commonbook_hint.py"
SCAN_NAME="commonbook_skills.py"  # the local skill scan, installed next to the hook (it loads the hook for config)
MCP_NAME="commonbook"

usage() {
  cat <<'EOF'
Usage:
  install.sh [--url URL --token-file PATH [--allow-insecure-http] [--allow-insecure-token-file]] [--dry-run]
  install.sh --uninstall [--dry-run]

Options:
  --url URL           Commonbook MCP endpoint (needs --token-file). Use https://; http:// is only accepted
                      for localhost, 127.0.0.1 and ::1, because the bearer token travels with every request
  --token-file PATH   file holding the bearer token (never printed). It must not be readable by group or others
                      (chmod 600): the installer refuses otherwise
  --allow-insecure-token-file
                      accept a token file that group or others can read anyway (the token is then exposed)
  --allow-insecure-http
                      accept a non-loopback http:// URL anyway (the token then crosses the network in clear text)
  --dry-run           show what would change, change nothing
  --uninstall         remove the hook entries, hook file, hook state, skill copy and MCP server
  -h, --help          this text

Target directory: ${CLAUDE_CONFIG_DIR:-$HOME/.claude}
Needs: jq. The MCP step needs the `claude` CLI on PATH (otherwise the command is printed).
EOF
}

URL=""
TOKEN_FILE=""
DRY=0
UNINSTALL=0
ALLOW_HTTP=0
ALLOW_TOKEN_MODE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --url)         [ $# -ge 2 ] || { echo "error: --url needs a value" >&2; exit 2; }; URL="$2"; shift 2 ;;
    --url=*)       URL="${1#--url=}"; shift ;;
    --token-file)  [ $# -ge 2 ] || { echo "error: --token-file needs a value" >&2; exit 2; }; TOKEN_FILE="$2"; shift 2 ;;
    --token-file=*) TOKEN_FILE="${1#--token-file=}"; shift ;;
    --allow-insecure-http) ALLOW_HTTP=1; shift ;;
    --allow-insecure-token-file) ALLOW_TOKEN_MODE=1; shift ;;
    --dry-run)     DRY=1; shift ;;
    --uninstall)   UNINSTALL=1; shift ;;
    -h|--help)     usage; exit 0 ;;
    *)             echo "error: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -n "$URL" ] && [ -z "$TOKEN_FILE" ]; then
  echo "error: --url needs --token-file" >&2; exit 2
fi
if [ -n "$TOKEN_FILE" ] && [ -z "$URL" ]; then
  echo "error: --token-file needs --url" >&2; exit 2
fi

# Splits a URL into URL_SCHEME (http|https) and URL_HOST (lower case, IPv6 without brackets); returns 1 when it
# is not a strict scheme://host[:port][/path]. The authority (everything up to the first "/") must hold no "#", "?",
# "@" (userinfo), backslash, whitespace or control character: parsers disagree about where the host ends when one
# is there (http://evil#@localhost, http://evil\@localhost), and a token must never go to the wrong one.
parse_url() {
  local u rest authority
  u="$1"
  case "$u" in
    [hH][tT][tT][pP]://*) URL_SCHEME=http; rest="${u#*://}" ;;
    [hH][tT][tT][pP][sS]://*) URL_SCHEME=https; rest="${u#*://}" ;;
    *) return 1 ;;
  esac
  authority="${rest%%/*}"
  case "$authority" in
    *[\#\?@\\]*) return 1 ;;
  esac
  [[ "$authority" =~ [[:space:][:cntrl:]] ]] && return 1
  authority="$(printf '%s' "$authority" | tr '[:upper:]' '[:lower:]')"
  if [[ "$authority" =~ ^\[([0-9a-f:.]+)\](:[0-9]{0,5})?$ ]]; then
    URL_HOST="${BASH_REMATCH[1]}"
  elif [[ "$authority" =~ ^([a-z0-9][a-z0-9._-]*)(:[0-9]{0,5})?$ ]]; then
    URL_HOST="${BASH_REMATCH[1]}"
  else
    return 1
  fi
}

is_loopback_host() {
  case "$1" in
    localhost|localhost.|::1) return 0 ;;
  esac
  [[ "$1" =~ ^127(\.(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])){3}$ ]]
}

INSECURE_HTTP=0   # 1 when a non-loopback http:// URL was accepted through --allow-insecure-http
URL_SCHEME=""
URL_HOST=""
if [ -n "$URL" ]; then
  case "$(printf '%s' "$URL" | tr '[:upper:]' '[:lower:]')" in
    http://*|https://*) ;;
    *) echo "error: --url must start with https:// (or http:// for localhost)" >&2; exit 2 ;;
  esac
  if ! parse_url "$URL"; then
    echo "error: malformed --url $URL: expected scheme://host[:port][/path] with no userinfo (@), '#', '?', backslash or whitespace before the path" >&2
    exit 2
  fi
  if [ "$URL_SCHEME" = http ] && ! is_loopback_host "$URL_HOST"; then
    if [ "$ALLOW_HTTP" -eq 1 ]; then
      INSECURE_HTTP=1
      echo "warning: $URL is plain http to a non-loopback host: the bearer token will cross the network in clear text" >&2
    else
      echo "error: refusing $URL: plain http to a non-loopback host would send the bearer token in clear text. Use https://, or pass --allow-insecure-http if you accept that" >&2
      exit 2
    fi
  fi
fi

if ! command -v jq >/dev/null 2>&1; then
  echo "error: jq is required but was not found on PATH (install it with your package manager, e.g. 'apt install jq' or 'brew install jq')" >&2
  exit 1
fi

if [ "$UNINSTALL" -eq 0 ] && ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 is required (the hook runs as 'python3 <path>') but was not found on PATH" >&2
  exit 1
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
SRC_SKILL="$HERE/skills/$SKILL_NAME"
SRC_HOOK="$HERE/hooks/$HOOK_NAME"
SRC_SCAN="$HERE/hooks/$SCAN_NAME"
DST_SKILL="$CFG/skills/$SKILL_NAME"
DST_HOOKDIR="$CFG/commonbook/hooks"
DST_HOOK="$DST_HOOKDIR/$HOOK_NAME"
DST_SCAN="$DST_HOOKDIR/$SCAN_NAME"
SETTINGS="$CFG/settings.json"
SETTINGS_LOCAL="$CFG/settings.local.json"  # entries may have been moved there by hand
# LifeOS makes settings.json again at every start, from these two files. The second one is the user's own.
LIFEOS_SYSTEM="$CFG/settings.system.json"
LIFEOS_MERGE="$CFG/LIFEOS/TOOLS/MergeSettings.ts"
LIFEOS_OVERLAY="$CFG/LIFEOS/USER/CONFIG/settings.user.json"
# Harmless when the file is gone: `python3 missing.py` exits with 2, which Claude Code takes as "block this prompt".
HOOK_CMD="[ ! -r \"$DST_HOOK\" ] || python3 \"$DST_HOOK\""
OLD_HOOK_CMD="python3 \"$DST_HOOK\""  # what installs before that registered
MCP_MARKER="$CFG/commonbook/.mcp-added-by-installer"
HINT_CONFIG="$CFG/commonbook/hint.json"
STATE_DIR="$CFG/commonbook/state"  # the hook's per-session list of hits it showed (reuse signals), and the skills it knows
PRE_MATCHER="Write|Bash|ExitPlanMode"
POST_MATCHER="Read|Edit|MultiEdit|Write|NotebookEdit|Grep|Glob|Bash|Skill|WebFetch|mcp__.*"
MCP_JSON_FILE="$CFG/commonbook/mcp-add.json"
SKIP_FILE="$CFG/commonbook/skills-skip.json"  # skills the user never wants to be asked about (commonbook_skills.py --skip)

# Octal permission bits of a file (GNU stat, then BSD stat).
file_mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1" 2>/dev/null || true; }
# Same, following a symlink (the permission that counts is the target's).
file_mode_follow() { stat -L -c %a "$1" 2>/dev/null || stat -L -f %Lp "$1" 2>/dev/null || true; }

CHANGES=()
NOTES=()
note_change() { CHANGES+=("$1"); }
note_info()   { NOTES+=("$1"); }

if [ "$DRY" -eq 1 ]; then PREFIX="would"; else PREFIX="did"; fi

# ---------------------------------------------------------------- settings.json

# jq definitions shared by install and uninstall.
JQ_COMMON='def ours: ((.command? // "") | tostring | contains("commonbook_hint.py"));'

# The events that have an entry of ours.
JQ_EVENTS="$JQ_COMMON"'[.hooks | objects | to_entries[] | select(any(.value[]?; any(.hooks?[]?; ours))) | .key]'

# $elsewhere: the events that need no entry here, because the other settings file has one.
JQ_INSTALL="$JQ_COMMON"'
def present(ev): any($elsewhere[]; . == ev) or any((.hooks[ev]? // [])[]?; any((.hooks? // [])[]?; ours));
def add(ev; entry): if present(ev) then . else .hooks[ev] = ((.hooks[ev]? // []) + [entry]) end;
add("UserPromptSubmit"; {hooks: [{type: "command", command: $cmd, timeout: 5}]})
| add("PreToolUse"; {matcher: $pre, hooks: [{type: "command", command: $cmd, timeout: 5}]})
| add("PostToolUse"; {matcher: $post, hooks: [{type: "command", command: $cmd, timeout: 5}]})
| add("Stop"; {hooks: [{type: "command", command: $cmd, timeout: 5}]})
# Upgrade: the command of an older install becomes the current one, and an entry of ours (only our command in it) gets
# the current matcher.
| (.hooks | objects) |= map_values(if type == "array" then map(
    if ((.hooks? | type) == "array") then .hooks |= map(if (.command? == $old) then .command = $cmd else . end) else . end)
  else . end)
| (.hooks.PreToolUse | arrays) |= map(if ((.hooks? // []) | length > 0 and all(.[]; ours)) then .matcher = $pre else . end)
| (.hooks.PostToolUse | arrays) |= map(if ((.hooks? // []) | length > 0 and all(.[]; ours)) then .matcher = $post else . end)
'

JQ_UNINSTALL="$JQ_COMMON"'
def clean:
  if type == "array" then
    [ .[] |
      if ((.hooks? // []) | type == "array" and any(.[]; ours))
      then (.hooks |= map(select(ours | not))) | select((.hooks | length) > 0)
      else . end ]
  else . end;
. as $orig
| if (.hooks | type) == "object" then
    .hooks |= with_entries(
        .value as $old
        | .value |= clean
        | if (.value | type) == "array" and (.value | length) == 0 and ($old | type) == "array" and ($old | length) > 0
          then empty else . end)
    | if (.hooks | length) == 0 and ($orig.hooks | length) > 0 then del(.hooks) else . end
  else . end
'

settings_has_ours() { # $1 = settings file
  [ -f "$1" ] || return 1
  jq -e "$JQ_COMMON"'[.hooks[]?[]? | .hooks?[]? | select(ours)] | length > 0' "$1" >/dev/null 2>&1
}

# ---- a settings.json that LifeOS generates

settings_generated() { [ -f "$LIFEOS_SYSTEM" ] && [ -f "$LIFEOS_MERGE" ]; }

# Our entries in LifeOS's overlay, as {event: [entry]}. An event there is a list or {"__merge": "append", "values": [...]}.
JQ_OVERLAY="$JQ_COMMON"'[.hooks | objects | to_entries[]
  | .value |= [(if type == "object" then .values else . end)[]? | select(any(.hooks?[]?; ours))]
  | select(.value | length > 0)] | from_entries'

overlay_has_ours() {
  settings_generated && [ -f "$LIFEOS_OVERLAY" ] && jq -e "$JQ_OVERLAY | length > 0" "$LIFEOS_OVERLAY" >/dev/null 2>&1
}

has_no_hooks() { [ ! -f "$1" ] || jq -e 'has("hooks") | not' "$1" >/dev/null 2>&1; }

# What this LifeOS does with hooks that are in settings.json when it makes that file again:
#   adds      keeps them, and adds those of the overlay
#   replaces  keeps them as long as the overlay has no hooks at all: one there and all of these are gone
#   drops     may not keep them; the overlay is the place
lifeos_hooks() {
  if ! has_no_hooks "$LIFEOS_SYSTEM" || ! grep -q INSTALLER_OWNED_KEYS "$LIFEOS_MERGE"; then echo drops
  elif grep -q mergeInstalledHooks "$LIFEOS_MERGE"; then echo adds
  elif has_no_hooks "$LIFEOS_OVERLAY"; then echo replaces
  else echo drops
  fi
}

# Says what to do about it. The overlay is the user's own file, so nothing is written to it.
warn_generated() { # $1 = the events that are in settings.local.json, the rest = the other jq arguments of JQ_INSTALL
  local moved="$1" wanted why how
  shift
  settings_generated || return 0
  how="$(lifeos_hooks)"
  if overlay_has_ours; then moved="[]"; fi
  wanted="$(echo '{}' | jq "$@" --argjson elsewhere "$moved" "$JQ_INSTALL" | jq '.hooks // {}')"
  if [ "$(printf '%s' "$wanted" | jq 'length')" -eq 0 ]; then return 0; fi
  if overlay_has_ours; then
    if [ "$(jq -S -c "$JQ_OVERLAY" "$LIFEOS_OVERLAY")" = "$(printf '%s' "$wanted" | jq -S -c .)" ]; then return 0; fi
    if [ "$how" = adds ]; then
      echo "warning: take the Commonbook hooks out of $LIFEOS_OVERLAY: they are not those of this version, and this LifeOS adds them to the ones in $SETTINGS, so the hook would run twice." >&2
      return 0
    fi
    why="the Commonbook hooks in $LIFEOS_OVERLAY are not those of this version. In that file, replace them with:"
  elif [ "$how" = drops ]; then
    why="LifeOS generates $SETTINGS at every start, so hooks that are only there can be gone after the next one. Add them to $LIFEOS_OVERLAY:"
  else
    echo "warning: LifeOS generates $SETTINGS at every start. This LifeOS keeps the hooks that are in it. Another version may not, so run this again after an update of LifeOS." >&2
    if [ "$how" = replaces ]; then
      echo "Do not add them to $LIFEOS_OVERLAY: with this LifeOS, hooks there replace every other hook." >&2
    fi
    return 0
  fi
  {
    echo "warning: $why"
    # "append" only for an event LifeOS has a list for: without one, some versions copy the marker into settings.json.
    printf '%s' "$wanted" | jq --slurpfile sys "$LIFEOS_SYSTEM" '{hooks: with_entries(
      .key as $ev | if ($sys[0].hooks[$ev]? | type) == "array" then .value = {__merge: "append", values: .value} else . end)}'
    echo "If that file already has an entry for one of these events, add the new one to its list."
  } >&2
}

# Called before anything is changed: a settings file jq cannot read is one the hook entries cannot be taken out of.
check_settings() { # $1 = settings file
  if [ -f "$1" ] && ! jq -e 'type == "object"' "$1" >/dev/null 2>&1; then
    echo "error: $1 is not a JSON object. Nothing was changed; fix that file by hand and run this again" >&2
    exit 1
  fi
}

settings_failed() { # $1 = settings file
  echo "error: could not write $1; the hook entries in it are unchanged" >&2
  exit 1
}

# Apply a jq program to a settings file: back up, write via temp file + mv.
# Returns 0 when settings changed (or would change in a dry run), 1 when nothing changes. Every failure ends the script
# here: set -e does nothing inside a function that is called in an `if`.
# The first argument is the file, the others are passed to jq (program last).
apply_settings() {
  local SETTINGS="$1" tmp bak mode
  shift

  if [ "$DRY" -eq 0 ]; then mkdir -p "$CFG"; fi
  if [ -d "$CFG" ] && [ "$DRY" -eq 0 ]; then
    tmp="$(mktemp "$CFG/.settings.json.commonbook.XXXXXX")"
  else
    tmp="$(mktemp "${TMPDIR:-/tmp}/commonbook-settings.XXXXXX")"
  fi

  if [ -f "$SETTINGS" ]; then
    jq --indent 2 "$@" "$SETTINGS" >"$tmp"
  else
    echo '{}' | jq --indent 2 "$@" >"$tmp"
  fi
  if ! jq -e 'type == "object"' "$tmp" >/dev/null 2>&1; then
    rm -f "$tmp"
    echo "error: merged settings failed validation, nothing written" >&2
    exit 1
  fi

  # Compare as parsed JSON, so a formatting-only difference is not a change.
  local before="{}"
  if [ -f "$SETTINGS" ]; then before="$(jq -S -c . "$SETTINGS")"; fi
  if [ "$before" = "$(jq -S -c . "$tmp")" ]; then
    rm -f "$tmp"
    return 1
  fi

  if [ "$DRY" -eq 1 ]; then
    rm -f "$tmp"
    return 0
  fi

  if [ -f "$SETTINGS" ]; then
    bak="$SETTINGS.bak-commonbook-$(date +%Y%m%d-%H%M%S)"
    cp -p "$SETTINGS" "$bak" || { rm -f "$tmp"; settings_failed "$SETTINGS"; }
    note_info "backup: $bak"
    mode="$(file_mode "$SETTINGS")"
    chmod "${mode:-600}" "$tmp"
  fi
  if [ -L "$SETTINGS" ]; then
    # Write through the symlink: replacing it with mv would break the user's link.
    cat "$tmp" >"$SETTINGS" || { rm -f "$tmp"; settings_failed "$SETTINGS"; }
    rm -f "$tmp"
  else
    mv "$tmp" "$SETTINGS" || { rm -f "$tmp"; settings_failed "$SETTINGS"; }
  fi
  return 0
}

# ---------------------------------------------------------------- skill

install_skill() {
  [ -d "$SRC_SKILL" ] || { echo "error: skill source not found: $SRC_SKILL" >&2; exit 1; }
  if [ -L "$DST_SKILL" ]; then
    note_info "skill: $DST_SKILL is a symlink, left alone"
    return
  fi
  if [ -d "$DST_SKILL" ] && diff -r "$SRC_SKILL" "$DST_SKILL" >/dev/null 2>&1; then
    return
  fi
  if [ "$DRY" -eq 0 ]; then
    mkdir -p "$CFG/skills"
    rm -rf "$DST_SKILL"
    cp -R "$SRC_SKILL" "$DST_SKILL"
  fi
  note_change "skill: $PREFIX copy $SRC_SKILL -> $DST_SKILL"
}

uninstall_skill() {
  if [ -L "$DST_SKILL" ]; then
    note_info "skill: $DST_SKILL is a symlink, left alone"
    return
  fi
  [ -d "$DST_SKILL" ] || return 0
  if [ "$DRY" -eq 0 ]; then rm -rf "$DST_SKILL"; fi
  note_change "skill: $PREFIX remove $DST_SKILL"
}

# ---------------------------------------------------------------- hook file

install_hook() {
  [ -f "$SRC_HOOK" ] || { echo "error: hook source not found: $SRC_HOOK" >&2; exit 1; }
  if [ -f "$DST_HOOK" ] && cmp -s "$SRC_HOOK" "$DST_HOOK" && [ "$(file_mode "$DST_HOOK")" = "644" ]; then
    return
  fi
  if [ "$DRY" -eq 0 ]; then
    mkdir -p "$DST_HOOKDIR"
    install -m 644 "$SRC_HOOK" "$DST_HOOK"
  fi
  note_change "hook file: $PREFIX install $DST_HOOK (mode 644)"
}

uninstall_hook() {
  [ -f "$DST_HOOK" ] || return 0
  if [ "$DRY" -eq 0 ]; then
    rm -f "$DST_HOOK"
    rmdir "$DST_HOOKDIR" 2>/dev/null || true
    rmdir "$CFG/commonbook" 2>/dev/null || true
  fi
  note_change "hook file: $PREFIX remove $DST_HOOK"
}

# ---------------------------------------------------------------- skill scan

# Not a hook: the user runs it (python3 "$DST_SCAN" --dry-run). It sits next to the hook because it loads
# commonbook_hint.py from its own folder for the config, the URL checks and the POST.
install_scan() {
  [ -f "$SRC_SCAN" ] || { echo "error: skill scan source not found: $SRC_SCAN" >&2; exit 1; }
  if [ -f "$DST_SCAN" ] && cmp -s "$SRC_SCAN" "$DST_SCAN" && [ "$(file_mode "$DST_SCAN")" = "644" ]; then
    return
  fi
  if [ "$DRY" -eq 0 ]; then
    mkdir -p "$DST_HOOKDIR"
    install -m 644 "$SRC_SCAN" "$DST_SCAN"
  fi
  note_change "skill scan: $PREFIX install $DST_SCAN (mode 644)"
}

uninstall_scan() {
  [ -f "$DST_SCAN" ] || return 0
  if [ "$DRY" -eq 0 ]; then rm -f "$DST_SCAN"; fi
  note_change "skill scan: $PREFIX remove $DST_SCAN"
}

# ---------------------------------------------------------------- MCP

have_claude() { command -v claude >/dev/null 2>&1; }

mcp_registered() { claude mcp get "$MCP_NAME" >/dev/null 2>&1; }

# The server is registered with a headersHelper instead of a header value: Claude Code runs
# the helper when it connects, and it prints the Authorization header from the token file.
# That keeps the token out of the argv of `claude mcp add` (visible in ps) and out of
# .claude.json, and a rotated token file is picked up without re-running the installer.
HELPER_PROG='{Authorization: ("Bearer " + ($t | gsub("\\s"; "")))}'

mcp_json() { # $1 = absolute token file path
  jq -n -c --arg url "$URL" --arg tf "$1" --arg jqbin "$(command -v jq)" --arg prog "$HELPER_PROG" \
    '{type: "http", url: $url,
      headersHelper: (($jqbin | @sh) + " -n --rawfile t " + ($tf | @sh) + " " + ($prog | @sh))}'
}

# A token file other users can read is a leaked token: refuse unless --allow-insecure-token-file (never print the
# token itself).
check_token_mode() { # $1 = token file path
  local mode abs
  mode="$(file_mode_follow "$1")"
  case "$mode" in
    ""|*[!0-7]*) return 0 ;;
  esac
  if [ $(( 8#$mode & 8#077 )) -ne 0 ]; then
    abs="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
    if [ "$ALLOW_TOKEN_MODE" -eq 1 ]; then
      echo "warning: token file $abs is readable by group or others (mode $mode); allowed by --allow-insecure-token-file. Better: chmod 600 $(printf '%q' "$abs")" >&2
    else
      echo "error: refusing token file $abs: it is readable by group or others (mode $mode). Run: chmod 600 $(printf '%q' "$abs"), or pass --allow-insecure-token-file if you accept that" >&2
      exit 2
    fi
  fi
}

install_mcp() {
  [ -n "$URL" ] || return 0
  [ -r "$TOKEN_FILE" ] || { echo "error: token file not readable: $TOKEN_FILE" >&2; exit 1; }
  local token abs json out rc=0
  token="$(tr -d '[:space:]' <"$TOKEN_FILE")"
  [ -n "$token" ] || { echo "error: token file is empty: $TOKEN_FILE" >&2; exit 1; }
  abs="$(cd "$(dirname "$TOKEN_FILE")" && pwd)/$(basename "$TOKEN_FILE")"
  json="$(mcp_json "$abs")"

  if ! have_claude; then
    if [ -f "$MCP_MARKER" ] && [ "$(cat "$MCP_MARKER")" != "$json" ] \
       || { [ -f "$MCP_JSON_FILE" ] && [ "$(cat "$MCP_JSON_FILE")" != "$json" ]; }; then
      note_info "mcp: '$MCP_NAME' may still point to the old server. If it is registered, first run: claude mcp remove --scope user $MCP_NAME"
    fi
    # The JSON goes into a mode-600 file and the command reads it back: pasting the JSON into a single-quoted
    # shell word breaks as soon as a path holds a quote or a space. The token is not in the JSON (it stays in
    # the token file; the helper reads it when Claude Code connects).
    if [ "$DRY" -eq 0 ]; then
      mkdir -p "$(dirname "$MCP_JSON_FILE")"
      (umask 077 && printf '%s\n' "$json" >"$MCP_JSON_FILE")
      chmod 600 "$MCP_JSON_FILE"
    fi
    if [ "$DRY" -eq 1 ]; then
      note_info "mcp: 'claude' not on PATH. A real run writes $MCP_JSON_FILE and you then run this yourself:"
    else
      note_info "mcp: 'claude' not on PATH. Run this yourself:"
    fi
    note_info "  claude mcp add-json --scope user $MCP_NAME \"\$(cat $(printf '%q' "$MCP_JSON_FILE"))\""
    return
  fi
  if mcp_registered; then
    if [ ! -f "$MCP_MARKER" ]; then
      note_info "mcp: '$MCP_NAME' already registered, but not by this installer: left alone. See its URL with: claude mcp get $MCP_NAME"
      return
    fi
    # The marker holds the JSON the server was added with. Older installers left it empty: which token file that
    # registration reads is not known then, so it is made again, once.
    if [ "$(cat "$MCP_MARKER")" = "$json" ]; then
      note_info "mcp: '$MCP_NAME' already registered, skipped"
      return
    fi
    if [ "$DRY" -eq 1 ]; then
      note_change "mcp: would register '$MCP_NAME' again, now with $URL (token read from $abs)"
      return
    fi
    if [ -n "${CLAUDECODE:-}" ]; then
      echo "error: '$MCP_NAME' has to be registered again (with $URL and the token in $abs), and that cannot be done inside a Claude Code session. Run this installer again from a normal terminal" >&2
      exit 1
    fi
    claude mcp remove --scope user "$MCP_NAME" >/dev/null 2>&1 \
      || { echo "error: could not remove the old '$MCP_NAME' (claude mcp remove failed)" >&2; exit 1; }
    rm -f "$MCP_MARKER"
  fi
  if [ "$DRY" -eq 1 ]; then
    note_change "mcp: would run: claude mcp add-json --scope user $MCP_NAME - (JSON on stdin; the token stays in $abs)"
    return
  fi
  out="$(printf '%s' "$json" | claude mcp add-json --scope user "$MCP_NAME" - 2>&1)" || rc=$?
  out="${out//"$token"/<token>}"
  if [ "$rc" -ne 0 ]; then
    echo "error: claude mcp add-json failed (exit $rc): $out" >&2
    echo "hint: 'claude mcp add-json' refuses to read stdin inside a Claude Code session; run this installer from a normal terminal (re-running is safe)" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$MCP_MARKER")"
  (umask 077 && printf '%s\n' "$json" >"$MCP_MARKER")
  note_change "mcp: added '$MCP_NAME' ($URL) at user scope; token is read from $abs when Claude Code connects"
}

# The hook asks the server's POST /hint itself, so it needs the same URL (with /hint for /mcp) and token file.
# Only the token file's path goes into hint.json (mode 600), never the token.
hint_url() {
  case "$URL" in
    */mcp) printf '%s/hint' "${URL%/mcp}" ;;
    */mcp/) printf '%s/hint' "${URL%/mcp/}" ;;
    *) printf '%s/hint' "${URL%/}" ;;
  esac
}

install_hint_config() {
  [ -n "$URL" ] || return 0
  local abs want
  abs="$(cd "$(dirname "$TOKEN_FILE")" && pwd)/$(basename "$TOKEN_FILE")"
  want="$(jq -n --arg url "$(hint_url)" --arg tf "$abs" --argjson insecure "$INSECURE_HTTP" \
    '{url: $url, token_file: $tf} + (if $insecure == 1 then {allow_insecure_http: true} else {} end)')"
  if [ -f "$HINT_CONFIG" ] && [ "$(jq -c . "$HINT_CONFIG" 2>/dev/null)" = "$(printf '%s' "$want" | jq -c .)" ] \
     && [ "$(file_mode "$HINT_CONFIG")" = "600" ]; then
    return 0
  fi
  if [ "$DRY" -eq 0 ]; then
    mkdir -p "$(dirname "$HINT_CONFIG")"
    (umask 077 && printf '%s\n' "$want" >"$HINT_CONFIG")
    chmod 600 "$HINT_CONFIG"
  fi
  note_change "hint: $PREFIX write $HINT_CONFIG ($(hint_url); token read from $abs)"
}

uninstall_hint_config() {
  [ -f "$HINT_CONFIG" ] || return 0
  if [ "$DRY" -eq 0 ]; then rm -f "$HINT_CONFIG"; fi
  note_change "hint: $PREFIX remove $HINT_CONFIG"
}

uninstall_state() {
  if [ -f "$SKIP_FILE" ]; then
    if [ "$DRY" -eq 0 ]; then rm -f "$SKIP_FILE"; fi
    note_change "skip list: $PREFIX remove $SKIP_FILE"
  fi
  if [ -L "$STATE_DIR" ]; then
    note_info "state: $STATE_DIR is a symlink, left alone"
    return
  fi
  [ -d "$STATE_DIR" ] || return 0
  if [ "$DRY" -eq 0 ]; then rm -rf "$STATE_DIR"; fi
  note_change "state: $PREFIX remove $STATE_DIR"
}

uninstall_mcp() {
  if [ -f "$MCP_JSON_FILE" ]; then
    if [ "$DRY" -eq 0 ]; then rm -f "$MCP_JSON_FILE"; fi
    note_change "mcp: $PREFIX remove $MCP_JSON_FILE"
  fi
  if ! have_claude; then
    note_info "mcp: 'claude' not on PATH; if '$MCP_NAME' is registered and you want it gone, run: claude mcp remove --scope user $MCP_NAME"
    return
  fi
  if ! mcp_registered; then
    # Registered by us once, since removed by hand: drop the stale marker.
    if [ -f "$MCP_MARKER" ] && [ "$DRY" -eq 0 ]; then rm -f "$MCP_MARKER"; fi
    return 0
  fi
  if [ ! -f "$MCP_MARKER" ]; then
    note_info "mcp: '$MCP_NAME' is registered but this installer did not add it, left alone. To remove it: claude mcp remove --scope user $MCP_NAME"
    return
  fi
  if [ "$DRY" -eq 1 ]; then
    note_change "mcp: would run: claude mcp remove --scope user $MCP_NAME"
    return
  fi
  claude mcp remove --scope user "$MCP_NAME" >/dev/null 2>&1 \
    || { echo "error: claude mcp remove failed" >&2; exit 1; }
  rm -f "$MCP_MARKER"
  note_change "mcp: removed '$MCP_NAME'"
}

# Remove our directories once they are empty (the marker and hook file are gone by then).
cleanup_dirs() {
  [ "$DRY" -eq 0 ] || return 0
  rmdir "$DST_HOOKDIR" 2>/dev/null || true
  rmdir "$CFG/commonbook" 2>/dev/null || true
}

# ---------------------------------------------------------------- run

if [ "$UNINSTALL" -eq 1 ]; then
  # The settings first: an entry whose hook file is gone would fail on every prompt.
  check_settings "$SETTINGS"
  check_settings "$SETTINGS_LOCAL"
  for file in "$SETTINGS" "$SETTINGS_LOCAL"; do
    if settings_has_ours "$file" && apply_settings "$file" "$JQ_UNINSTALL"; then
      note_change "settings: $PREFIX remove Commonbook hook entries from $file"
    fi
  done
  if overlay_has_ours; then
    note_info "settings: take the Commonbook hook entries out of $LIFEOS_OVERLAY yourself, or LifeOS adds them again when it starts"
  fi
  uninstall_skill
  uninstall_hint_config
  uninstall_state
  uninstall_scan
  uninstall_hook
  uninstall_mcp
  cleanup_dirs
else
  [ -z "$TOKEN_FILE" ] || [ ! -r "$TOKEN_FILE" ] || check_token_mode "$TOKEN_FILE"
  check_settings "$SETTINGS"
  check_settings "$SETTINGS_LOCAL"
  install_skill
  install_hook
  install_scan
  install_hint_config
  jq_args=(--arg cmd "$HOOK_CMD" --arg old "$OLD_HOOK_CMD" --arg pre "$PRE_MATCHER" --arg post "$POST_MATCHER")
  moved="[]"
  if settings_has_ours "$SETTINGS_LOCAL"; then
    moved="$(jq -c "$JQ_EVENTS" "$SETTINGS_LOCAL")"
    # Bring the entries that are there up to date, and add none.
    if apply_settings "$SETTINGS_LOCAL" "${jq_args[@]}" --argjson elsewhere '["UserPromptSubmit","PreToolUse","PostToolUse","Stop"]' "$JQ_INSTALL"; then
      note_change "settings: $PREFIX update the Commonbook hook entries in $SETTINGS_LOCAL"
    fi
    note_info "settings: $SETTINGS_LOCAL has Commonbook hook entries; none of those is added to $SETTINGS"
  fi
  if overlay_has_ours && [ "$(lifeos_hooks)" = drops ]; then
    # An entry here that differs from the one there in anything would make the hook run twice.
    note_info "settings: $LIFEOS_OVERLAY has Commonbook hook entries and LifeOS copies them to $SETTINGS when it starts; nothing is changed there"
  elif apply_settings "$SETTINGS" "${jq_args[@]}" --argjson elsewhere "$moved" "$JQ_INSTALL"; then
    note_change "settings: $PREFIX add UserPromptSubmit, PreToolUse($PRE_MATCHER), PostToolUse($POST_MATCHER) and Stop hooks in $SETTINGS"
  fi
  warn_generated "$moved" "${jq_args[@]}"
  install_mcp
fi

# ---------------------------------------------------------------- summary

echo "Commonbook for Claude Code ($( [ "$UNINSTALL" -eq 1 ] && echo uninstall || echo install )$( [ "$DRY" -eq 1 ] && echo ', dry run' ))"
echo "target: $CFG"
if [ "${#CHANGES[@]}" -eq 0 ]; then
  echo "nothing to change"
else
  for line in "${CHANGES[@]}"; do echo "  $line"; done
fi
if [ "${#NOTES[@]}" -gt 0 ]; then
  for line in "${NOTES[@]}"; do echo "  $line"; done
fi
# Only after a real install that configured a server: how to see which local skills Commonbook does not have yet.
if [ "$UNINSTALL" -eq 0 ] && [ "$DRY" -eq 0 ] && [ -n "$URL" ]; then
  echo "skills: to see which of your local skills are not in Commonbook yet, run: python3 $(printf '%q' "$DST_SCAN") --dry-run (shows what would be sent, sends nothing), then without --dry-run"
fi
