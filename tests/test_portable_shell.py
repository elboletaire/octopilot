"""The tracked shell scripts run the same on Linux (bash 5, GNU tools) and macOS (/bin/bash 3.2,
BSD tools). Each pattern below is a bash 4+ feature or a GNU-only tool; a line that uses one fails
here. Comment lines are not code, so they are skipped."""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# name, regex, a sample line the regex must match
PATTERNS = [
    ("declare -A", r"\b(declare|local|typeset)\s+-[a-zA-Z]*[An]", "local -A seen=()"),
    ("mapfile", r"\bmapfile\b", "mapfile -d '' -t wrapped < <(true)"),
    ("readarray", r"\breadarray\b", "readarray -t lines < file"),
    ("[[ -v", r"(\[|\btest)\s+(!\s+)?-v\s", 'if [[ -v $_key ]]; then'),
    ("BASHPID", r"\bBASHPID\b", 'if [ "$BASHPID" != "$$" ]; then'),
    ("${x,,} or ${x^^}", r"\$\{[A-Za-z_]\w*[,^]", 'echo "${name,,}" "${name^^}"'),
    ("realpath -m", r"\brealpath\s+-[a-z]*m", 'realpath -m "$dir"'),
    ("stat -c", r"\bstat\s+(-c|--format)", 'stat -c %Y "$file"'),
    ("flock command", r"(^|[\s;&|(])flock(\s|$)", "    flock -n 8 || exit 1"),
    ("getent", r"\bgetent\b", 'getent passwd "$(id -un)"'),
    ("/proc/", r"/proc/", "[ -e /proc/self/fd/8 ]"),
    ("|& or &>>", r"\|&|&>>", "make |& tee log"),
    ("wait -n", r"\bwait\s+-n\b", "wait -n"),
    ("sed -i", r"\bsed\s+-[a-zA-Z]*i", "sed -i s/a/b/ file"),
    ("date -d", r"\bdate\s+(-d|--date)", "date -d yesterday +%s"),
    ("grep -P", r"\bgrep\s+-[a-zA-Z]*P", "grep -oP 'x' file"),
]


def tracked_shell_files():
    out = subprocess.run(["git", "-C", ROOT, "ls-files", "*.sh"], capture_output=True,
                         text=True, check=True).stdout
    return [os.path.join(ROOT, name) for name in out.splitlines()]


class PortableShell(unittest.TestCase):
    def test_patterns_match_their_samples(self):
        for name, regex, sample in PATTERNS:
            with self.subTest(pattern=name):
                self.assertRegex(sample, regex)

    def test_tracked_shell_scripts_use_no_bash4_or_gnu_only_features(self):
        self.assertTrue(tracked_shell_files(), "git ls-files found no *.sh")
        found = []
        for path in tracked_shell_files():
            with open(path, encoding="utf-8") as fh:
                for number, line in enumerate(fh, 1):
                    if line.lstrip().startswith("#"):
                        continue
                    for name, regex, _ in PATTERNS:
                        if re.search(regex, line):
                            found.append(f"{os.path.relpath(path, ROOT)}:{number}: {name}: {line.strip()}")
        self.assertEqual(found, [], "bash 3.2 / BSD incompatible lines:\n" + "\n".join(found))


if __name__ == "__main__":
    unittest.main()
