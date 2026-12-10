"""The build sources in windows-build/, read as text or loaded by path; no tool runs, nothing is built.

windows-build/ has a hyphen in its name, so its files are loaded with spec_from_file_location under
private module names, never imported as a package.
"""
import ast
import ctypes
import hashlib
import importlib.util
import os
import re
import runpy
import sys
import time
import zipfile
from collections import namedtuple
from pathlib import Path

import pytest

from leanrgbcontrol import __main__ as cli
from leanrgbcontrol import __version__, names, ui, winutil

REPO = Path(__file__).resolve().parent.parent
BUILD = REPO / "windows-build"
LICENCE_LINE = (REPO / "LICENSE").read_text(encoding="utf-8").splitlines()[2]


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, BUILD / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def buildinfo():
    return _load("lrc_buildinfo", "buildinfo.py")


def _iss():
    return (BUILD / "LeanRGBControl.iss").read_text(encoding="utf-8")


def _iss_lines_without_comments():
    """The .iss lines that are not comments (`;` in the sections, `//` in [Code], `{ }` not used)."""
    return [line for line in _iss().splitlines()
            if line.strip() and not line.lstrip().startswith((";", "//"))]


def _setup_value(key):
    values = [line.split("=", 1)[1].strip() for line in _iss_lines_without_comments()
              if line.split("=", 1)[0].strip() == key]
    assert len(values) == 1, key
    return values[0]


def _section(name):
    """The lines of one [Section] of the .iss, up to the next section."""
    out, inside = [], False
    for line in _iss().splitlines():
        if line.startswith("["):
            inside = line.strip() == f"[{name}]"
            continue
        if inside:
            out.append(line)
    return "\n".join(out)


