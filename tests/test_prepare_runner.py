"""windows-build/prepare_runner.py, with every download and program faked: no network, nothing installed.

Every folder has a space in its name, as a runner's temporary folder may.
"""
import hashlib
import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INIT_TEXT = '"""LeanRGBControl."""\n__version__ = "1.0.0"\n'
INNO_BYTES = b"MZ the Inno Setup installer"


@pytest.fixture(scope="module")
def prep():
    spec = importlib.util.spec_from_file_location("lrc_prepare_runner", REPO / "windows-build" / "prepare_runner.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _never(*args, **kwargs):
    raise AssertionError("a real download or program in a test")


@pytest.fixture(autouse=True)
def no_real_downloads_or_programs(prep, monkeypatch):
    monkeypatch.setattr(prep, "fetch_url", _never)
    monkeypatch.setattr(prep, "run_program", _never)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _docs_zip(prep, entries=None):
    """A documentation zip like python.org's: one top folder, license.html inside it."""
    if entries is None:
        top = prep.buildinfo.PYTHON_DOCS_PAGE.split("/")[0]
        entries = {f"{top}/index.html": "<html>index</html>", prep.buildinfo.PYTHON_DOCS_PAGE: "<html>page</html>",
                   f"{top}/library/os.html": "<html>os</html>"}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in entries.items():
            archive.writestr(name, text)
    return out.getvalue()


class Runner:
    """A fake runner: its downloads, its programs, its folders."""

    def __init__(self, prep, tmp_path, monkeypatch, docs_installed=False, licence=True, docs=None,
                 inno=INNO_BYTES, exit_code=0, writes_iscc=True):
        self.prep = prep
        self.repo = tmp_path / "the repo"
        self.repo.mkdir()
        self.work = tmp_path / "runner temp" / "work dir"
        self.base = tmp_path / "py thon"
        self.base.mkdir()
        if licence:
            (self.base / "LICENSE.txt").write_text("PSF", encoding="utf-8")
        if docs_installed:
            page = self.base / "Doc" / "html" / "license.html"
            page.parent.mkdir(parents=True)
            page.write_text("<html>page</html>", encoding="utf-8")
        self.docs = _docs_zip(prep) if docs is None else docs
        self.inno = inno
        self.exit_code = exit_code
        self.writes_iscc = writes_iscc
        self.fetched, self.ran = [], []
        # The pinned hashes are those of the real files; the fakes carry their own.
        monkeypatch.setattr(prep.buildinfo, "INNO_SETUP_SHA256", _sha(INNO_BYTES))
        monkeypatch.setattr(prep.buildinfo, "PYTHON_DOCS_SHA256", _sha(_docs_zip(prep)))

    def fetch(self, url, dest_path):
        self.fetched.append((url, Path(dest_path)))
        data = {self.prep.buildinfo.INNO_SETUP_URL: self.inno, self.prep.buildinfo.PYTHON_DOCS_URL: self.docs}[url]
        Path(dest_path).write_bytes(data)

    def run(self, command):
        self.ran.append(list(command))
        target = next(part for part in command if part.startswith("/DIR="))[len("/DIR="):]
        if self.writes_iscc:
            (Path(target) / "ISCC.exe").parent.mkdir(parents=True, exist_ok=True)
            (Path(target) / "ISCC.exe").write_bytes(b"MZ")
        return self.exit_code

    def prepare(self, python_version=None, work_dir=None, environ=None):
        return self.prep.prepare(environ or {}, self.work if work_dir is None else work_dir, self.repo, self.base,
                                 python_version or self.prep.buildinfo.RELEASE_PYTHON, self.fetch, self.run)

    def check_never_strayed(self):
        allowed = {self.prep.buildinfo.INNO_SETUP_URL, self.prep.buildinfo.PYTHON_DOCS_URL}
        assert {url for url, _ in self.fetched} <= allowed
        assert list(self.repo.iterdir()) == []


@pytest.fixture
def runner(prep, tmp_path, monkeypatch):
    def make(**kwargs):
        return Runner(prep, tmp_path, monkeypatch, **kwargs)
    return make


# --- refusals before anything is fetched --------------------------------------------------------

def test_refuses_another_python(prep, runner):
    r = runner()
    with pytest.raises(prep.PrepareError, match="3.13.17"):
        r.prepare(python_version="3.13.16")
    assert r.fetched == [] and r.ran == []


@pytest.mark.parametrize("inside", ["", "sub folder", "sub folder/deeper"])
def test_refuses_a_work_folder_in_the_checkout(prep, runner, inside):
    r = runner()
    with pytest.raises(prep.PrepareError, match="outside the checkout"):
        r.prepare(work_dir=r.repo / inside if inside else r.repo)
    assert r.fetched == [] and r.ran == []
    r.check_never_strayed()


def test_refuses_an_interpreter_without_its_licence_file(prep, runner):
    r = runner(licence=False, docs_installed=True)
    with pytest.raises(prep.PrepareError, match="LICENSE.txt"):
        r.prepare()
    assert r.fetched == [] and r.ran == []


def test_without_a_work_folder_the_runners_temporary_folder_is_used(prep, runner):
    r = runner(docs_installed=True)
    result = r.prep.prepare({"RUNNER_TEMP": str(r.work)}, None, r.repo, r.base, prep.buildinfo.RELEASE_PYTHON,
                            r.fetch, r.run)
    assert Path(result["LEANRGBCONTROL_ISCC"]) == r.work / "InnoSetup" / "ISCC.exe"
    with pytest.raises(prep.PrepareError, match="RUNNER_TEMP"):
        r.prep.prepare({}, None, r.repo, r.base, prep.buildinfo.RELEASE_PYTHON, r.fetch, r.run)


# --- Inno Setup ---------------------------------------------------------------------------------

def test_inno_setup_is_fetched_checked_and_installed_beside_the_runners_own(prep, runner):
    r = runner(docs_installed=True)
    result = r.prepare()
    installer = r.work / "innosetup-6.7.4.exe"
    assert r.fetched == [(prep.buildinfo.INNO_SETUP_URL, installer)]
    assert r.ran == [[str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
                      f"/DIR={r.work / 'InnoSetup'}"]]
    assert result == {"LEANRGBCONTROL_ISCC": str(r.work / "InnoSetup" / "ISCC.exe")}
    r.check_never_strayed()


def test_inno_setup_with_another_hash_is_deleted_and_never_run(prep, runner):
    r = runner(docs_installed=True, inno=b"MZ something else")
    with pytest.raises(prep.PrepareError, match="SHA-256"):
        r.prepare()
    assert not (r.work / "innosetup-6.7.4.exe").exists()
    assert r.ran == []
    r.check_never_strayed()


@pytest.mark.parametrize("exit_code, writes_iscc, why", [(1, True, "exit code 1"), (0, False, "ISCC.exe")])
def test_a_failed_inno_setup_install_is_refused(prep, runner, exit_code, writes_iscc, why):
    r = runner(docs_installed=True, exit_code=exit_code, writes_iscc=writes_iscc)
    with pytest.raises(prep.PrepareError, match=why):
        r.prepare()
    r.check_never_strayed()


# --- the Python documentation -------------------------------------------------------------------

def test_the_interpreters_own_page_means_nothing_is_fetched_for_it(prep, runner, capsys):
    r = runner(docs_installed=True)
    result = r.prepare()
    assert [url for url, _ in r.fetched] == [prep.buildinfo.INNO_SETUP_URL]
    assert "LEANRGBCONTROL_PYTHON_DOCS" not in result
    assert "documentation" in capsys.readouterr().out


def test_without_the_page_the_documentation_is_fetched_and_unpacked_outside_the_checkout(prep, runner):
    r = runner()
    result = r.prepare()
    assert [url for url, _ in r.fetched] == [prep.buildinfo.INNO_SETUP_URL, prep.buildinfo.PYTHON_DOCS_URL]
    assert all(r.work in dest.parents for _, dest in r.fetched)
    folder = Path(result["LEANRGBCONTROL_PYTHON_DOCS"])
    assert (folder / "license.html").read_text(encoding="utf-8") == "<html>page</html>"
    assert r.work in folder.parents
    assert set(result) == {"LEANRGBCONTROL_ISCC", "LEANRGBCONTROL_PYTHON_DOCS"}
    r.check_never_strayed()


def test_documentation_with_another_hash_is_deleted_and_not_unpacked(prep, runner):
    r = runner(docs=_docs_zip(prep, {"python-3.13.17-docs-html/license.html": "<html>other</html>"}))
    with pytest.raises(prep.PrepareError, match="SHA-256"):
        r.prepare()
    zip_path = r.work / "python-3.13.17-docs-html.zip"
    assert not zip_path.exists()
    assert not list(r.work.rglob("license.html"))
    r.check_never_strayed()


@pytest.mark.parametrize("bad", ["../../outside.html", "..\\..\\outside.html", "/outside.html", "C:/outside.html"])
def test_a_zip_entry_that_would_land_outside_is_refused(prep, runner, monkeypatch, tmp_path, bad):
    entries = {prep.buildinfo.PYTHON_DOCS_PAGE: "<html>page</html>", bad: "<html>planted</html>"}
    docs = _docs_zip(prep, entries)
    r = runner(docs=docs)
    monkeypatch.setattr(prep.buildinfo, "PYTHON_DOCS_SHA256", _sha(docs))
    with pytest.raises(prep.PrepareError, match="outside"):
        r.prepare()
    assert not (tmp_path / "outside.html").exists()
    assert not (tmp_path / "runner temp" / "outside.html").exists()
    assert not list(r.work.rglob("license.html"))                # nothing unpacked at all
    r.check_never_strayed()


def test_a_zip_without_the_page_is_refused(prep, runner, monkeypatch):
    docs = _docs_zip(prep, {"python-3.13.17-docs-html/index.html": "<html>index</html>"})
    r = runner(docs=docs)
    monkeypatch.setattr(prep.buildinfo, "PYTHON_DOCS_SHA256", _sha(docs))
    with pytest.raises(prep.PrepareError, match="license.html"):
        r.prepare()


# --- the tag ------------------------------------------------------------------------------------

def test_the_tag_must_be_v_and_the_version(prep):
    prep.check_tag("v1.0.0", INIT_TEXT)
    for tag in ("1.0.0", "v1.0.1", "v1.0.0-rc1", "V1.0.0", "v1.0.0 ", ""):
        with pytest.raises(prep.PrepareError):
            prep.check_tag(tag, INIT_TEXT)
    with pytest.raises(prep.PrepareError):
        prep.check_tag("v1.0.0", "no version here\n")


# --- the command line ---------------------------------------------------------------------------

def _main_setup(prep, runner, monkeypatch, tmp_path, docs_installed=True):
    r = runner(docs_installed=docs_installed)
    monkeypatch.setattr(prep, "fetch_url", r.fetch)
    monkeypatch.setattr(prep, "run_program", r.run)
    monkeypatch.setattr(prep, "interpreter", lambda: (str(r.base), prep.buildinfo.RELEASE_PYTHON))
    monkeypatch.setattr(prep, "REPO", r.repo)
    (r.repo / "leanrgbcontrol").mkdir()
    (r.repo / "leanrgbcontrol" / "__init__.py").write_text(INIT_TEXT, encoding="utf-8")
    env_file = tmp_path / "github env" / "env file"
    env_file.parent.mkdir()
    env_file.write_text("EARLIER=1\n", encoding="utf-8")
    return r, env_file


def test_main_appends_the_variables_to_github_env(prep, runner, monkeypatch, tmp_path, capsys):
    r, env_file = _main_setup(prep, runner, monkeypatch, tmp_path, docs_installed=False)
    environ = {"GITHUB_ENV": str(env_file), "RUNNER_TEMP": str(r.work)}
    assert prep.main(["--tag", "v1.0.0"], environ) == 0, capsys.readouterr().err
    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "EARLIER=1"
    assert sorted(lines[1:]) == sorted([f"LEANRGBCONTROL_ISCC={r.work / 'InnoSetup' / 'ISCC.exe'}",
                                        f"LEANRGBCONTROL_PYTHON_DOCS={r.work / 'PythonDocs' / 'python-3.13.17-docs-html'}"])
    out = capsys.readouterr().out
    assert "Inno Setup" in out and "documentation" in out


def test_main_takes_a_work_folder(prep, runner, monkeypatch, tmp_path, capsys):
    r, env_file = _main_setup(prep, runner, monkeypatch, tmp_path)
    other = tmp_path / "other work"
    assert prep.main(["--work-dir", str(other)], {"GITHUB_ENV": str(env_file)}) == 0, capsys.readouterr().err
    assert env_file.read_text(encoding="utf-8") == f"EARLIER=1\nLEANRGBCONTROL_ISCC={other / 'InnoSetup' / 'ISCC.exe'}\n"


@pytest.mark.parametrize("argv, environ_extra, why", [
    (["--tag", "v1.0.1"], {}, "v1.0.0"),
    (["--tag", "v1.0.0"], {"GITHUB_ENV": None}, "GITHUB_ENV"),
    (["--tag", "v1.0.0", "--work-dir", "INSIDE"], {}, "outside the checkout"),
])
def test_main_refuses_with_a_plain_message_and_appends_nothing(prep, runner, monkeypatch, tmp_path, capsys,
                                                                argv, environ_extra, why):
    r, env_file = _main_setup(prep, runner, monkeypatch, tmp_path)
    environ = {"GITHUB_ENV": str(env_file), "RUNNER_TEMP": str(r.work), **environ_extra}
    environ = {key: value for key, value in environ.items() if value is not None}
    argv = [str(r.repo / "build temp") if part == "INSIDE" else part for part in argv]
    assert prep.main(argv, environ) == 1
    err = capsys.readouterr().err
    assert why in err and "Traceback" not in err
    assert env_file.read_text(encoding="utf-8") == "EARLIER=1\n"
    if why == "v1.0.0":
        assert r.fetched == [] and r.ran == []                   # the tag is checked first
