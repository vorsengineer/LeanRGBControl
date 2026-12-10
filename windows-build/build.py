"""Builds the Windows release of LeanRGBControl: a folder, its zip and the per-user setup.

    python windows-build\\build.py venv     make .build\\venv and install requirements-build.txt in it
    python windows-build\\build.py build    build, check, and write the four files of dist\\
    python windows-build\\build.py smoke    run the built programs with --version and --self-check only

Run it with a plain CPython 3.13, 64-bit, not from a venv; it makes its own venv under .build with
that interpreter. Everything it writes stays under .build\\ and dist\\ in the repository, the
tools' caches included. Standard library only. Every helper takes its inputs as arguments, so the
tests fake git, the tools and the environment.

Nothing here runs the app: smoke starts the built executables with --version and --self-check
only, each with a time limit, and only after a build of the present commit passed every check.

A failed build leaves nothing that looks finished: the built folder is renamed to
LeanRGBControl-FAILED, the four files of dist\\ are absent, and so is the marker that smoke needs.
"""
import argparse
import fnmatch
import hashlib
import html.parser
import importlib.util
import json
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import time
import zipfile
from collections import namedtuple
from pathlib import Path, PureWindowsPath

HERE = Path(__file__).resolve().parent


def _load_buildinfo():
    spec = importlib.util.spec_from_file_location("lrc_buildinfo", HERE / "buildinfo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


buildinfo = _load_buildinfo()

SMOKE_LIMIT = 60                 # seconds for each run of a built program
SMOKE_ARGUMENTS = ("--version", "--self-check")     # the only arguments a built program is ever given
MARKER = "build-ok.txt"          # under .build: "commit <id>", written last by a build that passed
PYTHON_VERSION = (3, 13)
ISS = HERE / "LeanRGBControl.iss"
SPEC = HERE / "LeanRGBControl.spec"
REQUIREMENTS = HERE / "requirements-build.txt"
FILL_IN = "[FILL IN"             # a gap in a hand-written text that must be closed before a build

Result = namedtuple("Result", "returncode stdout stderr")


class BuildError(Exception):
    """A refusal or a failed check; main prints it and exits 1."""


class Context:
    """What the commands use from the outside world, so that tests can replace each part.

    repo         the repository root
    git          git(args) -> stdout text, run in the repository
    run          run_limited-like: run(command, timeout, env=None, cwd=None, started=None) -> Result
    environ      the environment the build starts from
    python       the interpreter that makes the venv (the one running this script)
    python_info  python_info() of that interpreter
    """

    def __init__(self, repo, git, run, environ, python, python_info):
        self.repo = Path(repo)
        self.git = git
        self.run = run
        self.environ = dict(environ)
        self.python = Path(python)
        self.python_info = python_info

    @property
    def build_dir(self):
        return self.repo / ".build"

    @property
    def dist_dir(self):
        return self.repo / "dist"

    @property
    def venv_python(self):
        return self.build_dir / "venv" / "Scripts" / "python.exe"

    @property
    def folder(self):
        return self.build_dir / "dist" / buildinfo.APP_NAME


# --- small helpers -------------------------------------------------------------------------------

def python_info():
    """The facts about this interpreter that the build depends on."""
    return {
        "implementation": sys.implementation.name,
        "version": tuple(sys.version_info[:2]),
        "bits": struct.calcsize("P") * 8,
        "in_venv": sys.prefix != sys.base_prefix,
        "full_version": platform.python_version(),
        "base_prefix": sys.base_prefix,
    }


def check_python(info):
    if info["implementation"] != "cpython" or tuple(info["version"]) != PYTHON_VERSION or info["bits"] != 64:
        raise BuildError("build.py needs CPython 3.13, 64-bit")
    if info["in_venv"]:
        raise BuildError("run build.py with the plain interpreter, not from a venv: it makes its own")


def read_version(init_text):
    """__version__ from the text of leanrgbcontrol/__init__.py, as three numbers, or BuildError."""
    match = re.search(r'^__version__ = "([^"]*)"$', init_text, re.MULTILINE)
    if not match:
        raise BuildError("no __version__ line in leanrgbcontrol/__init__.py")
    try:
        return buildinfo.check_version(match.group(1))
    except ValueError as error:
        raise BuildError(str(error)) from None


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sums_text(files):
    """SHA256SUMS.txt in the sha256sum format: hash, two spaces, file name; sorted by name."""
    return "".join(f"{sha256_file(path)}  {path.name}\n" for path in sorted(files, key=lambda p: p.name))


def _files(folder):
    return sorted((p for p in Path(folder).rglob("*") if p.is_file()), key=lambda p: p.relative_to(folder).as_posix())


def write_zip(folder, zip_path, epoch):
    """The folder as <folder name>/... in a zip, in sorted order, every date from the epoch.

    Equal folders give equal bytes: nothing of the file system's times or attributes goes in.
    """
    folder = Path(folder)
    date = time.gmtime(max(int(epoch), 315532800))[:6]          # zip dates start in 1980
    with zipfile.ZipFile(zip_path, "w") as archive:
        for path in _files(folder):
            info = zipfile.ZipInfo(f"{folder.name}/{path.relative_to(folder).as_posix()}", date_time=date)
            info.create_system = 0
            info.external_attr = 0
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def tool_environment(environ, build_dir):
    """The environment for the tools: no PYTHON* or PIP_* of the user's, caches under .build."""
    env = {key: value for key, value in environ.items() if not key.upper().startswith(("PYTHON", "PIP_"))}
    env["PIP_CACHE_DIR"] = str(Path(build_dir) / "pip-cache")
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PYINSTALLER_CONFIG_DIR"] = str(Path(build_dir) / "pyinstaller-config")
    return env


def pip_command(venv_python, requirements, build_dir):
    """pip with no user configuration, only hashed wheels, nothing but the listed files."""
    return [str(venv_python), "-I", "-m", "pip", "install", "--isolated", "--no-input",
            "--disable-pip-version-check", "--require-hashes", "--no-deps", "--only-binary=:all:",
            "--cache-dir", str(Path(build_dir) / "pip-cache"), "-r", str(requirements)]


def run_limited(command, timeout, env=None, cwd=None, started=None):
    """Run a program with a time limit; over the limit it is ended and BuildError raised."""
    process = subprocess.Popen([str(part) for part in command], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if started is not None:
        started(process)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise BuildError(f"{Path(str(command[0])).name} did not end within {timeout} s and was ended") from None
    return Result(process.returncode, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"))


def _checked(result, what):
    if result.returncode != 0:
        tail = (result.stderr or result.stdout).strip().splitlines()[-5:]
        raise BuildError(f"{what} failed with exit code {result.returncode}: " + " | ".join(tail))
    return result


# --- the Inno Setup compiler ---------------------------------------------------------------------

_ENGINE_VERSION = re.compile(r"^Compiler engine version: Inno Setup ([0-9]+\.[0-9]+\.[0-9]+)\s*$", re.MULTILINE)


def iscc_engine_version(path, run=None):
    """The version the Inno Setup compiler states for its engine, as three numbers.

    Its version resource reads 0.0.0.0 (6.7.4), so the compiler is asked instead: an empty script
    from standard input, with output off (/O-), makes it print "Compiler engine version: Inno Setup
    <version>" and stop with an error, writing nothing.
    """
    result = (run or run_limited)([path, "/O-", "-"], 60)
    match = _ENGINE_VERSION.search(result.stdout)
    if not match:
        raise BuildError(f"{Path(path).name} did not state its engine version")
    return match.group(1)


def find_iscc(environ):
    if environ.get("LEANRGBCONTROL_ISCC"):
        return Path(environ["LEANRGBCONTROL_ISCC"])
    if not environ.get("LOCALAPPDATA"):
        raise BuildError("LOCALAPPDATA is not set: cannot find ISCC.exe (or set LEANRGBCONTROL_ISCC)")
    return Path(environ["LOCALAPPDATA"]) / "Programs" / "Inno Setup 6" / "ISCC.exe"


def check_iscc(path, read_version=iscc_engine_version):
    """The compiler's version as three numbers when it is the pinned one, else BuildError."""
    if not Path(path).is_file():
        raise BuildError(f"ISCC.exe not found at {path} (set LEANRGBCONTROL_ISCC)")
    version = ".".join(read_version(path).split(".")[:3])
    if version != buildinfo.ISCC_VERSION:
        raise BuildError(f"ISCC.exe is version {version}; this build needs {buildinfo.ISCC_VERSION}")
    return version


# --- checks of the built folder ------------------------------------------------------------------

_TOOLS = tuple(name.rsplit(".", 1)[1] for name in buildinfo.EXCLUDES if name.startswith("leanrgbcontrol."))
_EXCLUDED_TOPS = tuple(name for name in buildinfo.EXCLUDES if "." not in name)


def check_folder(folder):
    """What is wrong with the built folder, as a list of texts; empty when it is as it must be."""
    folder = Path(folder)
    problems = []
    for name in (buildinfo.WINDOW_EXE, buildinfo.CONSOLE_EXE, "README.txt", "LICENSE.txt", "THIRD-PARTY-NOTICES.txt"):
        if not (folder / name).is_file():
            problems.append(f"missing: {name}")
    for package in buildinfo.PLAIN_FILE_PACKAGES:
        if not (folder / "_internal" / package / "__init__.py").is_file():
            problems.append(f"missing: _internal\\{package}\\__init__.py ({package} must be plain files)")
    for path in sorted(folder.rglob("*")):
        relative = PureWindowsPath(path.relative_to(folder))
        parts = [part.lower() for part in relative.parts]
        text = str(relative)
        if path.is_dir() and path.name == "__pycache__":
            problems.append(f"bytecode folder: {text}")
        if not path.is_file():
            continue
        for tool in _TOOLS:
            if any(parts[i:i + 2] == ["leanrgbcontrol", tool] for i in range(len(parts))):
                problems.append(f"developer tool {tool} collected: {text}")
        if len(parts) > 2 and parts[0] == "_internal" and parts[1] in _EXCLUDED_TOPS:
            problems.append(f"{parts[1]} collected: {text}")
        if path.name.lower() == "config.json":
            problems.append(f"settings file collected: {text}")
        if len(text) > buildinfo.MAX_RELATIVE_PATH:
            problems.append(f"path longer than {buildinfo.MAX_RELATIVE_PATH} characters: {text}")
    return problems


def check_archive_names(exe, names):
    """What must not be in an executable's archives: the tools, the tests, pystray (plain files)."""
    problems = []
    for name in names:
        top = name.split(".")[0]
        if any(name == f"leanrgbcontrol.{tool}" or name.startswith(f"leanrgbcontrol.{tool}.") for tool in _TOOLS):
            problems.append(f"{exe}: developer tool in the archive: {name}")
        if top in _EXCLUDED_TOPS:
            problems.append(f"{exe}: {top} in the archive: {name}")
        if top in buildinfo.PLAIN_FILE_PACKAGES:
            problems.append(f"{exe}: {top} in the archive (it must be plain files): {name}")
    return problems


def _own_name(top):
    return top == "leanrgbcontrol" or top in ("entry_window", "entry_console")


def _covered(top):
    return any(fnmatch.fnmatchcase(top, pattern) for notice in buildinfo.NOTICES for pattern in notice.modules)


def _has_python_code(folder):
    return any(p.suffix.lower() in (".py", ".pyc", ".pyd") for p in folder.rglob("*") if p.is_file())


def uncovered_packages(folder, archive_names):
    """Third-party top-level names in the folder and the archives that have no entry in NOTICES."""
    internal = Path(folder) / "_internal"
    distributions = {notice.name for notice in buildinfo.NOTICES}
    tops, missing = set(), set()
    for path in sorted(internal.iterdir()) if internal.is_dir() else ():
        if path.is_dir() and path.name.endswith(".dist-info"):
            name = path.name.split("-")[0].lower().replace("_", "-")
            if name not in distributions:
                missing.add(path.name)
        elif path.is_dir():
            if _has_python_code(path):
                tops.add(path.name)
        elif path.suffix.lower() in (".py", ".pyc", ".pyd"):
            tops.add(path.name.split(".")[0])
    tops.update(name.split(".")[0] for name in archive_names)
    for top in tops:
        if top in sys.stdlib_module_names or _own_name(top) or _covered(top):
            continue
        missing.add(top)
    return sorted(missing)


def read_dump(dump_dir):
    """The entries archive_dump.py wrote: (exe, kind, typecode, name, path of the bytes)."""
    entries = []
    for toc in sorted(Path(dump_dir).glob("*/toc.txt")):
        for line in toc.read_text(encoding="utf-8").splitlines():
            index, kind, typecode, name = line.split("\t", 3)
            entries.append((toc.parent.name, kind, typecode, name, toc.parent / "entries" / index))
    return entries


def _module_names(entries):
    """Module names of a dump: everything in the module archive, the modules and scripts of the other."""
    return [name for _, kind, typecode, name, _ in entries if kind == "pyz" or typecode in ("m", "M", "s")]


# --- the private-details scan --------------------------------------------------------------------

def private_needles(environ, repo):
    """(label, text) pairs the built files must not hold, from this machine; never written anywhere.

    The repository path and the home folder with either slash; the account name only as a path
    segment or after the domain (a bare short name would match random bytes); the design folder's
    name.
    """
    needles = []

    def add(label, text):
        if text and (label, text) not in needles and text not in [t for _, t in needles]:
            needles.append((label, text))

    def both_slashes(label, path):
        if path:
            add(f"{label} (backslashes)", str(path).replace("/", "\\"))
            add(f"{label} (slashes)", str(path).replace("\\", "/"))

    both_slashes("repository path", str(repo))
    both_slashes("home folder", environ.get("USERPROFILE") or environ.get("HOME"))
    account = environ.get("USERNAME")
    if account:
        add("account name between backslashes", f"\\{account}\\")
        add("account name between slashes", f"/{account}/")
        if environ.get("USERDOMAIN"):
            add("domain and account name", f"{environ['USERDOMAIN']}\\{account}")
    add("design folder name", "super" + "powers")
    return needles


def _encoded(needles):
    for label, text in needles:
        for encoding in ("utf-8", "utf-16-le"):
            yield label, encoding, text.lower().encode(encoding)


def _scan_bytes(data, where, forms, hits):
    data = data.lower()
    for label, encoding, needle in forms:
        if needle in data:
            hits.append(f"{where}: {label}, {encoding}")


def scan_private(roots, needles):
    """Every file under the roots (and every entry of a zip among them) checked for the needles.

    A hit names the file and the needle's label and encoding, never the needle itself. Letter
    case is ignored (ASCII). Files written by archive_dump.py are named by their archive entry.
    """
    forms = list(_encoded(needles))
    hits = []
    for root in roots:
        root = Path(root)
        files = [root] if root.is_file() else _files(root)
        labels = {}
        if root.is_dir():
            labels = {path: f"{exe} archive entry {name}" for exe, _, _, name, path in read_dump(root)}
        for path in files:
            where = labels.get(path, str(path.relative_to(root)) if path != root else path.name)
            _scan_bytes(path.read_bytes(), where, forms, hits)
            if path.suffix.lower() == ".zip" and zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as archive:
                    for info in archive.infolist():
                        _scan_bytes(archive.read(info), f"{where} entry {info.filename}", forms, hits)
    return hits


def forbidden_words():
    """The project's forbidden words, built from pieces so that this file does not hold them."""
    return re.compile(r"\b(?:" + "|".join([
        "plug" + "in", "port" + "ed", "brightness " + "limiter", "special " + "function",
        "direct colou?r " + "send", "lighting " + "controller"]) + r")s?\b", re.IGNORECASE)


def scan_forbidden(texts):
    """texts: {label: text} of the project's own content; the labels that hold a forbidden word."""
    pattern = forbidden_words()
    return [label for label, text in texts.items() if pattern.search(text)]


# --- the notices ---------------------------------------------------------------------------------

class _SectionText(html.parser.HTMLParser):
    """The text of the element with one id, from an HTML page, with line breaks at block ends."""

    BLOCKS = {"p", "div", "section", "pre", "li", "ul", "ol", "dl", "dt", "dd", "tr", "table", "br",
              "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}
    VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "col", "source"}

    def __init__(self, element_id):
        super().__init__(convert_charrefs=True)
        self.element_id = element_id
        self.depth = 0                 # open elements inside the wanted one (0: outside)
        self.found = False
        self.pre = 0
        self.title = []
        self.in_title = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if self.depth == 0 and not self.found and dict(attrs).get("id") == self.element_id:
            self.found = True
            self.depth = 1
            return
        if self.depth:
            if tag not in self.VOID:
                self.depth += 1
            if tag == "pre":
                self.pre += 1
            if tag in self.BLOCKS:
                self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if self.depth and tag not in self.VOID:
            if tag == "pre":
                self.pre -= 1
            if tag in self.BLOCKS:
                self.parts.append("\n")
            self.depth -= 1

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        if self.depth:
            self.parts.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self):
        """The collected text; the heading marks dropped, at most one empty line in a row."""
        out = []
        for line in "".join(self.parts).replace("¶", "").splitlines():
            line = line.rstrip()
            if line or (out and out[-1]):
                out.append(line)
        return "\n".join(out).strip() + "\n"


PYTHON_DOCS_VARIABLE = "LEANRGBCONTROL_PYTHON_DOCS"


def python_doc_page(base_prefix, environ):
    """Where license.html is: in the folder LEANRGBCONTROL_PYTHON_DOCS names, else the interpreter's.

    A runner's interpreter may come without its documentation; prepare_runner.py then unpacks the
    documentation of the same version and names the folder that holds license.html. A named folder
    without the page is refused, never passed over for the interpreter's.
    """
    folder = (environ or {}).get(PYTHON_DOCS_VARIABLE)
    if folder:
        page = Path(folder) / "license.html"
        if not page.is_file():
            raise BuildError(f"{PYTHON_DOCS_VARIABLE} names {folder}, which holds no license.html")
        return page
    page = Path(base_prefix) / buildinfo.PYTHON_LICENSE_PAGE
    if not page.is_file():
        raise BuildError(f"the Python documentation is not installed ({buildinfo.PYTHON_LICENSE_PAGE} is missing;"
                         f" or set {PYTHON_DOCS_VARIABLE})")
    return page


def python_doc_section(base_prefix, python_version, environ):
    """The section on incorporated software from license.html (see python_doc_page), as text."""
    page = python_doc_page(base_prefix, environ)
    section_id = re.sub(r"[^a-z0-9]+", "-", buildinfo.PYTHON_DOC_SECTION.lower()).strip("-")
    parser = _SectionText(section_id)
    parser.feed(page.read_text(encoding="utf-8"))
    title = "".join(parser.title)
    if not re.search(r"(?<![\w.])" + re.escape(python_version) + r"(?![\w.])", title):   # 3.13.1 is not 3.13.17
        raise BuildError(f"{page} is not the documentation of Python {python_version}")
    text = parser.text()
    if not parser.found or buildinfo.PYTHON_DOC_SECTION not in text or len(text) < 2000:
        raise BuildError(f"section '{buildinfo.PYTHON_DOC_SECTION}' not found in {page}")
    return text


def check_header(header):
    if FILL_IN in header:
        raise BuildError("notices-header.txt still has a gap marked [FILL IN ...]")
    return header


def _block(title, text):
    rule = "=" * 78
    return f"\n\n{rule}\n{title}\n{rule}\n\n{text.rstrip()}\n"


def assemble_notices(header, installed, repo, base_prefix, doc_section):
    """THIRD-PARTY-NOTICES.txt: the header, then every licence file NOTICES names, whole."""
    out = [check_header(header).rstrip() + "\n"]
    for notice in buildinfo.NOTICES:
        for name in notice.files:
            if notice.name == "python" and name == buildinfo.PYTHON_LICENSE_PAGE:
                out.append(_block(f"Python: {buildinfo.PYTHON_DOC_SECTION}", doc_section))
                continue
            path = licence_file(notice, name, installed, repo, base_prefix)
            title = f"{notice.name} {notice.version}" if notice.version else notice.name
            out.append(_block(f"{title}: {name}", path.read_text(encoding="utf-8", errors="replace")))
    return "".join(out)


def licence_file(notice, name, installed, repo, base_prefix):
    """Where a licence file of NOTICES is: the repository, the interpreter, or the dist-info."""
    if name.startswith("windows-build/"):
        path = Path(repo) / name
    elif notice.name == "python":
        path = Path(base_prefix) / name
    else:
        if notice.name not in installed:
            raise BuildError(f"{notice.name} is not installed in the build venv")
        path = Path(installed[notice.name]["path"]) / name
    if not path.is_file():
        raise BuildError(f"licence file missing for {notice.name}: {name}")
    return path


_INSTALLED = (
    "import importlib.metadata as m, json\n"
    "out = {}\n"
    "for d in m.distributions():\n"
    "    meta = [f for f in (d.files or []) if f.name == 'METADATA']\n"
    "    path = str(d.locate_file(meta[0]).parent) if meta else ''\n"
    "    out[d.metadata['Name'].lower().replace('_', '-')] = {'version': d.version, 'path': path}\n"
    "print(json.dumps(out))\n"
)


def pinned_requirements(text):
    """{name: version} of requirements-build.txt."""
    pinned = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, rest = line.split("==", 1)
            pinned[name.strip().lower()] = rest.split()[0]
    return pinned


def check_installed(installed, pinned, repo, base_prefix):
    """Step 3: the venv holds exactly the pinned versions, and every licence file is there."""
    for name, version in pinned.items():
        if name not in installed or installed[name]["version"] != version:
            found = installed.get(name, {}).get("version", "nothing")
            raise BuildError(f"{name}: {version} pinned, {found} installed")
    extra = sorted(set(installed) - set(pinned) - {"pip"})
    if extra:
        raise BuildError("the build venv holds more than the pinned distributions: " + ", ".join(extra))
    for notice in buildinfo.NOTICES:
        if notice.version and notice.name in pinned and pinned[notice.name] != notice.version:
            raise BuildError(f"{notice.name}: NOTICES says {notice.version}, requirements-build.txt {pinned[notice.name]}")
        for name in notice.files:
            if not (notice.name == "python" and name == buildinfo.PYTHON_LICENSE_PAGE):
                licence_file(notice, name, installed, repo, base_prefix)


# --- the commands --------------------------------------------------------------------------------

def _require_clean_tree(ctx):
    status = ctx.git(["status", "--porcelain"])
    if status.strip():
        raise BuildError("the working tree is not clean; commit first:\n" + status.rstrip())


def _make_venv(ctx):
    env = tool_environment(ctx.environ, ctx.build_dir)
    _checked(ctx.run([ctx.python, "-I", "-m", "venv", "--clear", ctx.build_dir / "venv"], 600, env=env,
                     cwd=ctx.repo), "making the venv")
    _checked(ctx.run(pip_command(ctx.venv_python, REQUIREMENTS, ctx.build_dir), 1800, env=env, cwd=ctx.repo),
             "pip install")
    return _venv_contents(ctx, env)


def _venv_contents(ctx, env):
    result = _checked(ctx.run([ctx.venv_python, "-I", "-c", _INSTALLED], 120, env=env, cwd=ctx.repo),
                      "reading the venv")
    installed = json.loads(result.stdout)
    check_installed(installed, pinned_requirements(REQUIREMENTS.read_text(encoding="utf-8")), ctx.repo,
                    ctx.python_info["base_prefix"])
    return installed


def command_venv(ctx):
    _require_clean_tree(ctx)
    check_python(ctx.python_info)
    _make_venv(ctx)
    print(f"venv ready: {ctx.build_dir / 'venv'}")


def dist_names(version):
    """The four files a build writes into dist\\."""
    return (f"{buildinfo.APP_NAME}-{version}-setup.exe", f"{buildinfo.APP_NAME}-{version}-win64.zip",
            "SHA256SUMS.txt", "build-info.txt")


def _is_link(path):
    """A symbolic link, a junction or another reparse point; False when nothing is there."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _remove_own(path, repo, dist_names=()):
    """Removes a file or folder of the build's own, and refuses anything else.

    Allowed: what lies strictly inside <repo>\\.build, and the given names directly in <repo>\\dist.
    The target is resolved first, so `..` and links are followed before it is compared; .build
    and dist must be plain folders, never a link or junction. A missing target is no error.
    """
    root = Path(repo).resolve()
    build_dir, dist_dir = root / ".build", root / "dist"
    for folder in (build_dir, dist_dir):
        if _is_link(folder):
            raise BuildError(f"refusing to remove anything: {folder} is a link or junction")
    target = Path(path).resolve()
    inside_build = build_dir in target.parents
    in_dist = target.parent == dist_dir and target.name in dist_names
    if not (inside_build or in_dist):
        raise BuildError(f"refusing to remove {path}: not the build's own under .build or dist")
    if target.is_dir():
        shutil.rmtree(target)
    elif target.exists():
        target.unlink()


def _set_aside(ctx):
    """The built folder leaves its normal name, so that a failed build never looks finished."""
    failed = ctx.folder.with_name(f"{buildinfo.APP_NAME}-FAILED")
    _remove_own(failed, ctx.repo)
    if ctx.folder.exists():
        try:
            os.replace(ctx.folder, failed)
        except OSError:
            _remove_own(ctx.folder, ctx.repo)


def _undo(ctx, outputs):
    """After any failure of a build: no built folder under its name, no file of dist\\, no marker."""
    steps = [lambda: _set_aside(ctx), lambda: _remove_own(ctx.build_dir / MARKER, ctx.repo)]
    steps += [lambda name=name: _remove_own(ctx.dist_dir / name, ctx.repo, outputs) for name in outputs]
    for step in steps:
        try:
            step()
        except (OSError, BuildError) as error:
            print(f"build.py build: cleaning up after the failure: {error}", file=sys.stderr)


def _publish(files, ctx, names, move=os.replace):
    """Moves the finished outputs from .build into dist\\ together.

    When one move fails, the ones already moved are removed again, so dist\\ holds all of them or none.
    """
    if _is_link(ctx.dist_dir):
        raise BuildError(f"refusing to write into {ctx.dist_dir}: it is a link or junction")
    for path in files:
        if Path(path).name not in names:
            raise BuildError(f"refusing to publish {Path(path).name}: not one of the build's outputs")
    ctx.dist_dir.mkdir(exist_ok=True)
    moved = []
    try:
        for path in files:
            target = ctx.dist_dir / Path(path).name
            move(path, target)
            moved.append(target)
    except BaseException:
        for target in moved:
            _remove_own(target, ctx.repo, names)
        raise


def command_build(ctx):
    # Every refusal first, before anything is written.
    _require_clean_tree(ctx)
    commit = ctx.git(["rev-parse", "HEAD"]).strip()
    epoch = int(ctx.git(["log", "-1", "--format=%ct", "HEAD"]).strip())
    check_python(ctx.python_info)
    version = read_version((ctx.repo / "leanrgbcontrol" / "__init__.py").read_text(encoding="utf-8"))
    iscc = find_iscc(ctx.environ)
    iscc_version = check_iscc(iscc)
    header = check_header((HERE / "notices-header.txt").read_text(encoding="utf-8"))
    doc_section = python_doc_section(ctx.python_info["base_prefix"], ctx.python_info["full_version"],
                                     ctx.environ)
    needles = private_needles(ctx.environ, ctx.repo)
    for notice in buildinfo.NOTICES:
        for name in notice.files:
            if name.startswith("windows-build/"):
                licence_file(notice, name, {}, ctx.repo, ctx.python_info["base_prefix"])

    # The first writes: nothing of an earlier build may look like this one's result.
    outputs = dist_names(version)
    _remove_own(ctx.build_dir / MARKER, ctx.repo)
    for name in outputs:
        _remove_own(ctx.dist_dir / name, ctx.repo, outputs)
    try:
        _build(ctx, commit, epoch, version, iscc, iscc_version, header, doc_section, needles, outputs)
    except BaseException:
        _undo(ctx, outputs)
        raise


def _build(ctx, commit, epoch, version, iscc, iscc_version, header, doc_section, needles, outputs):
    # Steps 2 and 3: the venv, the pinned packages, the licence files.
    installed = _make_venv(ctx)
    env = tool_environment(ctx.environ, ctx.build_dir)

    # Step 4: the version resources and PyInstaller.
    version_dir = ctx.build_dir / "version"
    for path in (version_dir, ctx.build_dir / "archives", ctx.build_dir / "release", ctx.build_dir / "smoke",
                 ctx.folder, ctx.folder.with_name(f"{buildinfo.APP_NAME}-FAILED")):
        _remove_own(path, ctx.repo)
    version_dir.mkdir(parents=True)
    texts = {}
    for exe, description, filename in ((buildinfo.WINDOW_EXE, buildinfo.APP_NAME, "version-window.txt"),
                                       (buildinfo.CONSOLE_EXE, f"{buildinfo.APP_NAME} command line",
                                        "version-console.txt")):
        texts[f"version resource of {exe}"] = buildinfo.version_info_text(version, exe, description)
        (version_dir / filename).write_text(texts[f"version resource of {exe}"], encoding="utf-8")
    pyinstaller_env = dict(env, PYTHONHASHSEED="0", SOURCE_DATE_EPOCH=str(epoch),
                           LEANRGBCONTROL_VERSION_DIR=str(version_dir))
    _checked(ctx.run([ctx.venv_python, "-m", "PyInstaller", SPEC, "--noconfirm", "--clean",
                      "--workpath", ctx.build_dir / "work", "--distpath", ctx.build_dir / "dist"],
                     1800, env=pyinstaller_env, cwd=ctx.repo), "PyInstaller")

    # Step 5: the texts beside the programs.
    folder = ctx.folder
    shutil.copyfile(HERE / "README.txt", folder / "README.txt")
    shutil.copyfile(ctx.repo / "LICENSE", folder / "LICENSE.txt")
    notices = assemble_notices(header, installed, ctx.repo, ctx.python_info["base_prefix"], doc_section)
    (folder / "THIRD-PARTY-NOTICES.txt").write_text(notices, encoding="utf-8")

    # Step 6: what was really built.
    dump_dir = ctx.build_dir / "archives"
    _checked(ctx.run([ctx.venv_python, "-I", HERE / "archive_dump.py", dump_dir,
                      folder / buildinfo.WINDOW_EXE, folder / buildinfo.CONSOLE_EXE], 600, env=env,
                     cwd=ctx.build_dir), "reading the archives")
    entries = read_dump(dump_dir)
    problems = check_folder(folder)
    for exe in (buildinfo.WINDOW_EXE, buildinfo.CONSOLE_EXE):
        own = [entry for entry in entries if entry[0] == exe]
        if not own:
            problems.append(f"{exe}: no archive entries read")
        problems += check_archive_names(exe, _module_names(own))
    problems += [f"collected but not in NOTICES: {name}" for name in uncovered_packages(folder, _module_names(entries))]
    problems += [f"private detail: {hit}" for hit in scan_private([folder, dump_dir], needles)]
    texts["README.txt"] = (folder / "README.txt").read_text(encoding="utf-8")
    texts["LICENSE.txt"] = (folder / "LICENSE.txt").read_text(encoding="utf-8")
    texts["notices header"] = header
    for exe, kind, _, name, path in entries:
        if name.split(".")[0] in ("leanrgbcontrol", "entry_window", "entry_console"):
            texts[f"{exe} archive entry {name}"] = path.read_bytes().decode("latin-1")
    problems += [f"forbidden word in {label}" for label in scan_forbidden(texts)]
    if problems:
        raise BuildError("the built folder failed its checks:\n  " + "\n  ".join(problems))

    # Steps 7 and 8: the zip and the setup, in .build\release first.
    release = ctx.build_dir / "release"
    release.mkdir(parents=True)
    zip_path = release / f"{buildinfo.APP_NAME}-{version}-win64.zip"
    write_zip(folder, zip_path, epoch)
    _checked(ctx.run([iscc, f"/DAppVersion={version}", f"/DAppURL={buildinfo.PROJECT_URL}", f"/DSourceDir={folder}",
                      f"/O{release}", ISS], 1800, env=env, cwd=HERE), "ISCC")
    setup = release / f"{buildinfo.APP_NAME}-{version}-setup.exe"
    if not setup.is_file():
        raise BuildError(f"ISCC wrote no {setup.name}")
    hits = scan_private([setup, zip_path], needles)
    if hits:
        raise BuildError("private detail in the release:\n  " + "\n  ".join(hits))

    # Step 9: the sums and the build information, then dist\.
    (release / "SHA256SUMS.txt").write_bytes(sums_text([setup, zip_path]).encode("ascii"))
    info = [f"commit {commit}", f"version {version}", f"python {ctx.python_info['full_version']}",
            f"pyinstaller {installed['pyinstaller']['version']}", f"inno setup {iscc_version}", "", "files:"]
    info += [f"{sha256_file(path)}  {path.stat().st_size:>10}  {path.relative_to(folder).as_posix()}"
             for path in _files(folder)]
    (release / "build-info.txt").write_bytes(("\n".join(info) + "\n").encode("utf-8"))
    hits = scan_private([release / "build-info.txt"], needles)
    if hits:
        raise BuildError("private detail in build-info.txt:\n  " + "\n  ".join(hits))
    _publish([setup, zip_path, release / "SHA256SUMS.txt", release / "build-info.txt"], ctx, outputs)
    # Last: the marker smoke needs, only after every check passed and dist\ is full.
    (ctx.build_dir / MARKER).write_bytes(f"commit {commit}\n".encode("ascii"))
    print(f"built {version} from {commit}: {ctx.dist_dir}")


def smoke_command(exe, argument):
    """The command line of one smoke run: a built program with --version or --self-check, nothing else."""
    exe = Path(exe)
    if exe.name not in (buildinfo.WINDOW_EXE, buildinfo.CONSOLE_EXE):
        raise BuildError(f"refusing to run {exe.name}: not a built program")
    if not isinstance(argument, str) or argument not in SMOKE_ARGUMENTS:
        raise BuildError(f"refusing to run {exe.name} with {argument!r}: only {' and '.join(SMOKE_ARGUMENTS)}")
    return [exe, argument]


def smoke(folder, build_dir, version, environ, run, commit):
    """Runs the built programs with --version and --self-check only, each with SMOKE_LIMIT.

    Only after a build of this commit passed every check (the marker under .build). The programs
    get the tools' cleaned environment, a fresh empty working folder and a fresh empty folder as
    LOCALAPPDATA, both under .build\\smoke, which must stay empty; no bytecode folder may appear in
    the built folder.
    """
    folder, build_dir = Path(folder), Path(build_dir)
    if build_dir.name != ".build":
        raise BuildError(f"refusing to smoke-test from {build_dir}: not a .build folder")
    marker = build_dir / MARKER
    if not marker.is_file() or marker.read_text(encoding="utf-8") != f"commit {commit}\n":
        raise BuildError(f"no build of commit {commit} passed its checks: run build first")
    window, console = folder / buildinfo.WINDOW_EXE, folder / buildinfo.CONSOLE_EXE
    if not (window.is_file() and console.is_file()):
        raise BuildError(f"no built programs in {folder}: run build first")
    local, work = build_dir / "smoke" / "localappdata", build_dir / "smoke" / "work"
    for path in (local, work):
        _remove_own(path, build_dir.parent)
        path.mkdir(parents=True)
    env = dict(tool_environment(environ, build_dir), LOCALAPPDATA=str(local))
    problems = []

    def left_behind(where):
        return [str(p.relative_to(where)) for p in sorted(where.rglob("*")) if p.is_file()]

    def start(exe, argument):
        return run(smoke_command(exe, argument), SMOKE_LIMIT, env=env, cwd=work)

    result = start(console, "--version")
    if result.returncode != 0 or result.stdout.strip() != f"{buildinfo.APP_NAME} {version}":
        problems.append(f"{console.name} --version: exit {result.returncode}, printed {result.stdout.strip()!r}")
    result = start(console, "--self-check")
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    print(result.stdout, end="")
    if result.returncode != 0 or not lines or not all(line.startswith("ok") for line in lines):
        problems.append(f"{console.name} --self-check: exit {result.returncode}")
    result = start(window, "--self-check")
    if result.returncode != 0:
        problems.append(f"{window.name} --self-check: exit {result.returncode}")
    problems += [f"bytecode folder: {p.relative_to(folder)}" for p in folder.rglob("__pycache__")]
    problems += [f"written under LOCALAPPDATA: {name}" for name in left_behind(local)]
    problems += [f"written in the working folder: {name}" for name in left_behind(work)]
    if problems:
        raise BuildError("smoke test failed:\n  " + "\n  ".join(problems))
    print("smoke test passed")


def command_smoke(ctx):
    version = read_version((ctx.repo / "leanrgbcontrol" / "__init__.py").read_text(encoding="utf-8"))
    smoke(ctx.folder, ctx.build_dir, version, ctx.environ, ctx.run, ctx.git(["rev-parse", "HEAD"]).strip())


def _git_runner(repo):
    def git(args):
        result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise BuildError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        return result.stdout
    return git


def default_context():
    repo = HERE.parent
    return Context(repo=repo, git=_git_runner(repo), run=run_limited, environ=os.environ, python=sys.executable,
                   python_info=python_info())


COMMANDS = {"venv": command_venv, "build": command_build, "smoke": command_smoke}


def main(argv=None, ctx=None):
    parser = argparse.ArgumentParser(prog="build.py", description="Builds the Windows release of LeanRGBControl.")
    parser.add_argument("command", choices=sorted(COMMANDS))
    args = parser.parse_args(argv)
    ctx = ctx or default_context()
    try:
        COMMANDS[args.command](ctx)
    except BuildError as error:
        print(f"build.py {args.command}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
