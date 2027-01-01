"""What the documents and the package metadata say about a release agrees with the package."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

import apexai_devops_sdk

ROOT = Path(__file__).resolve().parents[1]
VERSION = apexai_devops_sdk.__version__


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_every_install_instruction_names_this_version() -> None:
    named = re.findall(r"devops-sdk@v([0-9.]+)\"", _text("README.md"))
    named += re.findall(r"--branch v([0-9.]+) ", _text("README.md"))
    named += re.findall(r"apexai_devops_sdk-([0-9.]+)-py3", _text("README.md"))
    named += re.findall(r"apexai-devops-sdk==([0-9.]+) ", _text("README.md"))
    assert len(named) == 5 and set(named) == {VERSION}, named
    example = _text("examples/compose_monitor/pyproject.toml")
    assert re.findall(r"devops-sdk@v([0-9.]+)\"", example) == [VERSION]


def test_the_changelog_and_the_status_table_name_this_version() -> None:
    released = re.findall(r"^## ([0-9.]+) \([0-9-]{10}\)$", _text("CHANGELOG.md"), flags=re.M)
    assert released[0] == VERSION
    assert f"| **Version** | `{VERSION}`" in _text("README.md")
    assert f"`v{VERSION}`. There is no GitHub release" in _text("README.md")
    assert f"(`v{VERSION}` is current)" in _text("README.md")


def test_the_readme_offers_no_module_the_recommended_tag_lacks() -> None:
    """A module the changelog still calls unreleased is marked so wherever the README names it."""

    unreleased = re.search(r"^## Unreleased$(.*?)^## ", _text("CHANGELOG.md"), flags=re.M | re.S)
    added = re.findall(r"^- `(apexai_devops_sdk\.\w+)`", unreleased[1] if unreleased else "", re.M)
    for line in _text("README.md").splitlines():
        for module in added:
            assert f"`{module}`" not in line or "unreleased" in line.lower(), line


def test_the_classifiers_list_every_python_ci_tests() -> None:
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():
        pytest.skip("not a checkout: a source distribution carries no workflow")
    [matrix] = re.findall(r"python: \[(.+)\]", workflow.read_text(encoding="utf-8"))
    tested = {version.strip(' "') for version in matrix.split(",")}
    project = tomllib.loads(_text("pyproject.toml"))["project"]
    prefix = "Programming Language :: Python :: 3."
    listed = {c.rpartition(" ")[2] for c in project["classifiers"] if c.startswith(prefix)}
    assert listed == tested
