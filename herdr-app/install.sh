#!/usr/bin/env bash
# Installs Octopilot's herdr-app parts: each mod folder in herdr-app/mods is
# symlinked into the app's mods (edits here take effect at once), and links of ours
# to mods dropped since are removed. programs.json gets an Octopilot entry (what the
# menus start: the picker of groups) and one octopilot-<name> entry per known group
# (its folder). The kitchen is a pane of the OCTOPILOT tab, built by
# herdr/open-gui.sh, so no layout is written: a layouts/octopilot.json of ours from
# an earlier version is removed. The launcher mod's palette entry runs its own path
# ($OCTOPILOT_DIR, else ~/src/octopilot), not this entry.
#
#   install.sh [--dir <octopilot dir>] [--key] [--dry-run] [--uninstall]
#
# --dir       the octopilot checkout the links and the entry point into (default: this one)
# --key       also bind ctrl-alt-o in keys.json (not on by default: see README)
# --dry-run   print what would change, change nothing
# --uninstall remove the mod links, the program entries, an earlier layout and the key, when they are ours
#
# HERDR_APP_HOME picks another app home, as herdr-app does.
set -euo pipefail

KEY="ctrl-alt-o"
APP_HOME="${HERDR_APP_HOME:-$HOME/.config/herdr-app}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
DRY=0
UNINSTALL=0
WITH_KEY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$(cd "${2:?--dir needs a folder}" && pwd -P)"; shift ;;
    --key) WITH_KEY=1 ;;
    --dry-run) DRY=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) echo "usage: install.sh [--dir <octopilot dir>] [--key] [--dry-run] [--uninstall]"; exit 0 ;;
    *) echo "install.sh: unknown argument $1" >&2; exit 2 ;;
  esac
  shift
done

MODS_SRC="$DIR/herdr-app/mods"
MODS_DST="$APP_HOME/mods"
PROGRAMS="$APP_HOME/programs.json"
KEYS="$APP_HOME/keys.json"
LAYOUT_FILE="$APP_HOME/layouts/octopilot.json"
LAUNCHER="$DIR/herdr/open-gui.sh"
GROUPS_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/octopilot-groups"
# shellcheck source=../group-name.sh
source "$DIR/group-name.sh"

# What we wrote, recognised by shape, so a checkout that moved updates it: jq
# predicates on one value. octopilot is the picker (no folder); octopilot-<name> is
# that group's entry, whose folder's group name (ours_program) is <name>.
OURS_PICKER='type == "object" and ((.run // []) | length == 3 and .[0] == "bash"
  and (.[1] | type == "string" and endswith("/herdr/open-gui.sh")) and .[2] == "--close-launcher")'
OURS_GROUP='type == "object" and ((.run // []) | length == 4 and .[0] == "bash"
  and (.[1] | type == "string" and endswith("/herdr/open-gui.sh"))
  and (.[2] | type == "string" and (startswith("-") | not))
  and .[3] == "--close-launcher")'
