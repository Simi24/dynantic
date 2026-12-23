"""The version is a literal bumped by release-please: it must match the package metadata."""

from importlib.metadata import version

import dynantic


def test_version_matches_the_package():
    assert dynantic.__version__ == version("dynantic")
