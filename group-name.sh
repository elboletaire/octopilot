# The name of a group: OCTOPILOT_NAME from its folder's .octopilot.sh, else the folder's basename.
# Sourced by config.sh, herdr/open-gui.sh, herdr-app/install.sh and scan.py's adopt command, which
# need the name before any state dir is chosen. Bash only.

# group_name_of <folder>: prints the group's name. Refuses (a message on stderr, status 1) when the
# .octopilot.sh does not load or names something that is not a plain name: no /, no leading . (the
# */ globs skip dotdirs), no control characters, no leading or trailing whitespace.
group_name_of() {
  local folder=$1 name=""
  if [ -f "$folder/.octopilot.sh" ]; then
    # In a subshell, as config.sh's settings are: only OCTOPILOT_NAME comes back. stdout goes to
    # stderr so a stray echo in the file cannot end up in the name; stdin is closed so it cannot block.
    name=$(bash -c 'OCTOPILOT_NAME=; . "$1/.octopilot.sh" >&2 || exit 3; printf %s "$OCTOPILOT_NAME"' _ "$folder" </dev/null) || {
      echo "group_name_of: $folder/.octopilot.sh does not load" >&2
      return 1
    }
  fi
  if [ -z "$name" ]; then basename "$folder"; return 0; fi
  if [[ $name == */* || $name == .* || $name =~ [[:cntrl:]] || $name =~ ^[[:space:]] || $name =~ [[:space:]]$ ]]; then
    echo "group_name_of: OCTOPILOT_NAME=$name in $folder/.octopilot.sh is not a name (no /, no leading ., no control characters, no leading or trailing spaces)" >&2
    return 1
  fi
  printf '%s\n' "$name"
}
