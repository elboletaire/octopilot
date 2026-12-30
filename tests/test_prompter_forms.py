"""Every `$A request ...` form the prompter's and the epic chat's skills show parses as a
request the engine knows, and each skill shows only the forms that belong to it."""
import os
import re
import unittest

from engine import parse_request

PLUGIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "plugin", "skills")
SKILLS = {name: os.path.join(PLUGIN, name, "SKILL.md") for name in ("prompter", "epic-chat")}
FORM = re.compile(r"\$A request ")
# What a placeholder stands for in a form. Anything else becomes a plain word.
SAMPLES = {"<key>": "owner/repo#7", "<owner/repo>": "owner/repo", "<slug>": "fix-it",
           "<title>": "Fix it", "<N>": "3"}
# The epic chat queues only these; the prompter never queues an approval (the chat does).
EPIC_CHAT_VERBS = {"approve", "tell", "hold", "unhold", "ack", "grant"}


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


class SkillFormsTest(unittest.TestCase):
    def setUp(self):
        self.forms = {}
        for name, path in SKILLS.items():
            with open(path) as fh:
                self.forms[name] = forms(fh.read())

    def test_each_skill_shows_forms(self):
        for name, requests in self.forms.items():
            with self.subTest(skill=name):
                self.assertGreater(len(requests), 3)

    def test_every_form_parses_to_a_known_request(self):
        for name, requests in self.forms.items():
            for text in requests:
                with self.subTest(skill=name, form=text):
                    self.assertNotEqual(parse_request(text).verb, "unknown")

    def test_every_approval_names_the_plan_rev(self):
        approves = [parse_request(text) for text in self.forms["epic-chat"]]
        approves = [req for req in approves if req.verb == "approve"]
        self.assertTrue(approves)
        for req in approves:
            with self.subTest(args=req.args):
                self.assertIsNotNone(req.opts.get("rev"))

    def test_the_epic_chat_queues_only_its_own_forms(self):
        verbs = {parse_request(text).verb for text in self.forms["epic-chat"]}
        self.assertLessEqual(verbs, EPIC_CHAT_VERBS)
        self.assertIn("approve", verbs)

    def test_the_prompter_shows_no_approval(self):
        verbs = {parse_request(text).verb for text in self.forms["prompter"]}
        self.assertNotIn("approve", verbs)

    def test_the_prompter_can_grant_undecline_tell_and_go_with_words(self):
        parsed = [parse_request(text) for text in self.forms["prompter"]]
        self.assertIn("grant", [r.verb for r in parsed])
        self.assertIn("undecline", [r.verb for r in parsed])
        self.assertIn("tell", [r.verb for r in parsed])
        self.assertTrue(any(r.verb == "go" and r.opts and "instructions" in r.opts
                            for r in parsed))


if __name__ == "__main__":
    unittest.main()