def _pascal_routine(name):
    """One Pascal routine of [Code], from its heading to the `end;` at the start of a line."""
    code = _section("Code")
    match = re.search(rf"^(?:function|procedure) {name}\b.*?^end;", code, re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group(0)


def _names_source_value(attribute):
    """The value names.py assigns, read from its text: the module's own attributes are patched in tests."""
    tree = ast.parse((REPO / "leanrgbcontrol" / "names.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and [t.id for t in node.targets] == [attribute]:
            return ast.literal_eval(node.value)
    raise AssertionError(attribute)


def _requirements():
    lines = (BUILD / "requirements-build.txt").read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.strip() and not line.lstrip().startswith("#")]


# --- buildinfo and the notices ------------------------------------------------------------------

def test_excludes_hold_the_tools_and_tests(buildinfo):
    for name in ("leanrgbcontrol.onboard", "leanrgbcontrol.storetrial", "tests", "pytest", "_pytest"):
        assert name in buildinfo.EXCLUDES
    assert buildinfo.PLAIN_FILE_PACKAGES == ("pystray",)


def _third_party_imports():
    found = set()
    for path in sorted((REPO / "leanrgbcontrol").glob("*.py")):     # not onboard/, storetrial/
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                tops = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                tops = [node.module.split(".")[0]]
            else:
                continue
            found.update(t for t in tops if t not in sys.stdlib_module_names and t != "leanrgbcontrol")
    return found


def test_every_third_party_import_of_the_app_is_in_the_notices(buildinfo):
    imports = _third_party_imports()
    assert imports == {"hid", "PIL", "pystray"}
    for module in imports | {"six"}:
        assert [n.name for n in buildinfo.NOTICES if module in n.modules], module
    assert {"python", "tcl-tk"} <= {n.name for n in buildinfo.NOTICES}


def test_notices_name_the_required_files(buildinfo):
    by_name = {n.name: n for n in buildinfo.NOTICES}
    assert by_name["pystray"].files == ("COPYING.LGPL", "COPYING")
    assert by_name["pystray"].licence == "LGPL-3.0-only"
    assert by_name["hidapi"].licence == "BSD"
    header = (BUILD / "notices-header.txt").read_text(encoding="utf-8")
    assert "under the GNU Lesser General Public License, version 3" in header
    assert "https://github.com/moses-palmer/pystray" in header
    assert "Portions of this software are copyright" in header and "The FreeType Project" in header
    assert "This software is based in part on the work of the Independent JPEG Group." in header
    flowed = " ".join(header.split())                       # the header's lines are wrapped
    assert "software developed by the University of California, Berkeley" in flowed     # the TIFF library's LZW code
    assert "bootloader exception" in header
    # PyInstaller's start-up scripts (run-time hooks) are in both programs and are under the Apache
    # License 2.0, which asks that a copy of the licence goes with them.
    assert by_name["pyinstaller"].files == ("licenses/COPYING.txt",)
    assert "Apache License, version 2.0" in flowed and "asks for no notice" not in flowed
    pinned = dict(re.match(r"([^=\s]+)==(\S+)", line).groups() for line in _requirements())
    for notice in buildinfo.NOTICES:
        if notice.name in pinned:
            assert notice.version == pinned[notice.name], notice.name


# The HID C library's own licence files at its tag hidapi-0.15.0, by git blob id (the release's
# LICENSE.txt and LICENSE-bsd.txt, copied verbatim into windows-build/licenses/).
HIDAPI_C_BLOBS = {"LICENSE.txt": ("e1676d4c42d6d58af863c64fbe02e88186f6cae3", 530),
                  "LICENSE-bsd.txt": ("538cdf95cf63e6f8fab8e9c4c7222a35357b4ce1", 1534)}
FREETYPE_CREDIT = ("Portions of this software are copyright © 2026 The FreeType Project "
                   "(https://freetype.org).  All rights reserved.")


def _blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_notices_cover_python_and_the_hid_library(buildinfo):
    by_name = {n.name: n for n in buildinfo.NOTICES}
    assert buildinfo.PYTHON_DOC_SECTION == "Licenses and Acknowledgements for Incorporated Software"
    assert by_name["python"].files == ("LICENSE.txt", buildinfo.PYTHON_LICENSE_PAGE)
    assert by_name["hidapi-c-library"].files == ("windows-build/licenses/hidapi-c-library.txt",)
    assert by_name["hidapi-c-library"].version == by_name["hidapi"].version == "0.15.0"
    # One header line, an empty line, LICENSE.txt, an empty line, LICENSE-bsd.txt.
    text = (REPO / "windows-build" / "licenses" / "hidapi-c-library.txt").read_bytes().replace(b"\r\n", b"\n")
    header, body = text.split(b"\n\n", 1)
    assert b"\n" not in header and b"0.15.0" in header and b"hidapi-0.15.0" in header
    (choice_id, choice_size), (bsd_id, bsd_size) = HIDAPI_C_BLOBS["LICENSE.txt"], HIDAPI_C_BLOBS["LICENSE-bsd.txt"]
    assert len(body) == choice_size + 1 + bsd_size
    assert _blob_id(body[:choice_size]) == choice_id
    assert body[choice_size:choice_size + 1] == b"\n"
    assert _blob_id(body[choice_size + 1:]) == bsd_id


def test_notices_header_has_the_freetype_credit_and_no_gap():
    header = (BUILD / "notices-header.txt").read_text(encoding="utf-8")
    assert "[FILL IN" not in header
    assert " ".join(FREETYPE_CREDIT.split()) in " ".join(header.split())


def test_versions_agree():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert re.search(r"Current version: \*\*(.+?)\*\*", readme).group(1) == __version__
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## \[(.+?)\]", changelog, re.MULTILINE).group(1) == __version__
    for line in _iss_lines_without_comments():
        assert not re.search(r"\d+\.\d+\.\d+", line), line
    text = _iss()
    assert re.search(r"^#ifndef AppVersion\s*\n\s*#error", text, re.MULTILINE)


@pytest.mark.parametrize("exe, description", [
    ("LeanRGBControl.exe", "LeanRGBControl"),
    ("LeanRGBControl-cli.exe", "LeanRGBControl command line"),
])
def test_version_resource_names_only_the_project(buildinfo, exe, description):
    tree = ast.parse(buildinfo.version_info_text("1.0.0", exe, description), mode="eval")
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    fixed = next(c for c in calls if isinstance(c.func, ast.Name) and c.func.id == "FixedFileInfo")
    keywords = {k.arg: ast.literal_eval(k.value) for k in fixed.keywords if k.arg in ("filevers", "prodvers")}
    assert keywords == {"filevers": (1, 0, 0, 0), "prodvers": (1, 0, 0, 0)}
    strings = [tuple(ast.literal_eval(a) for a in c.args) for c in calls
               if isinstance(c.func, ast.Name) and c.func.id == "StringStruct"]
    assert dict(strings) == {
        "CompanyName": "LeanRGBControl",
        "FileDescription": description,
        "FileVersion": "1.0.0.0",
        "LegalCopyright": "Copyright (c) 2026 The LeanRGBControl contributors",
        "OriginalFilename": exe,
        "ProductName": "LeanRGBControl",
        "ProductVersion": "1.0.0",
    }
    assert len(strings) == 7
    assert dict(strings)["LegalCopyright"] == LICENCE_LINE
    with pytest.raises(ValueError):
        buildinfo.version_info_text("1.0", exe, description)


# --- the installer script -----------------------------------------------------------------------

def test_installer_script_pins():
    assert _setup_value("PrivilegesRequired") == "lowest"
    assert "PrivilegesRequiredOverridesAllowed" not in _iss()
    assert _setup_value("AppId") == "{{5AFC9B6E-D0B8-4C5E-A0EC-12B03E866F85}"
    assert _setup_value("AppPublisher") == "LeanRGBControl"
    assert _setup_value("AppCopyright") == LICENCE_LINE
    version_info = [line.split("=", 1) for line in _iss_lines_without_comments() if line.startswith("VersionInfo")]
    assert version_info
    for key, value in version_info:
        if key.endswith("Version"):              # the numbers, from the build script's /DAppVersion=
            assert value == "{#AppVersion}", key
        else:
            assert value in ("LeanRGBControl", LICENCE_LINE), key
    assert _setup_value("CloseApplications") == "no"
    assert _setup_value("DisableDirPage") == "yes"
    assert _setup_value("DefaultDirName") == r"{autopf}\LeanRGBControl"
    assert _setup_value("ArchitecturesAllowed") == "x64compatible"
    assert _setup_value("ArchitecturesInstallIn64BitMode") == "x64compatible"
    assert _setup_value("MinVersion") == "10.0"
    assert '"{app}\\_internal"' in _section("InstallDelete")
    assert '"{app}\\_internal"' in _section("UninstallDelete")
    shortcut = [line for line in _section("Icons").splitlines() if '"{autoprograms}\\LeanRGBControl"' in line]
    assert len(shortcut) == 1
    assert 'AppUserModelID: "LeanRGBControl.Tray"' in shortcut[0]
    assert ui.APP_USER_MODEL_ID == "LeanRGBControl.Tray"
    url_keys = sorted(line.split("=", 1)[0].strip() for line in _iss_lines_without_comments()
                      if re.match(r"\s*\w*URL\s*=", line, re.IGNORECASE))
    assert url_keys == ["AppPublisherURL", "AppSupportURL", "AppUpdatesURL"]
    assert "http" not in _iss().lower()                 # the address comes from the build script's /DAppURL=


def test_installer_links_are_the_project_address(buildinfo):
    assert buildinfo.PROJECT_URL == _names_source_value("PROJECT_URL")
    assert re.search(r"^#ifndef AppURL\s*\n\s*#error", _iss(), re.MULTILINE)
    assert _setup_value("AppPublisherURL") == "{#AppURL}"
    assert _setup_value("AppSupportURL") == "{#AppURL}/issues"
    assert _setup_value("AppUpdatesURL") == "{#AppURL}/releases"


def test_the_folder_readme_names_the_project_page(buildinfo):
    lines = (BUILD / "README.txt").read_text(encoding="utf-8").splitlines()
    assert f"Project page: {buildinfo.PROJECT_URL}" in lines


def test_installer_mutexes_are_the_apps_names():
    expected = f"{_names_source_value('INSTANCE_MUTEX')},{_names_source_value('COMMAND_MUTEX')}"
    assert _setup_value("AppMutex") == expected
    messages = _section("Messages")
    for key in ("SetupAppRunningError", "UninstallAppRunningError"):
        value = next(line.split("=", 1)[1] for line in messages.splitlines() if line.startswith(key + "="))
        assert value.startswith("A copy of LeanRGBControl is running."), key


def test_installer_removes_only_its_own_run_value():
    code = _section("Code")
    assert winutil.RUN_KEY in code
    assert f"'{winutil.RUN_VALUE}'" in code
    assert r"Explorer\StartupApproved\Run" in code
    assert "CompareText" in code
    assert "'\"' + ExpandConstant('{app}\\LeanRGBControl.exe') + '\" tray'" in code
    assert "usUninstall" in _pascal_routine("CurUninstallStepChanged")


def test_installer_asks_before_deleting_settings():
    routine = _pascal_routine("CurUninstallStepChanged")
    for text in ("usPostUninstall", "UninstallSilent", "MB_DEFBUTTON2", r"{localappdata}\LeanRGBControl"):
        assert text in routine, text


def test_installer_refuses_elevation_and_long_paths(buildinfo):
    routine = _pascal_routine("InitializeSetup")
    assert "IsAdmin" in routine
    assert "Run the setup without ''Run as administrator''. LeanRGBControl installs for your own account." in routine
    # No constant is expanded here: the documentation does not say which are known this early. The
    # folder and its length are checked in PrepareToInstall (test_installer_folder_is_fixed).
    assert "ExpandConstant" not in routine and "{" not in routine
    assert f"Length(Folder) > {buildinfo.MAX_INSTALL_DIR}" in _pascal_routine("PrepareToInstall")
    tasks = [line for line in _section("Tasks").splitlines() if line.startswith("Name:")]
    assert len(tasks) == 1 and "Check: not IsUpgrade" in tasks[0]
    upgrade = _pascal_routine("IsUpgrade")
    assert "HKCU" in upgrade
    assert re.search(r"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\"
                     r"\{5AFC9B6E-D0B8-4C5E-A0EC-12B03E866F85\}_is1", _section("Code"))
    assert "UninstallKey" in upgrade


def test_path_limits_fit_windows(buildinfo):
    assert buildinfo.MAX_INSTALL_DIR + 1 + buildinfo.MAX_RELATIVE_PATH < 260
    longest = 1 + buildinfo.MAX_INSTALL_DIR + len("\\LeanRGBControl.exe\" tray")
    assert longest == 176 <= winutil.RUN_COMMAND_LIMIT


# --- the installer script, read by section and by Pascal block ----------------------------------
#
# These checks pin where the dangerous lines sit, not only that they exist: a line moved to another
# section or out of its branch fails. Each check also runs against broken copies of the script
# (_BROKEN below) and must fail on every one of them.

def _iss_sections(text):
    """{section name: [stripped lines]} of an .iss text, blank and comment lines left out.

    `;` starts a comment line in the sections, `//` in [Code]. Lines before the first header (the
    preprocessor's) go under "". A section named twice fails.
    """
    sections, current = {"": []}, ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("//" if current == "Code" else ";"):
            continue
        header = re.fullmatch(r"\[(\w+)\]", stripped)
        if header:
            current = header.group(1)
            assert current.lower() not in {name.lower() for name in sections}, current
            sections[current] = []
            continue
        sections[current].append(stripped)
    return sections


def _iss_directives(lines):
    """[Setup] lines as {key: value}; a key set twice fails."""
    out = {}
    for line in lines:
        key, value = (part.strip() for part in line.split("=", 1))
        assert key.lower() not in {k.lower() for k in out}, key
        out[key] = value
    return out


def _iss_entry(line):
    """One entry line, `Name: "x"; Flags: a b`, as {parameter: value} with the quotes removed."""
    params = {}
    for part in re.findall(r'(?:[^;"]|"[^"]*")+', line):
        if not part.strip():
            continue
        key, value = (piece.strip() for piece in part.split(":", 1))
        assert key not in params, key
        params[key] = value[1:-1] if value.startswith('"') else value
    return params


Statement = namedtuple("Statement", "routine text conditions")
_UNSUPPORTED = re.compile(r"(?i)^(?:case|try|repeat|while|for|with|goto|asm)\b|\bthen\s+\S|\bdo\b")


def _pascal_statements(code_lines):
    """Every statement in the routines of [Code], with the conditions that must hold for it to run.

    Written for this script's own style: one statement or keyword per line; `if C then` alone on
    its line, followed by `begin` or one statement; `else if C then`; `else`; `begin`/`end` nesting.
    A branch of an `else` carries `not (C)` of every condition of its chain. Anything else (case,
    try, loops, a statement after `then` on the same line, an `if` as the lone statement of a
    branch) fails, so that a change of style shows up here instead of slipping past the checks.
    """
    out, routine, frames = [], None, []
    pending = chain = None
    for line in code_lines:
        text = re.sub(r"\s+", " ", line.strip())
        heading = re.match(r"(?:function|procedure) (\w+)", text)
        if not frames:
            if heading:
                assert routine is None, f"{text}: {routine} has no body"
                routine = heading.group(1)
            elif text == "begin":
                assert routine, "begin outside a routine"
                frames, pending, chain = [([], None)], None, None
            continue                                  # const, var and their declarations
        assert not heading, f"{text}: a routine inside {routine}"
        assert not _UNSUPPORTED.search(text), f"{routine}: unsupported form: {text}"
        base = frames[-1][0]
        branch = re.fullmatch(r"(else )?if (.+) then", text)
        if branch:
            assert pending is None, f"{routine}: an if as the lone statement of a branch: {text}"
            if branch.group(1):
                assert chain, f"{routine}: else without if: {text}"
                pending = base + [f"not ({c})" for c in chain] + [branch.group(2)]
                chain = chain + [branch.group(2)]
            else:
                pending, chain = base + [branch.group(2)], [branch.group(2)]
        elif text == "else":
            assert chain and pending is None, f"{routine}: else without if"
            pending, chain = base + [f"not ({c})" for c in chain], None
        elif text == "begin":
            # The chain of the enclosing level is kept for an `else` after this block's `end`.
            frames.append((pending if pending is not None else list(base), chain if pending is not None else None))
            pending = chain = None
        elif text in ("end", "end;"):
            assert pending is None, f"{routine}: end right after then/else"
            _, outer_chain = frames.pop()
            chain = outer_chain if text == "end" else None         # `;` closes the if, as in Pascal
            if not frames:
                routine = None
        else:
            out.append(Statement(routine, text, pending if pending is not None else list(base)))
            # A lone branch without `;` may be followed by `else`; anything else ends the chain.
            chain = chain if pending is not None and not text.endswith(";") else None
            pending = None
    assert not frames and routine is None, "unclosed routine"
    return out


def _statements(text):
    return _pascal_statements(_iss_sections(text)["Code"])


def _check_settings_delete_only_on_yes(text):
    """The settings folder is deleted at one place: after the user's Yes, never in a silent uninstall."""
    deletes = [s for s in _statements(text) if re.search(r"\b(?:DelTree|DeleteFile|RemoveDir|DelayDeleteFile)\b", s.text)]
    assert [s.text for s in deletes] == ["DelTree(Settings, True, True, True);"]
    delete = deletes[0]
    assert delete.routine == "CurUninstallStepChanged"
    assert "CurUninstallStep = usPostUninstall" in delete.conditions
    assert "(not UninstallSilent) and DirExists(Settings)" in delete.conditions
    asked = [c for c in delete.conditions if c.startswith("SuppressibleMsgBox('Also delete your settings")]
    assert len(asked) == 1 and asked[0].endswith("MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES"), delete.conditions
    assert not any("IDYES" in c or "UninstallSilent" in c for c in delete.conditions if c.startswith("not "))
    settings = [s for s in _statements(text) if s.text.startswith("Settings :=")]
    assert [s.text for s in settings] == [r"Settings := ExpandConstant('{localappdata}\LeanRGBControl');"]


def _check_run_value_delete_only_for_this_copy(text):
    """The Run value and Task Manager's mark are deleted only when the value starts this installed copy."""
    statements = _statements(text)
    deletes = [s for s in statements if s.text.startswith("RegDelete")]
    assert [s.text for s in deletes] == ["RegDeleteValue(HKCU, RunKey, RunValue);",
                                         "RegDeleteValue(HKCU, ApprovedKey, RunValue);"]
    compared = "CompareText(Command, '\"' + ExpandConstant('{app}\\LeanRGBControl.exe') + '\" tray') = 0"
    for delete in deletes:
        assert delete.routine == "RemoveOwnRunValue"
        assert delete.conditions == ["RegQueryStringValue(HKCU, RunKey, RunValue, Command)", compared], delete
    calls = [s for s in statements if re.match(r"RemoveOwnRunValue\b", s.text)]
    assert [(s.routine, s.conditions) for s in calls] == [("CurUninstallStepChanged", ["CurUninstallStep = usUninstall"])]
    assert not [s for s in statements if s.text.startswith("RegWrite")]


def _check_sections(text):
    """The two delete sections hold only their entries; nothing that writes the registry or runs as someone else."""
    sections = _iss_sections(text)
    internal = 'Type: filesandordirs; Name: "{app}\\_internal"'
    assert sections.get("InstallDelete") == [internal]
    assert sections.get("UninstallDelete") == [internal, 'Type: dirifempty; Name: "{app}"']
    assert not {"registry", "uninstallrun"} & {name.lower() for name in sections}
    everything = "\n".join(line for lines in sections.values() for line in lines).lower()
    for word in ("runascurrentuser", "shellexec", "privilegesrequiredoverridesallowed"):
        assert word not in everything, word


def _check_run_entries(text):
    """Neither [Run] entry can stop a silent install: both skip it."""
    entries = [_iss_entry(line) for line in _iss_sections(text)["Run"]]
    assert len(entries) == 2
    autostart = [e for e in entries if e.get("Parameters") == "autostart on"]
    start_now = [e for e in entries if "Parameters" not in e]
    assert len(autostart) == 1 and len(start_now) == 1
    for entry in entries:
        assert entry["Filename"] == r"{app}\LeanRGBControl.exe"
    assert autostart[0]["Tasks"] == "startwithwindows"
    assert set(autostart[0]["Flags"].split()) == {"waituntilterminated", "skipifsilent"}
    assert start_now[0]["Description"] == "Start LeanRGBControl now"
    assert set(start_now[0]["Flags"].split()) == {"postinstall", "nowait", "skipifsilent"}


def _check_folder_is_fixed(text):
    """Neither /DIR= nor an earlier install's folder can move {app}: setup refuses any other folder."""
    setup = _iss_directives(_iss_sections(text)["Setup"])
    assert setup.get("UsePreviousAppDir") == "no"
    assert setup.get("DisableDirPage") == "yes"
    assert setup.get("DefaultDirName") == r"{autopf}\LeanRGBControl"
    assert "function PrepareToInstall(var NeedsRestart: Boolean): String;" in _iss_sections(text)["Code"]
    body = [(s.text, s.conditions) for s in _statements(text) if s.routine == "PrepareToInstall"]
    other = "CompareText(Folder, ExpandConstant('{autopf}\\LeanRGBControl')) <> 0"
    too_long = "Length(Folder) > 150"
    assert body == [
        ("Result := '';", []),
        ("Folder := ExpandConstant('{app}');", []),
        ("Result := 'LeanRGBControl installs into its own folder in your account; use the zip for another folder.';",
         [other]),
        ("Exit;", [other]),
        ("Result := 'LeanRGBControl would be installed in ' + Folder + ', which is longer than 150 characters. "
         "Use the zip instead, extracted into a shorter folder.';", [too_long]),
        ("Exit;", [too_long]),
    ], body


_ISS_CHECKS = {
    "settings": _check_settings_delete_only_on_yes,
    "run value": _check_run_value_delete_only_for_this_copy,
    "sections": _check_sections,
    "run entries": _check_run_entries,
    "folder": _check_folder_is_fixed,
}

# (check, text in the script, its replacement): each copy breaks what the check pins.
_BROKEN = [
    ("settings", "= IDYES then", "= IDNO then"),
    ("settings", "(not UninstallSilent) and DirExists(Settings)", "DirExists(Settings)"),
    ("settings", "IDYES then\n        DelTree(Settings, True, True, True);\n    end;",
     "IDYES then\n        Exit;\n      DelTree(Settings, True, True, True);\n    end;"),
    ("settings", "IDYES then\n        DelTree(", "IDYES then\n        Exit\n      else\n        DelTree("),
    ("settings", "  if CurUninstallStep = usUninstall then\n    RemoveOwnRunValue\n",
     "  DelTree(ExpandConstant('{app}'), True, True, True);\n  if CurUninstallStep = usUninstall then\n"
     "    RemoveOwnRunValue\n"),
    ("run value", "      RegDeleteValue(HKCU, ApprovedKey, RunValue);\n    end;",
     "    end;\n    RegDeleteValue(HKCU, ApprovedKey, RunValue);"),
    ("run value", "+ '\" tray') = 0 then", "+ '\" tray') <> 0 then"),
    ("run value", "  if CurUninstallStep = usUninstall then\n    RemoveOwnRunValue\n  else if",
     "  RemoveOwnRunValue;\n  if CurUninstallStep = usUninstall then\n    Exit\n  else if"),
    ("sections", 'Type: filesandordirs; Name: "{app}\\_internal"\n\n[Files]',
     'Type: filesandordirs; Name: "{app}\\_internal"\nType: filesandordirs; Name: "{app}"\n\n[Files]'),
    ("sections", 'Type: dirifempty; Name: "{app}"', 'Type: filesandordirs; Name: "{localappdata}"'),
    ("sections", "[Code]", '[Registry]\nRoot: HKCU; Subkey: "Software\\x"; Flags: uninsdeletekey\n\n[Code]'),
    ("sections", "[Code]", '[UninstallRun]\nFilename: "{app}\\LeanRGBControl.exe"; Parameters: "autostart off"\n\n[Code]'),
    ("sections", "PrivilegesRequired=lowest", "PrivilegesRequired=lowest\nPrivilegesRequiredOverridesAllowed=dialog"),
    ("sections", "Flags: postinstall nowait skipifsilent", "Flags: postinstall nowait skipifsilent runascurrentuser"),
    ("sections", "Flags: postinstall nowait skipifsilent", "Flags: postinstall nowait skipifsilent shellexec"),
    ("run entries", "Flags: waituntilterminated skipifsilent", "Flags: waituntilterminated"),
    ("run entries", "Flags: postinstall nowait skipifsilent", "Flags: postinstall nowait"),
    ("run entries", "Flags: postinstall nowait skipifsilent", "Flags: postinstall skipifsilent"),
    ("folder", "UsePreviousAppDir=no", "UsePreviousAppDir=yes"),
    ("folder", "UsePreviousAppDir=no\n", ""),
    ("folder", "LeanRGBControl')) <> 0 then", "LeanRGBControl')) = 0 then"),
    ("folder", "Folder := ExpandConstant('{app}');", "Folder := ExpandConstant('{autopf}\\LeanRGBControl');"),
    ("folder", "for another folder.';\n    Exit;", "for another folder.';"),
    ("folder", "function PrepareToInstall(var NeedsRestart: Boolean): String;",
     "function PrepareToInstallLater(var NeedsRestart: Boolean): String;"),
]


@pytest.mark.parametrize("name", sorted(_ISS_CHECKS))
def test_installer_script_passes_its_placement_checks(name):
    _ISS_CHECKS[name](_iss())


@pytest.mark.parametrize("name, old, new", _BROKEN)
def test_installer_placement_checks_fail_on_a_broken_copy(name, old, new):
    text = _iss()
    assert text.count(old) == 1, old
    with pytest.raises(AssertionError):
        _ISS_CHECKS[name](text.replace(old, new))


def test_installer_reader_refuses_forms_it_does_not_follow():
    code = ["procedure P;", "begin", "  if A then DelTree(X, True, True, True);", "end;"]
    with pytest.raises(AssertionError, match="unsupported"):
        _pascal_statements(code)
    nested = ["procedure P;", "begin", "  if A then", "    if B then", "      Exit;", "end;"]
    with pytest.raises(AssertionError, match="lone statement"):
        _pascal_statements(nested)
    plain = ["procedure P;", "var", "  X: String;", "begin", "  if A then", "  begin", "    Y;", "  end", "  else",
             "    Z;", "  W;", "end;"]
    assert [(s.text, s.conditions) for s in _pascal_statements(plain)] == [
        ("Y;", ["A"]), ("Z;", ["not (A)"]), ("W;", [])]


# --- other sources ------------------------------------------------------------------------------

def test_icon_file_has_every_size():
    from PIL import Image
    with Image.open(REPO / "assets" / "LeanRGBControl.ico") as icon:
        sizes = {width for width, _ in icon.info["sizes"]}
    assert {16, 24, 32, 48, 64, 128, 256} <= sizes


def test_build_folders_are_ignored():
    lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".build/" in lines and "dist/" in lines


def _calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name]


def _keyword(call, name):
    values = [k.value for k in call.keywords if k.arg == name]
    assert len(values) == 1, name
    return values[0]


def test_spec_builds_two_programs_in_one_folder():
    text = (BUILD / "LeanRGBControl.spec").read_text(encoding="utf-8")
    tree = ast.parse(text)
    analyses = _calls(tree, "Analysis")
    assert len(analyses) == 2
    for analysis in analyses:
        assert "buildinfo.EXCLUDES" in ast.unparse(_keyword(analysis, "excludes"))
        assert "buildinfo.PLAIN_FILE_PACKAGES" in ast.unparse(_keyword(analysis, "module_collection_mode"))
    exes = _calls(tree, "EXE")
    assert sorted(ast.literal_eval(_keyword(e, "console")) for e in exes) == [False, True]
    for exe in exes:
        assert ast.literal_eval(_keyword(exe, "upx")) is False
        assert "LeanRGBControl.ico" in ast.unparse(_keyword(exe, "icon"))
        _keyword(exe, "version")
    collects = _calls(tree, "COLLECT")
    assert len(collects) == 1
    assert ast.literal_eval(_keyword(collects[0], "name")) == "LeanRGBControl"
    assert "onefile" not in text.lower()


@pytest.mark.parametrize("script, entry", [("entry_window.py", "main_window"), ("entry_console.py", "main_console")])
def test_entry_scripts_turn_off_bytecode_first(monkeypatch, script, entry):
    path = BUILD / script
    body = ast.parse(path.read_text(encoding="utf-8")).body
    assert isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)       # the docstring
    assert ast.unparse(body[1]) == "import sys"
    assert ast.unparse(body[2]) == "sys.dont_write_bytecode = True"
    for node in body[:3]:
        assert "leanrgbcontrol" not in ast.unparse(node)
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)    # restored afterwards
    got = []
    monkeypatch.setattr(cli, entry, lambda argv: got.append(argv) or 7)
    monkeypatch.setattr(sys, "argv", [str(path), "list", "--x"])
    with pytest.raises(SystemExit) as stop:
        runpy.run_path(str(path), run_name="__main__")
    assert stop.value.code == 7
    assert got == [["list", "--x"]]
    assert sys.dont_write_bytecode is True


