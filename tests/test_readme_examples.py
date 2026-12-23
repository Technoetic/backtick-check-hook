"""The commands that the documents call blocked, allowed or unchecked get exactly that decision."""
from pathlib import Path
import re
import unittest

from test_bash_quote_guard import g as bash
from test_ps_publish_guard import g as powershell

REPO = Path(__file__).resolve().parents[1]
BLOCKED = {"막는다", "Blocked"}
PASSING = {"통과시킨다", "검사하지 않는다", "Allowed", "Not checked"}


def blocked(shell, command):
    return bool(bash.find_violations(command) if shell == "bash" else powershell.find_problem(command))


class ReadmeExampleTests(unittest.TestCase):
    def test_example_blocks(self):
        for name in ("README.ko.md", "README.en.md"):
            text = (REPO / name).read_text(encoding="utf-8")
            blocks = re.findall(r"<!-- examples:(bash|powershell) -->\n```\1\n(.*?)```", text, re.S)
            self.assertEqual([shell for shell, _ in blocks], ["bash", "powershell"])
            for shell, block in blocks:
                seen = set()
                for line in filter(None, block.splitlines()):
                    if line.startswith("# "):
                        heading = line[2:]
                        self.assertIn(heading, BLOCKED | PASSING)
                        continue
                    seen.add(heading in BLOCKED)
                    with self.subTest(document=name, command=line):
                        self.assertEqual(blocked(shell, line), heading in BLOCKED)
                self.assertEqual(seen, {True, False})

    def test_the_word_said_to_be_blocked_by_chance_is_blocked(self):
        for name, lead in (("README.ko.md", "줄바꿈 뒤의 글이"), ("README.en.md", "happens to form a code word, as in")):
            word = re.search(lead + " `` `([a-z]+) ``", (REPO / name).read_text(encoding="utf-8"))[1]
            with self.subTest(document=name, word=word):
                self.assertTrue(blocked("powershell", f'git commit -m "Results`{word} went up"'))
                self.assertFalse(blocked("powershell", f'git commit -m "Results`n{word} went up"'))

    def test_example_tables(self):
        for name in ("README.md", "README.en.md"):
            text = (REPO / name).read_text(encoding="utf-8")
            table = text.split("<!-- examples:table -->\n", 1)[1].split("\n\n", 1)[0]
            rows = [line.split(" | ") for line in table.splitlines()[2:]]
            self.assertEqual([len(row) for row in rows], [4, 4])
            for row, shell in zip(rows, ("bash", "powershell")):
                for column, cell in enumerate(row[1:]):
                    commands = re.findall(r"`` (.+?) ``", cell)
                    self.assertTrue(commands)
                    for command in commands:
                        with self.subTest(document=name, command=command):
                            self.assertEqual(blocked(shell, command), column == 0)


if __name__ == "__main__":
    unittest.main()
