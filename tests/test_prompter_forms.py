"""Every `$A request ...` form the prompter's skill shows parses as a request the
engine knows, so a form cannot drift from the grammar."""
import os
import re
import unittest

from engine import parse_request

SKILL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "plugin", "skills", "prompter", "SKILL.md")
FORM = re.compile(r"\$A request ")
# What a placeholder stands for in a form. Anything else becomes a plain word.
SAMPLES = {"<key>": "owner/repo#7", "<owner/repo>": "owner/repo", "<slug>": "fix-it",
           "<title>": "Fix it", "<N>": "3"}


def shell_word(text):
    """The first shell word of `text`, quotes taken off as sh takes them -> the word."""
    word, i = "", 0
    while i < len(text) and not text[i].isspace():
        c = text[i]
        if c == "'":
            end = text.index("'", i + 1)
            word, i = word + text[i + 1:end], end + 1
        elif c == '"':
            end = text.index('"', i + 1)
            word, i = word + text[i + 1:end], end + 1
        elif c == "\\":
            word, i = word + text[i + 1], i + 2
        else:
            word, i = word + c, i + 1
    return word


def forms(text):
    """The request each `$A request` form of the skill queues, with its placeholders
    filled in. The `--from` form describes a worker's, and is not the prompter's."""
    out = []
    for m in FORM.finditer(text):
        word = shell_word(text[m.end():])
        if word == "--from" or word.startswith("<form"):
            continue
        word = re.sub(r"\[[^\]]*\]", "", word)
        # A form in prose is closed by its markdown backtick and a stop.
        word = re.sub(r"<[^>]+>", lambda p: SAMPLES.get(p.group(0), "words"), word)
        out.append(word.rstrip("`.,").strip())
    return out


class PrompterFormsTest(unittest.TestCase):
    def setUp(self):
        with open(SKILL) as fh:
            self.requests = forms(fh.read())

    def test_the_skill_shows_forms(self):
        self.assertGreater(len(self.requests), 10)

    def test_every_form_parses_to_a_known_request(self):
        for text in self.requests:
            with self.subTest(form=text):
                self.assertNotEqual(parse_request(text).verb, "unknown")

    def test_every_approval_names_the_plan_rev(self):
        approves = [text for text in self.requests if text.startswith("approve ")]
        self.assertTrue(approves)
        for text in approves:
            with self.subTest(form=text):
                self.assertRegex(text, r"^approve \S+ rev=\d+")

    def test_the_prompter_can_grant_undecline_tell_and_go_with_words(self):
        parsed = [parse_request(text) for text in self.requests]
        self.assertIn("grant", [r.verb for r in parsed])
        self.assertIn("undecline", [r.verb for r in parsed])
        self.assertIn("tell", [r.verb for r in parsed])
        self.assertTrue(any(r.verb == "go" and r.opts and "instructions" in r.opts
                            for r in parsed))


if __name__ == "__main__":
    unittest.main()