def test_exe_names_agree_with_the_app(buildinfo):
    assert buildinfo.WINDOW_EXE == names.WINDOW_EXE
    assert buildinfo.CONSOLE_EXE == names.CONSOLE_EXE
    assert buildinfo.APP_NAME == names.APP_NAME


def test_requirements_are_pinned_with_hashes():
    lines = _requirements()
    for line in lines:
        assert re.fullmatch(r"[a-z0-9-]+==[0-9.]+ --hash=sha256:[0-9a-f]{64}", line.strip()), line
    assert sorted(line.split("==")[0] for line in lines) == sorted([
        "altgraph", "packaging", "pefile", "pyinstaller", "pyinstaller-hooks-contrib", "pywin32-ctypes",
        "setuptools", "hidapi", "pillow", "pystray", "six"])


# --- build.py: helpers, with every tool, git and the environment faked -------------------------

@pytest.fixture(scope="module")
def build():
    return _load("lrc_build", "build.py")


def _write(path, data=b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def _clean_folder(root):
    folder = root / "LeanRGBControl"
    for name in ("LeanRGBControl.exe", "LeanRGBControl-cli.exe", "README.txt", "LICENSE.txt",
                 "THIRD-PARTY-NOTICES.txt", "_internal/pystray/__init__.py", "_internal/pystray/_win32.py",
                 "_internal/PIL/_imaging.cp313-win_amd64.pyd", "_internal/hid.cp313-win_amd64.pyd",
                 "_internal/_tkinter.pyd", "_internal/python313.dll", "_internal/_tcl_data/init.tcl"):
        _write(folder / name, b"x")
    return folder


def test_sums_file_format(build, tmp_path):
    b = _write(tmp_path / "b.zip", b"bee")
    a = _write(tmp_path / "a-setup.exe", b"ay")
    text = build.sums_text([b, a])
    assert text == (f"{hashlib.sha256(b'ay').hexdigest()}  a-setup.exe\n"
                    f"{hashlib.sha256(b'bee').hexdigest()}  b.zip\n")


def test_zip_is_the_same_twice(build, tmp_path):
    folder = tmp_path / "LeanRGBControl"
    _write(folder / "b.txt", "two")
    _write(folder / "_internal" / "a.bin", b"\x00\x01")
    _write(folder / "A.exe", b"MZ")
    epoch = 1765400000
    first, second = tmp_path / "1.zip", tmp_path / "2.zip"
    build.write_zip(folder, first, epoch)
    os.utime(folder / "b.txt", (epoch + 99, epoch + 99))       # file times do not matter
    build.write_zip(folder, second, epoch)
    assert first.read_bytes() == second.read_bytes()
    with zipfile.ZipFile(first) as archive:
        infos = archive.infolist()
    names_ = [i.filename for i in infos]
    assert names_ == sorted(names_)
    assert set(names_) == {"LeanRGBControl/A.exe", "LeanRGBControl/_internal/a.bin", "LeanRGBControl/b.txt"}
    assert all(i.date_time == time.gmtime(epoch)[:6] for i in infos)


@pytest.mark.parametrize("plant, named", [
    ("_internal/leanrgbcontrol/onboard/x.py", "onboard"),
    ("_internal/leanrgbcontrol/storetrial/x.py", "storetrial"),
    ("_internal/tests/x.py", "tests"),
    ("_internal/config.json", "config.json"),
    ("_internal/PIL/__pycache__/x.pyc", "__pycache__"),
    ("_internal/" + "d" * 40 + "/" + "f" * 50, "d" * 40),             # 10 + 41 + 50 = 101 characters
    ("-_internal/pystray/__init__.py", "pystray"),                    # "-": the file is removed
])
def test_folder_check_refuses(build, tmp_path, plant, named):
    folder = _clean_folder(tmp_path)
    if plant.startswith("-"):
        (folder / plant[1:]).unlink()
    else:
        _write(folder / plant, b"x")
        if "d" * 40 in plant:
            assert len(str((folder / plant).relative_to(folder))) == 101
    problems = build.check_folder(folder)
    assert problems and any(named in p for p in problems), problems


def test_folder_check_accepts_a_clean_folder(build, tmp_path):
    folder = _clean_folder(tmp_path)
    _write(folder / "_internal" / ("d" * 40) / ("f" * 49), b"x")          # 100 characters: allowed
    assert build.check_folder(folder) == []


def test_build_refuses_a_dirty_tree(build, tmp_path, capsys):
    calls = []

    def git(args):
        calls.append(("git", tuple(args)))
        if args[:2] == ["status", "--porcelain"]:
            return " M x\n"
        raise AssertionError("git called after the refusal")

    def run(*args, **kwargs):
        calls.append(("run", args))
        raise AssertionError("a tool ran after the refusal")

    repo = tmp_path / "repo"
    repo.mkdir()
    ctx = build.Context(repo=repo, git=git, run=run, environ={}, python=sys.executable,
                        python_info=build.python_info())
    assert build.main(["build"], ctx) != 0
    assert calls == [("git", ("status", "--porcelain"))]
    assert "not clean" in capsys.readouterr().err
    assert list(repo.iterdir()) == []                       # no .build, no dist


REPO_PATH = r"Q:\work\some-repo"


def _private_needles(build):
    return build.private_needles({"USERPROFILE": r"Q:\Profiles\tester", "USERNAME": "tester", "USERDOMAIN": "HOUSE"},
                                 Path(REPO_PATH))


def test_private_scan_finds_a_planted_path_in_utf8_text(build, tmp_path):
    folder = _clean_folder(tmp_path)
    _write(folder / "README.txt", f"see {REPO_PATH.upper()}\\x for this")
    hits = build.scan_private([folder], _private_needles(build))
    assert len(hits) == 1 and "README.txt" in hits[0] and "utf-8" in hits[0]
    assert REPO_PATH.lower() not in hits[0].lower()                   # a hit names the form, not the text


def test_private_scan_finds_a_planted_path_in_utf16_inside_a_binary(build, tmp_path):
    folder = _clean_folder(tmp_path)
    _write(folder / "_internal" / "x.pyd", b"MZ\x00\x90" + REPO_PATH.replace("\\", "/").encode("utf-16-le") + b"\xff")
    hits = build.scan_private([folder], _private_needles(build))
    assert len(hits) == 1 and "x.pyd" in hits[0] and "utf-16-le" in hits[0]


def test_private_scan_finds_a_planted_path_in_an_archive_entry(build, tmp_path):
    dump = tmp_path / "archives"
    _write(dump / "LeanRGBControl.exe" / "toc.txt", "0\tpyz\t0\tleanrgbcontrol.engine\n")
    _write(dump / "LeanRGBControl.exe" / "entries" / "0", b"\xe3code" + REPO_PATH.encode("utf-8") + b"\\engine.py")
    hits = build.scan_private([dump], _private_needles(build))
    assert len(hits) == 1 and "leanrgbcontrol.engine" in hits[0]


def test_private_scan_needles_come_from_the_environment(build, tmp_path):
    needles = [text for _, text in _private_needles(build)]
    for form in (REPO_PATH, REPO_PATH.replace("\\", "/"), r"Q:\Profiles\tester", "Q:/Profiles/tester",
                 "\\tester\\", "/tester/", "HOUSE\\tester", "super" + "powers"):
        assert form in needles, form
    assert "tester" not in needles                                       # never the bare name
    folder = _clean_folder(tmp_path)
    _write(folder / "README.txt", "a protester, testers, tester and HOUSE")
    assert build.scan_private([folder], _private_needles(build)) == []
    _write(folder / "README.txt", "Q:\\Homes\\Tester\\AppData")
    assert len(build.scan_private([folder], _private_needles(build))) == 1      # letter case ignored


def test_collected_package_not_in_notices_fails(build, tmp_path):
    folder = _clean_folder(tmp_path)
    archive_names = ["leanrgbcontrol.engine", "six", "pyimod01_archive", "pyi_rth_inspect", "json", "entry_window"]
    assert build.uncovered_packages(folder, archive_names) == []
    _write(folder / "_internal" / "strange" / "__init__.py", b"")
    assert build.uncovered_packages(folder, archive_names) == ["strange"]
    assert build.uncovered_packages(_clean_folder(tmp_path / "2"), [*archive_names, "odd.sub"]) == ["odd"]


def test_tool_caches_stay_under_build(build, tmp_path):
    work = tmp_path / ".build"
    env = build.tool_environment({"PIP_INDEX_URL": "elsewhere", "PYTHONPATH": "x", "PATH": "p"}, work)
    assert Path(env["PIP_CACHE_DIR"]).parent == work
    assert Path(env["PYINSTALLER_CONFIG_DIR"]).parent == work
    assert "PIP_INDEX_URL" not in env and "PYTHONPATH" not in env and env["PATH"] == "p"
    command = build.pip_command(Path("venv/python.exe"), Path("req.txt"), work)
    for flag in ("--isolated", "--require-hashes", "--no-deps", "--only-binary=:all:", "--cache-dir",
                 "--disable-pip-version-check"):
        assert flag in command, flag
    assert Path(command[command.index("--cache-dir") + 1]).parent == work


def _still_running(pid):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x00100000, False, pid)              # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) != 0
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def test_smoke_run_over_time_is_ended_and_fails(build):
    started = []
    begin = time.monotonic()
    with pytest.raises(build.BuildError, match="1 s"):
        build.run_limited([sys.executable, "-c", "import time; time.sleep(30)"], 1, started=started.append)
    assert time.monotonic() - begin < 20
    assert len(started) == 1 and started[0].poll() is not None
    assert not _still_running(started[0].pid)


