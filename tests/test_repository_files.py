"""Files about the repository itself: the line-ending rules and the pinned test packages."""
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _rules():
    lines = (REPO / ".gitattributes").read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_gitattributes_holds_the_two_rules_and_no_export_rule():
    text = (REPO / ".gitattributes").read_text(encoding="utf-8")
    assert _rules() == ["* text=auto eol=crlf", "*.ico binary"]
    assert not [line for line in text.splitlines() if "export-" in line]


def _binary_suffixes():
    return {rule.split()[0][1:].lower() for rule in _rules()
            if rule.split()[0].startswith("*.") and "binary" in rule.split()[1:]}


def test_every_tracked_file_with_a_nul_byte_has_a_binary_rule():
    listed = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, check=True).stdout
    names = [name for name in listed.decode("utf-8").split("\0") if name]
    assert "LICENSE" in names
    suffixes = _binary_suffixes()
    unruled = [name for name in names
               if (REPO / name).is_file() and b"\0" in (REPO / name).read_bytes()
               and Path(name).suffix.lower() not in suffixes]
    assert unruled == []
    assert ".ico" in suffixes


# --- requirements-ci.txt ------------------------------------------------------------------------

_PACKAGE_LINE = re.compile(r"([A-Za-z0-9._-]+)==([0-9][0-9A-Za-z.]*) --hash=sha256:[0-9a-f]{64}")
_COPIED = ("hidapi", "pillow", "pystray", "six", "packaging")


def _package_lines(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_ci_requirements_are_pinned_with_hashes():
    lines = _package_lines(REPO / "requirements-ci.txt")
    assert lines
    for line in lines:
        assert _PACKAGE_LINE.fullmatch(line), line
    names = [line.split("==")[0].lower() for line in lines]
    assert len(names) == len(set(names))
    assert "pytest" in names


def test_ci_requirements_copy_the_build_files_lines_whole():
    build = {line.split("==")[0].lower(): line for line in _package_lines(REPO / "windows-build" / "requirements-build.txt")}
    ci = {line.split("==")[0].lower(): line for line in _package_lines(REPO / "requirements-ci.txt")}
    for name in _COPIED:
        assert ci[name] == build[name], name


def test_ci_requirements_hold_what_pytest_needs_on_windows():
    names = {line.split("==")[0].lower() for line in _package_lines(REPO / "requirements-ci.txt")}
    assert names == {*_COPIED, "pytest", "colorama", "iniconfig", "pluggy", "pygments"}
