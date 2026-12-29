"""The root .gitattributes must keep Linux-facing files LF-only.

A Windows checkout used to produce CRLF line ends and the image build
failed on the first RUN script; these entries are what a build needs.
"""

import os
import unittest


class TestGitAttributes(unittest.TestCase):
    def setUp(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        with open(os.path.join(root, ".gitattributes")) as f:
            self.rules = {
                parts[0]: set(parts[1:])
                for line in f
                if line.strip() and not line.startswith("#")
                for parts in [line.split()]
            }

    def test_docker_tree_is_lf(self):
        self.assertIn("text", self.rules["docker/**"])
        self.assertIn("eol=lf", self.rules["docker/**"])

    def test_installer_kit_is_lf(self):
        self.assertIn("text", self.rules["installer/**"])
        self.assertIn("eol=lf", self.rules["installer/**"])

    def test_shell_scripts_and_dockerfiles_are_lf(self):
        for pattern in ("*.sh", "Dockerfile", "Dockerfile.*"):
            with self.subTest(pattern=pattern):
                self.assertIn("eol=lf", self.rules[pattern])


if __name__ == "__main__":
    unittest.main()