@pytest.mark.parametrize("text", ["1.0", "1.0.0rc1", "v1.0.0"])
def test_version_must_be_three_numbers(build, text):
    assert build.read_version('__version__ = "1.2.3"\n') == "1.2.3"
    with pytest.raises(build.BuildError):
        build.read_version(f'"""doc"""\n__version__ = "{text}"\n')


def test_iscc_version_is_checked(build, tmp_path):
    iscc = _write(tmp_path / "ISCC.exe", b"MZ")
    with pytest.raises(build.BuildError, match="6.7.3"):
        build.check_iscc(iscc, read_version=lambda path: "6.7.3.0")
    assert build.check_iscc(iscc, read_version=lambda path: "6.7.4.0") == "6.7.4"
    with pytest.raises(build.BuildError):
        build.check_iscc(tmp_path / "missing.exe", read_version=lambda path: "6.7.4.0")


ISCC_BANNER = ("Inno Setup 6 Command-Line Compiler\r\nhttps://www.innosetup.com\r\n\r\n"
               "Compiler engine version: Inno Setup {}\r\nNon-commercial use only\r\n\r\nPreprocessing\r\n")


def test_iscc_engine_version_is_what_the_compiler_states(build, tmp_path):
    # The compiler's version resource reads 0.0.0.0; it states its version when it compiles. An empty
    # script from standard input with output off (/O-) writes nothing and fails after that line.
    seen = []

    def run(command, timeout, env=None, cwd=None, started=None):
        seen.append(command)
        return build.Result(2, ISCC_BANNER.format("6.7.4"), "Error in <stdin>: ...\r\nCompile aborted.\r\n")

    iscc = tmp_path / "ISCC.exe"
    assert build.iscc_engine_version(iscc, run=run) == "6.7.4"
    assert seen == [[iscc, "/O-", "-"]]


