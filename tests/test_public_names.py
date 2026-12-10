"""The names a user or Windows sees, and sweeps that pin the rename for good.

The sweeps never spell the names they look for: the old name is a regex, other RGB software's
names come from winutil.RGB_PROGRAMS.
"""
import re
from collections import Counter
from pathlib import Path

from leanrgbcontrol import __version__, catalog, names, winutil

REPO = Path(__file__).resolve().parent.parent
OLD_NAME = re.compile(r"corsair[-_]rgb", re.IGNORECASE)

# Lines that may hold the old name, per file. A file that is not listed may hold none.
ALLOWED = {}

# Published files outside the code, the tests and the build sources; those under "optional" once they exist.
_PUBLISHED = ("README.md", "CHANGELOG.md", "docs/ARCHITECTURE.md", "docs/PROTOCOLS.md", ".gitignore",
              "run-tray.pyw", "config.example.json", "LICENSE")
_PUBLISHED_OPTIONAL = ("SECURITY.md", "CONTRIBUTING.md", ".gitattributes")


def _python_files(*roots):
    for root in roots:
        for path in sorted((REPO / root).rglob("*.py")):
            if "__pycache__" not in path.parts:
                yield path


def _build_files():
    """The build sources in windows-build/ (.py, .spec, .iss, .txt); not licenses/ (third-party texts)."""
    root = REPO / "windows-build"
    for path in sorted(root.rglob("*")):
        parts = path.relative_to(root).parts
        if (path.is_file() and path.suffix in (".py", ".spec", ".iss", ".txt")
                and "__pycache__" not in parts and parts[0] != "licenses"):
            yield path


def public_text_files():
    """Every published text file: the code and tests, the recordings, the build sources, the
    documents, and the files beside them at the top of the tree."""
    yield from _python_files("leanrgbcontrol", "tests")
    yield from sorted((REPO / "tests/golden/recordings").glob("*.json"))
    yield from _build_files()
    for name in _PUBLISHED:
        yield REPO / name
    yield from sorted(REPO.glob("requirements*.txt"))
    for name in _PUBLISHED_OPTIONAL:
        if (REPO / name).is_file():
            yield REPO / name
    yield from sorted((REPO / ".github/workflows").glob("*.yml"))


def _rel(path):
    return path.relative_to(REPO).as_posix()


def test_the_app_name():
    assert names.APP_NAME == "LeanRGBControl"
    assert not hasattr(names, "OLD" + "_APP_NAME")      # built from pieces: a sweep looks for the whole word


def test_the_published_files_are_all_swept():
    rels = {_rel(path) for path in public_text_files()}
    for name in (*_PUBLISHED, "requirements.txt", "leanrgbcontrol/names.py", "tests/test_public_names.py",
                 "windows-build/build.py", ".github/workflows/ci.yml", ".github/workflows/release.yml"):
        assert name in rels, name
    assert any(rel.startswith("tests/golden/recordings/") for rel in rels)
    assert all((REPO / rel).is_file() for rel in rels)


def test_the_old_name_is_nowhere():
    found = Counter()
    for path in public_text_files():
        for line in path.read_text(encoding="utf-8").splitlines():
            if OLD_NAME.search(line):
                found[_rel(path)] += 1
    assert dict(found) == ALLOWED


_IGNORED = ["__pycache__/", "*.pyc", ".venv/", ".pytest_cache/", ".build/", "dist/"]


def test_gitignore_holds_exactly_the_build_and_tool_folders():
    assert (REPO / ".gitignore").read_text(encoding="utf-8").splitlines() == _IGNORED


