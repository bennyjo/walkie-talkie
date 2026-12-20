"""The build tools are pinned: uv.lock holds only what runs, so pyproject.toml pins what builds."""
import os
import re
import tomllib
import unittest

PROJECT = os.path.join(os.path.dirname(__file__), "..", "pyproject.toml")


class BuildToolsTest(unittest.TestCase):
    def test_the_build_tool_and_everything_it_needs_have_one_version_each(self):
        with open(PROJECT, "rb") as f:
            project = tomllib.load(f)
        pins = project["build-system"]["requires"] + project["tool"]["uv"]["build-constraint-dependencies"]
        for pin in pins:
            self.assertRegex(pin, r"^[a-z-]+==[0-9.]+$")
        # What hatchling 1.33.0 needs, and editables for uv's editable install. A newer one may need more, so look
        # again when you change its pin: `uv sync -v` with an empty cache names each one it selects.
        self.assertEqual({re.split("==", pin)[0] for pin in pins},
                         {"hatchling", "editables", "packaging", "pathspec", "pluggy", "tomlkit", "trove-classifiers"})


if __name__ == "__main__":
    unittest.main()