@pytest.mark.parametrize("stdout", ["", "Inno Setup 6 Command-Line Compiler\r\n",
                                    ISCC_BANNER.format("6.7"), ISCC_BANNER.format("6.7.4 beta")])
def test_iscc_without_a_stated_engine_version_is_refused(build, tmp_path, stdout):
    def run(command, timeout, env=None, cwd=None, started=None):
        return build.Result(2, stdout, "")

    with pytest.raises(build.BuildError, match="engine version"):
        build.iscc_engine_version(tmp_path / "ISCC.exe", run=run)


def test_iscc_is_checked_by_its_engine_version(build):
    assert build.check_iscc.__defaults__ == (build.iscc_engine_version,)


COMMIT = "0123abcd" * 5


def _smoke_setup(build, tmp_path, marker=f"commit {COMMIT}\n"):
    repo = tmp_path / "repo"
    folder = _clean_folder(repo / ".build" / "dist")
    work = repo / ".build"
    if marker is not None:
        _write(work / build.MARKER, marker)
    return folder, work


def test_smoke_gives_a_fresh_empty_localappdata(build, tmp_path):
    folder, work = _smoke_setup(build, tmp_path)
    seen = []

    def run(command, timeout, env=None, cwd=None, started=None):
        local = Path(env["LOCALAPPDATA"])
        seen.append((local, local.is_dir() and not any(local.iterdir()), timeout, Path(cwd), dict(env),
                     [str(part) for part in command]))
        assert Path(cwd).is_dir() and not any(Path(cwd).iterdir())
        if leave_a_file:
            _write(local / "LeanRGBControl" / "LeanRGBControl.log", "x")
        if command[1:] == ["--version"]:
            return build.Result(0, "LeanRGBControl 1.0.0\n", "")
        return build.Result(0, "ok   ui\nok   hid\n", "")

    leave_a_file = False
    environ = {"PATH": "p", "LOCALAPPDATA": r"Q:\real", "PYTHONPATH": "x", "PYTHONSTARTUP": "y", "PIP_INDEX_URL": "z"}
    build.smoke(folder, work, "1.0.0", environ, run, COMMIT)
    assert len(seen) == 3
    for local, empty, timeout, cwd, env, command in seen:
        assert empty and timeout == 60
        assert work in local.parents and work in cwd.parents and cwd != folder
        assert env == dict(build.tool_environment(environ, work), LOCALAPPDATA=str(local))
        assert not [key for key in env if key.startswith("PYTHON")] and env["PATH"] == "p"
        assert command[1:] in (["--version"], ["--self-check"])
    leave_a_file = True
    with pytest.raises(build.BuildError, match="LeanRGBControl.log"):
        build.smoke(folder, work, "1.0.0", {"PATH": "p"}, run, COMMIT)