def test_no_task_or_powershell():
    words = re.compile(r"schtasks|powershell|install-task", re.IGNORECASE)
    hits = []
    for path in _python_files("leanrgbcontrol"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if words.search(line):
                hits.append(f"{_rel(path)}:{number}")
    assert hits == []
    assert not (REPO / "install-task.ps1").exists()


def _squash(text):
    return text.lower().replace(" ", "")


def test_other_rgb_software_named_only_where_allowed():
    software = sorted(name.removesuffix(".exe") for name in winutil.RGB_PROGRAMS)
    tower = next(p.label for p in catalog.PRODUCTS if p.key == "lt100")  # a device name, allowed wherever the device is
    hits = []
    for path in [*_python_files("leanrgbcontrol", "tests"), *_build_files()]:
        rel = _rel(path)
        if rel == "tests/test_winutil.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if rel == "leanrgbcontrol/winutil.py" and line.startswith("RGB_PROGRAMS ="):
                continue
            squashed = _squash(line).replace(_squash(tower), "")
            if any(name in squashed for name in software):
                hits.append(f"{rel}:{number}")
    assert hits == []


def test_other_rgb_software_named_only_where_allowed_in_the_readme():
    software = sorted(name.removesuffix(".exe") for name in winutil.RGB_PROGRAMS)
    tower = next(p.label for p in catalog.PRODUCTS if p.key == "lt100")  # a device name, allowed wherever the device is
    hits, listed = [], []
    for number, line in enumerate((REPO / "README.md").read_text(encoding="utf-8").splitlines(), 1):
        squashed = _squash(line).replace(_squash(tower), "")
        if not any(name in squashed for name in software):
            continue
        if "Close other RGB software first" in line:   # the README's list of other RGB software
            listed.append(number)
        else:
            hits.append(f"README.md:{number}")
    assert hits == []
    assert len(listed) == 1                            # the list is there, once


# Built from pieces, so that this file does not hold what it looks for.
PRIVATE_PATH = re.compile(re.escape("C:" + "\\" + "_DEV"), re.IGNORECASE)
PRIVATE_REPO = re.compile(r"github\.com/[^\s/)]+/corsair[-_]rgb", re.IGNORECASE)
DESIGN_LINK = "super" + "powers/"
FORBIDDEN_WORDS = re.compile(
    r"\b(?:" + "|".join([
        "plug" + "in",
        "port" + "ed",
        "brightness " + "limiter",
        "special " + "function",
        "direct colou?r " + "send",
        "lighting " + "controller",
    ]) + r")s?\b",
    re.IGNORECASE,
)


def test_docs_carry_no_private_traces():
    files = [REPO / name for name in ("README.md", "CHANGELOG.md", "docs/ARCHITECTURE.md", "docs/PROTOCOLS.md")]
    files += list(_python_files("leanrgbcontrol"))
    files += list(_build_files())
    files += sorted((REPO / ".github/workflows").glob("*.yml"))
    hits = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if (PRIVATE_PATH.search(line) or PRIVATE_REPO.search(line) or DESIGN_LINK in line.lower()
                    or FORBIDDEN_WORDS.search(line)):
                hits.append(f"{_rel(path)}:{number}")
    assert hits == []


# Versions before the first public one were private; public documents do not speak of them.
PRIVATE_VERSION = re.compile(r"(?<![\w.])v?0\.[0-9]+\.[0-9]+(?![\w.])")


def test_public_documents_name_no_private_version():
    hits = []
    workflows = [_rel(path) for path in sorted((REPO / ".github/workflows").glob("*.yml"))]
    for name in ("README.md", "CHANGELOG.md", "docs/ARCHITECTURE.md", "docs/PROTOCOLS.md", *workflows):
        for number, line in enumerate((REPO / name).read_text(encoding="utf-8").splitlines(), 1):
            if PRIVATE_VERSION.search(line):
                hits.append(f"{name}:{number}")
    assert hits == []


def test_the_private_version_pattern_knows_a_version_from_other_numbers():
    for text in ("version 0.5.1 did", "back to 0.3.0,", "the 0.2.2 implementation", "(0.4.0)", "tag v0.3.0", "0.10.0"):
        assert PRIVATE_VERSION.search(text), text
    for text in ("firmware 5.13.81", "5.1.135", "set it to 0.5.", "1.0.0", "10.5.1", "scale 0.5", "v1.0.0-rc"):
        assert not PRIVATE_VERSION.search(text), text


def _lines(paths):
    for path in paths:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            yield f"{_rel(path)}:{number}", line


# Built from pieces, so that this file does not hold what it looks for.
NOTE_TO_ONE_PERSON = re.compile(r"\bthe " + "owner" + r"\b|\b" + "owner" + r"'s\b", re.IGNORECASE)
PROCESS_NOTE = re.compile(r"\b" + "rev" + "iew" + r"|\b" + "aud" + "it" + r"|\b" + "task" + r" [0-9]", re.IGNORECASE)
_CODE_SUFFIXES = (".py", ".spec", ".iss", ".txt", ".yml")


def test_the_note_patterns_find_what_they_look_for():
    for text in ("on The " + "Owner" + "'s keyboard", "the " + "owner" + " ruled", "(" + "owner" + "'s ruling)"):
        assert NOTE_TO_ONE_PERSON.search(text), text
    assert not NOTE_TO_ONE_PERSON.search("MessageBoxW(" + "owner" + ", text, title, flags)")
    for text in ("a " + "Rev" + "iew found", "the " + "aud" + "it", "Task" + " 3 of the plan"):
        assert PROCESS_NOTE.search(text), text
    assert not PROCESS_NOTE.search("a background task runs every 5 s")


def test_no_notes_to_one_person():
    hits = [where for where, line in _lines(public_text_files()) if NOTE_TO_ONE_PERSON.search(line)]
    assert hits == []


def test_no_process_notes():
    paths = [path for path in public_text_files() if path.suffix in _CODE_SUFFIXES]
    hits = [where for where, line in _lines(paths) if PROCESS_NOTE.search(line)]
    assert hits == []


def test_the_project_address():
    assert names.PROJECT_URL.startswith("https://github.com/") and names.PROJECT_URL.endswith("/" + names.APP_NAME)
    account = names.PROJECT_URL.split("/")[3]
    address = re.compile(r"github\.com/[^\s/)]+/" + re.escape(names.APP_NAME), re.IGNORECASE)
    wrong, stray = [], []
    for where, line in _lines(public_text_files()):
        for match in address.finditer(line):
            if line[max(0, match.start() - len("https://")):match.end()] != names.PROJECT_URL:
                wrong.append(where)
        if account.lower() in line.replace(names.PROJECT_URL, "").lower():
            stray.append(where)
    assert wrong == []
    assert stray == []
    for name in ("SECURITY.md", "CONTRIBUTING.md"):
        assert (REPO / name).is_file(), name
        assert "@" not in (REPO / name).read_text(encoding="utf-8"), name


def test_the_changelog_heading():
    lines = (REPO / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    heading = next(line for line in lines if line.startswith("## ["))
    assert re.fullmatch(re.escape(f"## [{__version__}] - ") + r"\d{4}-\d{2}-\d{2}", heading), heading
    assert lines[-1] == f"[{__version__}]: {names.PROJECT_URL}/releases/tag/v{__version__}"


def test_the_readme_credits_name_only_the_tested_devices():
    credits = (REPO / "README.md").read_text(encoding="utf-8").split("## Credits", 1)[1]
    assert "on the devices marked tested above" in credits
    assert "on the hardware listed above" not in credits


def test_the_licence_is_mit_and_names_the_project_not_a_person():
    lines = (REPO / "LICENSE").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "MIT License"
    assert lines[2] == f"Copyright (c) 2026 The {names.APP_NAME} contributors"
    assert "(the \"Software\")" in " ".join(lines) and "WITHOUT WARRANTY OF ANY KIND" in " ".join(lines)