OURS_BINDING='type == "object" and .command == "terminal.open" and
  ((.args.argv // []) | length >= 2 and .[0] == "bash"
  and (.[1] | type == "string" and endswith("/herdr/open-gui.sh")))'

# Our layout of earlier versions, recognised by its kitchen block.
OURS_LAYOUT='type == "object" and ((.floating // []) | any(.id == "octopilot-kitchen"))'

# A herdr-app JSON file's content, or an empty object when it does not exist yet.
read_json() {
  if [ -f "$1" ]; then cat "$1"; else echo '{}'; fi
}

# The value at a jq path in a file (null when absent), failing when the file is
# not valid JSON: herdr-app would reject it too.
value_at() {
  read_json "$1" | jq -c "$2" || {
    echo "install.sh: $1 is not valid JSON; left as it is" >&2
    return 1
  }
}

# Rewrites a herdr-app JSON file with a jq filter, keeping a backup of the old
# one, then checks the <name>.error herdr-app writes when it rejects the file.
edit_json() {
  local file=$1 filter=$2 backup="" tmp errfile
  shift 2
  errfile="${file%.json}.error"
  tmp="$file.tmp.$$"
  if [ -f "$file" ]; then
    backup="$file.bak-octopilot.$(date +%Y%m%d%H%M%S)"
    cp -p "$file" "$backup"
  fi
  read_json "$file" | jq "$@" "$filter" > "$tmp"
  mv "$tmp" "$file"
  echo "wrote $file${backup:+ (backup: $backup)}"
  # The app reloads within a second or two.
  sleep 2
  if [ -n "$backup" ] && [ -f "$errfile" ] && [ "$errfile" -nt "$backup" ]; then
    echo "install.sh: herdr-app rejected $file:" >&2
    cat "$errfile" >&2
    return 1
  fi
}

# The mod folders this checkout ships (one with a mod.json), one path per line. A
# removed mod's leftover folder is not linked again.
mod_folders() {
  local src
  for src in "$MODS_SRC"/*/; do
    [ -f "$src/mod.json" ] && echo "${src%/}"
  done
  return 0
}

link_mods() {
  local src dst name
  # Checked first, so a refusal leaves every mod as it was.
  while IFS= read -r src; do
    [ -n "$src" ] || continue
    dst="$MODS_DST/$(basename "$src")"
    if [ -e "$dst" ] && [ ! -L "$dst" ]; then
      echo "install.sh: $dst exists and is not a symlink; move it aside to link $(basename "$src")" >&2
      return 1
    fi
  done < <(mod_folders)
  while IFS= read -r src; do
    [ -n "$src" ] || continue
    name="$(basename "$src")"
    dst="$MODS_DST/$name"
    if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$src" ]; then
      continue
    fi
    if [ "$DRY" -eq 1 ]; then
      echo "would link mod $name -> $src"
      continue
    fi
    mkdir -p "$MODS_DST"
    ln -sfn "$src" "$dst"
    echo "linked mod $name -> $src"
  done < <(mod_folders)
}

# Generated by herdr-app inside a mod folder, through its link (gitignored).
GENERATED="gpui-kit.d.ts jsconfig.json"

# Succeeds when the folder holds nothing but herdr's generated files (or nothing).
only_generated() {
  local name
  while IFS= read -r name; do
    case " $GENERATED " in
      *" $name "*) [ -f "$1/$name" ] && [ ! -L "$1/$name" ] || return 1 ;;
      *) return 1 ;;
    esac
  done < <(ls -A "$1")
  return 0
}

# Removes the links into this checkout's mods whose mod is gone from the repo: a link
# into MODS_SRC whose folder has no mod.json (or no folder). Deleting a mod leaves
# its folder behind when herdr-app wrote generated files into it, so one holding only
# those files is removed too; any other file keeps it. Other links and real folders
# are left alone.
unlink_removed_mods() {
  local link target name
  [ -d "$MODS_DST" ] || return 0
  for link in "$MODS_DST"/*; do
    [ -L "$link" ] || continue
    target="$(readlink "$link")"
    case "$target" in
      "$MODS_SRC"/*) ;;
      *) continue ;;
    esac
    [ -f "$target/mod.json" ] && continue
    name="$(basename "$link")"
    if [ "$DRY" -eq 1 ]; then
      echo "would unlink removed mod $name"
    else
      rm "$link"
      echo "unlinked removed mod $name"
    fi
    [ -d "$target" ] && only_generated "$target" || continue
    if [ "$DRY" -eq 1 ]; then
      echo "would delete $target (generated files only)"
      continue
    fi
    rm -f "$target/gpui-kit.d.ts" "$target/jsconfig.json"
    rmdir "$target"
    echo "deleted $target (generated files only)"
  done
}

unlink_mods() {
  local link target
  [ -d "$MODS_DST" ] || return 0
  for link in "$MODS_DST"/*; do
    [ -L "$link" ] || continue
    target="$(readlink "$link")"
    case "$target" in
      "$MODS_SRC"/*)
        if [ "$DRY" -eq 1 ]; then echo "would unlink mod $(basename "$link")"; continue; fi
        rm "$link"
        echo "unlinked mod $(basename "$link")"
        ;;
    esac
  done
}

# The group folders known here, one per line: a dir of octopilot-groups/ whose
# `group` record exists (a group may be a link to the legacy state dir).
group_dirs() {
  local dir
  for dir in "$GROUPS_DIR"/*/; do
    [ -f "$dir/group" ] && echo "${dir%/}"
  done
  return 0
}

# Whether a programs.json value under $1 is ours (see OURS_PICKER and OURS_GROUP). A group's
# entry is ours only when its folder's group name is the key's <name>, as the launcher names it.
ours_program() {
  local filter=$OURS_GROUP folder
  if [ "$1" = octopilot ]; then filter=$OURS_PICKER; fi
  [ "$(jq -n --argjson v "$2" "\$v | select($filter) | true")" = true ] || return 1
  if [ "$1" = octopilot ]; then return 0; fi
  folder="$(jq -r '.run[2]' <<< "$2")"
  [ "$(group_name_of "$folder" 2>/dev/null)" = "${1#octopilot-}" ]
}

# programs.json's entries of ours: octopilot (the picker, what the launcher mod's
# palette entry and the menus start) and octopilot-<name> per known group. Ours whose
# group is gone are removed; a key that is not ours is left as it is.
set_programs() {
  local programs entries='{}' removals='[]' updates='{}' key current wanted dir folder name derived
  programs="$(value_at "$PROGRAMS" '.programs // {}')" || return 1
  if [ "$UNINSTALL" -eq 0 ]; then
    entries="$(jq -nc --arg s "$LAUNCHER" '{octopilot: {name: "Octopilot", run: ["bash", $s, "--close-launcher"]}}')"
    while IFS= read -r dir; do
      [ -n "$dir" ] || continue
      folder="$(sed -n 's/^folder=//p' "$dir/group" | head -n 1)"
      [ -n "$folder" ] || continue
      name="$(basename "$dir")"
      # The launcher names a group by its folder's name (OCTOPILOT_NAME, else the basename), so
      # the entry is only ours (and only found again) when they match.
      if ! derived="$(group_name_of "$folder" 2>/dev/null)" || [ "$derived" != "$name" ]; then
        echo "install.sh: group $name is folder $folder, named ${derived:-(unreadable)}; no octopilot-$name entry (the names must match)" >&2
        continue
      fi
      entries="$(jq -c --arg n "$name" --arg f "$folder" --arg s "$LAUNCHER" \
        '. + {("octopilot-" + $n): {name: ("Octopilot " + $n), run: ["bash", $s, $f, "--close-launcher"]}}' <<< "$entries")"
    done < <(group_dirs)
  fi
  # The keys to look at: the ones wanted here, and every octopilot key already there.
  while IFS= read -r key; do
    [ -n "$key" ] || continue
    current="$(jq -c --arg k "$key" '.[$k] // null' <<< "$programs")"
    wanted="$(jq -c --arg k "$key" '.[$k] // null' <<< "$entries")"
    if [ "$current" = "$wanted" ]; then continue; fi
    if [ "$current" != "null" ] && ! ours_program "$key" "$current"; then
      if [ "$wanted" != "null" ]; then
        echo "install.sh: programs.json has its own $key entry; left as it is" >&2
      fi
      continue
    fi
    if [ "$wanted" = "null" ]; then
      removals="$(jq -c --arg k "$key" '. + [$k]' <<< "$removals")"
      continue
    fi
    updates="$(jq -c --arg k "$key" --argjson e "$wanted" '. + {($k): $e}' <<< "$updates")"
  done < <(jq -r --argjson keep "$entries" \
    '[(keys | map(select(test("^octopilot(-|$)")))), ($keep | keys)] | add | unique[]' <<< "$programs")
  if [ "$updates" = '{}' ] && [ "$removals" = '[]' ]; then return 0; fi
  if [ "$DRY" -eq 1 ]; then
    jq -r 'keys[] | "would set the \(.) program"' <<< "$updates"
    jq -r '.[] | "would remove the \(.) program"' <<< "$removals"
    return 0
  fi
  edit_json "$PROGRAMS" '.programs = ((.programs // {}) | with_entries(select(.key as $k | $removals | any(. == $k) | not)) + $updates)' \
    --argjson removals "$removals" --argjson updates "$updates"
}

# layouts/octopilot.json, written by earlier versions (main.json plus the kitchen
# as a floating block), is no longer used: the kitchen is a pane of the OCTOPILOT
# tab. One of ours is removed, on install and on --uninstall alike; when the app
# shows it, it is switched to main first. A file of that name we did not write is
# left alone.
retire_layout() {
  local current
  current="$(value_at "$LAYOUT_FILE" '. // null')" || return 1
  if [ ! -f "$LAYOUT_FILE" ] || [ "$(jq -n --argjson v "$current" "\$v | select($OURS_LAYOUT) | true")" != "true" ]; then
    return 0
  fi
  if [ "$DRY" -eq 1 ]; then echo "would remove $LAYOUT_FILE"; return 0; fi
  if [ "$(herdr-app status 2>/dev/null | jq -r '.layout // empty' 2>/dev/null || true)" = octopilot ]; then
    herdr-app do layout.switch --name main >/dev/null
  fi
  rm "$LAYOUT_FILE"
  echo "removed $LAYOUT_FILE"
}

# The ctrl-alt-o binding, only with --key; removed by --uninstall when ours.
set_key() {
  local current binding
  if [ "$UNINSTALL" -eq 0 ] && [ "$WITH_KEY" -eq 0 ]; then return 0; fi
  current="$(value_at "$KEYS" ".global[\"$KEY\"] // null")" || return 1
  if [ "$UNINSTALL" -eq 1 ]; then
    if [ "$(jq -n --argjson v "$current" "\$v | select($OURS_BINDING) | true")" != "true" ]; then
      return 0
    fi
    if [ "$DRY" -eq 1 ]; then echo "would unbind $KEY"; return 0; fi
    edit_json "$KEYS" 'del(.global[$k])' --arg k "$KEY"
    return
  fi
  if [ ! -f "$KEYS" ]; then
    # A keys file of our own would replace every default shortcut.
    echo "install.sh: no $KEYS yet (open herdr-app once); key $KEY not bound" >&2
    return 0
  fi
  binding="$(jq -nc --arg s "$LAUNCHER" \
    '{command: "terminal.open", args: {argv: ["bash", $s, "--close-launcher"], place: "tab"}}')"
  if [ "$current" = "$binding" ]; then return 0; fi
  if [ "$current" != "null" ] && [ "$(jq -n --argjson v "$current" "\$v | select($OURS_BINDING) | true")" != "true" ]; then
    echo "install.sh: $KEY is bound to $current in $KEYS; left as it is" >&2
    return 0
  fi
  if [ "$DRY" -eq 1 ]; then echo "would bind $KEY to $binding"; return 0; fi
  edit_json "$KEYS" '.global[$k] = $b' --arg k "$KEY" --argjson b "$binding"
}

if ! command -v jq >/dev/null; then
  echo "install.sh: jq is needed" >&2
  exit 1
fi

if [ "$UNINSTALL" -eq 1 ]; then
  unlink_mods
else
  link_mods
  unlink_removed_mods
fi
set_programs
retire_layout
set_key