@pytest.mark.parametrize("marker", [None, "commit ffff\n", ""])
def test_smoke_refuses_without_the_marker_of_this_commit(build, tmp_path, marker):
    folder, work = _smoke_setup(build, tmp_path, marker)

    def run(*args, **kwargs):
        raise AssertionError("a built program ran without a finished build")

    with pytest.raises(build.BuildError, match="run build first"):
        build.smoke(folder, work, "1.0.0", {"PATH": "p"}, run, COMMIT)
    assert not (work / "smoke").exists()


@pytest.mark.parametrize("argument", ["tray", "autostart", "", "--self-check ", "--VERSION", "--version=1", None,
                                      ["--version"]])
def test_smoke_command_takes_only_the_two_arguments(build, argument):
    for exe in ("LeanRGBControl.exe", "LeanRGBControl-cli.exe"):
        with pytest.raises(build.BuildError):
            build.smoke_command(Path("Q:/x") / exe, argument)
        assert build.smoke_command(Path("Q:/x") / exe, "--version") == [Path("Q:/x") / exe, "--version"]
        assert build.smoke_command(Path("Q:/x") / exe, "--self-check") == [Path("Q:/x") / exe, "--self-check"]
    with pytest.raises(build.BuildError):
        build.smoke_command(Path("Q:/x/python.exe"), "--version")


def test_venv_check_refuses_a_distribution_the_requirements_do_not_name(build, tmp_path):
    pinned = {"six": "1.17.0", "pystray": "0.19.5"}
    installed = {name: {"version": version, "path": ""} for name, version in pinned.items()}
    installed["pip"] = {"version": "25.0", "path": ""}
    installed["stowaway"] = {"version": "1.0", "path": ""}
    with pytest.raises(build.BuildError, match="more than the pinned distributions: stowaway"):
        build.check_installed(installed, pinned, tmp_path, tmp_path)


# --- build.py: what it may remove, and that a failed build leaves nothing that looks finished ---

def _junction(link, target):
    import _winapi
    target.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))
    return link


@pytest.mark.parametrize("where", [
    "repo/other",                    # a sibling folder of .build
    "repo",                          # the repository root
    ".",                             # its parent
    "repo/.build",                   # .build itself: only what is strictly inside
    "repo/.build/../other",
    "repo/.build/x/../../other",
    "elsewhere/.build/x",            # a .build part outside the repository
    "repo/other/.build/x",           # a .build part deeper in the repository
    "repo/dist",                     # dist itself
    "repo/dist/other.txt",           # a name in dist that the build does not write
    "repo/dist/sub/build-info.txt",  # one of the names, but not directly in dist
])
def test_remover_refuses_what_is_not_the_builds_own(build, tmp_path, where):
    repo = tmp_path / "repo"
    _write(repo / ".build" / "x" / "keep.txt", "x")
    _write(repo / "other" / "keep.txt", "x")
    target = tmp_path / where
    if target.suffix:
        _write(target, "x")
    else:
        _write(target / "keep.txt", "x")
    with pytest.raises(build.BuildError, match="refusing"):
        build._remove_own(target, repo, ("build-info.txt",))
    assert os.path.exists(target)
    assert (repo / ".build" / "x" / "keep.txt").is_file()


def test_remover_removes_the_builds_own(build, tmp_path):
    repo = tmp_path / "repo"
    _write(repo / ".build" / "dist" / "LeanRGBControl" / "a.txt", "x")
    _write(repo / ".build" / build.MARKER, "x")
    _write(repo / "dist" / "build-info.txt", "x")
    build._remove_own(repo / ".build" / "dist" / "LeanRGBControl", repo)
    build._remove_own(repo / ".build" / build.MARKER, repo)
    build._remove_own(repo / "dist" / "build-info.txt", repo, ("build-info.txt",))
    build._remove_own(repo / ".build" / "missing", repo)                 # nothing there: nothing to do
    assert not (repo / ".build" / "dist" / "LeanRGBControl").exists()
    assert not (repo / ".build" / build.MARKER).exists()
    assert not (repo / "dist" / "build-info.txt").exists()
    assert (repo / ".build" / "dist").is_dir() and (repo / "dist").is_dir()


def test_remover_never_follows_a_junction(build, tmp_path):
    outside = tmp_path / "outside"
    _write(outside / "x" / "keep.txt", "x")
    repo = tmp_path / "repo"
    repo.mkdir()
    _junction(repo / ".build", outside)                                  # .build itself a junction
    for target in (repo / ".build" / "x", repo / ".build" / build.MARKER):
        with pytest.raises(build.BuildError, match="refusing to remove anything: .* is a link or junction"):
            build._remove_own(target, repo)
    assert (outside / "x" / "keep.txt").is_file()

    repo2 = tmp_path / "repo2"
    (repo2 / ".build").mkdir(parents=True)
    _junction(repo2 / ".build" / "link", outside)                        # a junction inside .build
    for target in (repo2 / ".build" / "link" / "x", repo2 / ".build" / "link"):
        with pytest.raises(build.BuildError, match="refusing"):
            build._remove_own(target, repo2)
    assert (outside / "x" / "keep.txt").is_file()

    repo3 = tmp_path / "repo3"
    repo3.mkdir()
    _junction(repo3 / "dist", outside)                                   # dist a junction
    _write(outside / "build-info.txt", "x")
    with pytest.raises(build.BuildError, match="refusing"):
        build._remove_own(repo3 / "dist" / "build-info.txt", repo3, ("build-info.txt",))
    assert (outside / "build-info.txt").is_file()


FAKE_PYTHON = {"implementation": "cpython", "version": (3, 13), "bits": 64, "in_venv": False,
               "full_version": "3.13.9", "base_prefix": ""}


def _fake_build(build, tmp_path, monkeypatch, plant=None, iscc_exit=0):
    """A Context whose git, tools and venv are fakes; every file it writes lies under tmp_path."""
    repo = tmp_path / "repo"
    _write(repo / "leanrgbcontrol" / "__init__.py", '__version__ = "1.0.0"\n')
    _write(repo / "LICENSE", "MIT\n")
    iscc = _write(tmp_path / "tools" / "ISCC.exe", b"MZ")
    monkeypatch.setattr(build, "check_iscc", lambda path: "6.7.4")
    monkeypatch.setattr(build, "check_header", lambda header: header)
    monkeypatch.setattr(build, "python_doc_section", lambda base_prefix, version, environ: "doc\n")
    monkeypatch.setattr(build, "licence_file", lambda *args: None)
    monkeypatch.setattr(build, "assemble_notices", lambda *args: "notices\n")
    monkeypatch.setattr(build, "_make_venv", lambda ctx: {"pyinstaller": {"version": "6.22.3", "path": ""}})
    ran = []
    names_ = build.dist_names("1.0.0")

    def git(args):
        return {"status": "", "rev-parse": COMMIT + "\n", "log": "1765400000\n"}[args[0]]

    def run(command, timeout, env=None, cwd=None, started=None):
        parts = [str(part) for part in command]
        ran.append(parts)
        if "PyInstaller" in parts:
            # What a build killed now would leave: no earlier outputs, no marker.
            ran.append(("left while building", [n for n in names_ if (repo / "dist" / n).exists()],
                        (repo / ".build" / build.MARKER).exists()))
            folder = _clean_folder(Path(parts[parts.index("--distpath") + 1]))
            if plant:
                _write(folder / plant, b"x")
        elif any(part.endswith("archive_dump.py") for part in parts):
            dump = Path(parts[parts.index(next(p for p in parts if p.endswith("archive_dump.py"))) + 1])
            for exe in ("LeanRGBControl.exe", "LeanRGBControl-cli.exe"):
                _write(dump / exe / "toc.txt", "0\tpyz\t0\tleanrgbcontrol.engine\n")
                _write(dump / exe / "entries" / "0", b"code")
        elif parts[0] == str(iscc):
            out = Path(next(part[2:] for part in parts if part.startswith("/O")))
            _write(out / "LeanRGBControl-1.0.0-setup.exe", b"MZsetup")
            return build.Result(iscc_exit, "", "compile error" if iscc_exit else "")
        else:
            raise AssertionError(f"unexpected program: {parts}")
        return build.Result(0, "", "")

    ctx = build.Context(repo=repo, git=git, run=run, environ={"LEANRGBCONTROL_ISCC": str(iscc)},
                        python=sys.executable, python_info=dict(FAKE_PYTHON, base_prefix=str(tmp_path / "py")))
    for name in names_:                                         # an earlier build's outputs
        _write(repo / "dist" / name, "old")
    _write(repo / ".build" / build.MARKER, f"commit {COMMIT}\n")
    return ctx, names_, ran


def test_a_good_build_fills_dist_and_writes_the_marker_last(build, tmp_path, monkeypatch, capsys):
    ctx, names_, ran = _fake_build(build, tmp_path, monkeypatch)
    assert build.main(["build"], ctx) == 0, capsys.readouterr().err
    assert sorted(p.name for p in ctx.dist_dir.iterdir()) == sorted(names_)
    assert (ctx.dist_dir / "LeanRGBControl-1.0.0-setup.exe").read_bytes() == b"MZsetup"
    assert (ctx.build_dir / build.MARKER).read_text(encoding="utf-8") == f"commit {COMMIT}\n"
    assert ctx.folder.is_dir()
    assert not [p for p in (ctx.build_dir / "release").iterdir()]          # moved, not copied
    assert ("left while building", [], False) in ran
    assert len(ran) == 4


def test_the_setup_is_compiled_with_the_project_address(build, tmp_path, monkeypatch, capsys):
    ctx, _, ran = _fake_build(build, tmp_path, monkeypatch)
    assert build.main(["build"], ctx) == 0, capsys.readouterr().err
    iscc = [parts for parts in ran if isinstance(parts, list) and parts[0] == ctx.environ["LEANRGBCONTROL_ISCC"]]
    assert len(iscc) == 1
    assert f"/DAppURL={build.buildinfo.PROJECT_URL}" in iscc[0]
    assert build.buildinfo.PROJECT_URL == _names_source_value("PROJECT_URL")


@pytest.mark.parametrize("plant, iscc_exit, why", [
    ("_internal/config.json", 0, "failed its checks"),          # a check of the built folder fails
    (None, 1, "ISCC failed"),                                    # a later step fails
])
def test_a_failed_build_leaves_nothing_that_looks_finished(build, tmp_path, monkeypatch, capsys, plant, iscc_exit, why):
    ctx, names_, ran = _fake_build(build, tmp_path, monkeypatch, plant=plant, iscc_exit=iscc_exit)
    assert build.main(["build"], ctx) == 1
    assert why in capsys.readouterr().err
    assert ("left while building", [], False) in ran
    assert not (ctx.build_dir / build.MARKER).exists()
    assert not ctx.folder.exists()
    failed = ctx.folder.with_name("LeanRGBControl-FAILED")
    assert failed.is_dir() and (failed / "LeanRGBControl.exe").is_file()
    if plant:
        assert (failed / plant).is_file()
    assert not [name for name in names_ if (ctx.dist_dir / name).exists()]
    folder, work = ctx.folder, ctx.build_dir
    with pytest.raises(build.BuildError, match="run build first"):
        build.smoke(folder, work, "1.0.0", {}, lambda *a, **k: None, COMMIT)


def test_dist_is_filled_all_or_nothing(build, tmp_path):
    repo = tmp_path / "repo"
    ctx = build.Context(repo=repo, git=None, run=None, environ={}, python=sys.executable, python_info=FAKE_PYTHON)
    names_ = build.dist_names("1.0.0")
    files = [_write(repo / ".build" / "release" / name, name) for name in names_]
    moves = []

    def move(source, target):
        if len(moves) == 2:
            raise OSError("disk full")
        os.replace(source, target)
        moves.append(target)

    with pytest.raises(OSError):
        build._publish(files, ctx, names_, move=move)
    assert len(moves) == 2
    assert not [name for name in names_ if (repo / "dist" / name).exists()]
    with pytest.raises(build.BuildError, match="refusing"):
        build._publish([_write(repo / ".build" / "release" / "other.txt", "x")], ctx, names_)
    assert not (repo / "dist" / "other.txt").exists()


# --- the Python documentation page: the interpreter's own, or a folder named by the environment --

DOCS_VARIABLE = "LEANRGBCONTROL_PYTHON_DOCS"


def _doc_page(version, words="Incorporated software text."):
    """A license.html that passes the section check: the title names the version, the section is long."""
    section = "Licenses and Acknowledgements for Incorporated Software"
    body = "<p>" + (words + " ") * 120 + "</p>"
    return (f"<html><head><title>History and License &#8212; Python {version} documentation</title></head>"
            f'<body><section id="licenses-and-acknowledgements-for-incorporated-software">'
            f"<h2>{section}</h2>{body}</section></body></html>")


def _interpreter_with_page(tmp_path, version, words="From the interpreter."):
    base = tmp_path / "py thon"
    _write(base / "Doc" / "html" / "license.html", _doc_page(version, words))
    return base


def test_the_doc_page_comes_from_the_named_folder_when_set(build, tmp_path):
    base = _interpreter_with_page(tmp_path, "3.13.2")             # another version: used, it would fail
    folder = tmp_path / "unpacked docs" / "python-3.13.17-docs-html"
    _write(folder / "license.html", _doc_page("3.13.17", "From the folder."))
    text = build.python_doc_section(base, "3.13.17", {DOCS_VARIABLE: str(folder)})
    assert "From the folder." in text and "From the interpreter." not in text


def test_a_doc_page_of_another_version_in_the_named_folder_is_refused(build, tmp_path):
    base = _interpreter_with_page(tmp_path, "3.13.17")
    folder = tmp_path / "unpacked docs"
    _write(folder / "license.html", _doc_page("3.13.16"))
    with pytest.raises(build.BuildError, match="not the documentation of Python 3.13.17"):
        build.python_doc_section(base, "3.13.17", {DOCS_VARIABLE: str(folder)})


@pytest.mark.parametrize("on_page, wanted", [("3.13.17", "3.13.1"), ("3.13.1", "3.13.17"),
                                             ("13.13.1", "3.13.1"), ("3.13.1rc1", "3.13.1")])
def test_the_doc_page_must_name_exactly_the_version(build, tmp_path, on_page, wanted):
    base = _interpreter_with_page(tmp_path, on_page)
    with pytest.raises(build.BuildError, match="not the documentation of Python " + re.escape(wanted)):
        build.python_doc_section(base, wanted, {})


def test_the_doc_page_falls_back_to_the_interpreter_when_unset(build, tmp_path):
    base = _interpreter_with_page(tmp_path, "3.13.17")
    for environ in ({}, {DOCS_VARIABLE: ""}):
        assert "From the interpreter." in build.python_doc_section(base, "3.13.17", environ)
    with pytest.raises(build.BuildError, match="not the documentation of Python 3.13.9"):
        build.python_doc_section(base, "3.13.9", {})
    with pytest.raises(build.BuildError, match="is missing"):
        build.python_doc_section(tmp_path / "no python", "3.13.17", {})


def test_a_named_doc_folder_without_the_page_is_refused(build, tmp_path):
    base = _interpreter_with_page(tmp_path, "3.13.17")           # a good page there is not a way out
    folder = tmp_path / "unpacked docs"
    _write(folder / "index.html", _doc_page("3.13.17"))
    with pytest.raises(build.BuildError, match=DOCS_VARIABLE):
        build.python_doc_section(base, "3.13.17", {DOCS_VARIABLE: str(folder)})
    with pytest.raises(build.BuildError, match=DOCS_VARIABLE):
        build.python_doc_section(base, "3.13.17", {DOCS_VARIABLE: str(tmp_path / "nowhere")})


def test_the_build_reads_the_doc_page_with_its_environment(build, tmp_path, monkeypatch, capsys):
    ctx, _, _ = _fake_build(build, tmp_path, monkeypatch)
    ctx.environ[DOCS_VARIABLE] = str(tmp_path / "unpacked docs")
    seen = []
    monkeypatch.setattr(build, "python_doc_section",
                        lambda base_prefix, version, environ: seen.append(environ.get(DOCS_VARIABLE)) or "doc\n")
    assert build.main(["build"], ctx) == 0, capsys.readouterr().err
    assert seen == [str(tmp_path / "unpacked docs")]


def test_the_release_inputs_are_pinned(buildinfo):
    assert buildinfo.RELEASE_PYTHON == "3.13.17"
    assert buildinfo.INNO_SETUP_URL == ("https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/"
                                        "innosetup-6.7.4.exe")
    assert buildinfo.INNO_SETUP_SHA256 == "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"
    assert buildinfo.ISCC_VERSION in buildinfo.INNO_SETUP_URL
    assert buildinfo.PYTHON_DOCS_URL == ("https://www.python.org/ftp/python/doc/3.13.17/"
                                         "python-3.13.17-docs-html.zip")
    assert buildinfo.PYTHON_DOCS_SHA256 == "b8ec5076ce53b54683c8f63d1fe184e235c8d627d4dbb4eb3ba2147809bc8f00"
    assert buildinfo.PYTHON_DOCS_PAGE == "python-3.13.17-docs-html/license.html"
