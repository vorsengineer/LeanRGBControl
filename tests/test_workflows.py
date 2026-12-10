"""The two GitHub workflows, read as text (no YAML library): pinned actions, one Python, least rights.

The helpers below understand only the plain layout these files use: two spaces per level, one key
per line, steps as "- " items.
"""
import importlib.util
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
RELEASE = WORKFLOWS / "release.yml"

PINNED = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1": "v7.0.1",
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0": "v7.1.0",
    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9": "v7.0.2",
    "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333": "v8.0.2",
}
INSTALL = "python -m pip install --require-hashes --no-deps -r requirements-ci.txt"
TESTS = "python -m pytest tests"


def _buildinfo():
    spec = importlib.util.spec_from_file_location("lrc_buildinfo_wf", REPO / "windows-build" / "buildinfo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _lines(path):
    return path.read_text(encoding="utf-8").splitlines()


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _meaningful(line):
    return line.strip() and not line.strip().startswith("#")


def _block(lines, key, indent=0):
    """The lines under the first `key:` at this indent, up to the next line at that indent or less."""
    for index, line in enumerate(lines):
        if _indent(line) == indent and line.strip().split(":", 1)[0] == key and _meaningful(line):
            body = []
            for later in lines[index + 1:]:
                if _meaningful(later) and _indent(later) <= indent:
                    break
                body.append(later)
            return line, body
    raise AssertionError(f"no {key}: at indent {indent}")


def _keys(body):
    """The meaningful lines of a block, stripped, comments dropped."""
    return [line.strip() for line in body if _meaningful(line)]


def _jobs(path):
    _, body = _block(_lines(path), "jobs")
    names = [line.strip().rstrip(":") for line in body if _meaningful(line) and _indent(line) == 2]
    return {name: _block(body, name, 2)[1] for name in names}


def _steps(job_body):
    """Each step of a job as its list of lines (the "- " line first)."""
    _, body = _block(job_body, "steps", 4)
    steps = []
    for line in body:
        if line.startswith("      - "):
            steps.append([line])
        elif steps and (not _meaningful(line) or _indent(line) > 6):
            steps[-1].append(line)
    return steps


def _runs(path):
    """(step lines, script lines) of every step with a run:."""
    found = []
    for job in _jobs(path).values():
        for step in _steps(job):
            for index, line in enumerate(step):
                if line.strip() == "run: |":
                    found.append((step, [later.strip() for later in step[index + 1:] if later.strip()]))
                elif line.strip().startswith("run:"):
                    raise AssertionError(f"a one-line run: {line.strip()}")
    return found


def test_both_workflows_exist():
    assert sorted(path.name for path in WORKFLOWS.iterdir()) == ["ci.yml", "release.yml"]


@pytest.mark.parametrize("path", [CI, RELEASE], ids=["ci", "release"])
def test_every_action_is_one_of_the_four_pinned_by_its_full_hash(path):
    uses = [re.fullmatch(r"\s*(?:- )?uses: (\S+) # (\S+)", line) for line in _lines(path) if "uses:" in line]
    assert uses and all(uses), [line for line in _lines(path) if "uses:" in line]
    for match in uses:
        name, version = match.groups()
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", name), name
        assert PINNED.get(name) == version, name


@pytest.mark.parametrize("path", [CI, RELEASE], ids=["ci", "release"])
def test_runner_python_checkout_and_no_secrets(path):
    text = path.read_text(encoding="utf-8")
    jobs = _jobs(path)
    runs_on = [line.strip() for job in jobs.values() for line in job if line.strip().startswith("runs-on:")]
    assert runs_on == ["runs-on: windows-2025"] * len(jobs)
    versions = re.findall(r"python-version: (.*)", text)
    assert versions and all(value.strip().strip("\"'") == _buildinfo().RELEASE_PYTHON for value in versions)
    for job in jobs.values():
        for step in _steps(job):
            if "actions/checkout@" in step[0]:
                assert "persist-credentials: false" in _keys(step), step
    assert "secrets." not in text


@pytest.mark.parametrize("path", [CI, RELEASE], ids=["ci", "release"])
def test_every_script_is_powershell_that_stops_on_a_failed_program(path):
    runs = _runs(path)
    assert runs
    for step, script in runs:
        assert "shell: pwsh" in _keys(step), step[0]
        assert any("$LASTEXITCODE" in line for line in script), step[0]
        assert not any("${{" in line for line in script), step[0]     # values reach scripts through env only


def test_ci_reads_only_and_runs_the_tests_on_every_change():
    lines = _lines(CI)
    assert _keys(_block(lines, "permissions")[1]) == ["contents: read"]
    assert _keys(_block(lines, "on")[1]) == ["push:", "branches: [main]", "pull_request:"]
    scripts = [line for _, script in _runs(CI) for line in script]
    assert INSTALL in scripts and TESTS in scripts
    assert scripts.index(INSTALL) < scripts.index(TESTS)


def test_release_runs_on_version_tags_only_one_at_a_time_with_no_rights_by_default():
    lines = _lines(RELEASE)
    assert _keys(_block(lines, "on")[1]) == ["push:", 'tags: ["v*"]']
    assert any(key.startswith("group: ") for key in _keys(_block(lines, "concurrency")[1]))
    assert "permissions: {}" in lines
    assert sorted(_jobs(RELEASE)) == ["build", "draft"]


def test_the_build_job_reads_only_never_in_a_fork_and_builds_in_order():
    build = _jobs(RELEASE)["build"]
    assert _keys(_block(build, "permissions", 4)[1]) == ["contents: read"]
    assert "if: ${{ !github.event.repository.fork }}" in _keys(build)
    text = "\n".join(build)
    assert "github.token" not in text
    checkout = next(step for step in _steps(build) if "actions/checkout@" in step[0])
    assert "fetch-depth: 0" in _keys(checkout)
    order = [
        "actions/checkout@",
        "git merge-base --is-ancestor $env:GITHUB_SHA origin/main",
        "actions/setup-python@",
        INSTALL,
        TESTS,
        'python windows-build\\prepare_runner.py --tag $env:GITHUB_REF_NAME --work-dir "$env:RUNNER_TEMP\\prepare"',
        "python windows-build\\build.py build",
        "python windows-build\\build.py smoke",
        "actions/upload-artifact@",
    ]
    places = [text.find(item) for item in order]
    assert -1 not in places, [item for item, place in zip(order, places) if place == -1]
    assert places == sorted(places)
    upload = _keys(next(step for step in _steps(build) if "actions/upload-artifact@" in step[0]))
    for key in ("name: release-files", "path: dist/*", "retention-days: 1", "if-no-files-found: error"):
        assert key in upload, key


def test_the_draft_job_writes_runs_no_project_code_and_makes_only_a_draft():
    draft = _jobs(RELEASE)["draft"]
    text = "\n".join(draft)
    keys = _keys(draft)
    assert "needs: build" in keys
    assert _keys(_block(draft, "permissions", 4)[1]) == ["contents: write"]
    assert "actions/checkout@" not in text
    assert "python" not in text.lower()
    uses = [step[0] for step in _steps(draft) if "uses:" in step[0]]
    assert len(uses) == 1 and "actions/download-artifact@" in uses[0]
    download = _keys(_steps(draft)[0])
    assert "name: release-files" in download and "path: release-files" in download
    runs = [(step, script) for step, script in _runs(RELEASE) if "\n".join(step) in text]
    assert len(runs) == 1
    step, script = runs[0]
    command = " ".join(line.rstrip("`").strip() for line in script)
    assert command.count("gh ") == 1 and "gh release create " in command
    for part in ("--draft", "--verify-tag", '--repo "$env:GITHUB_REPOSITORY"', '"$env:GITHUB_REF_NAME"',
                 "release-files\\LeanRGBControl-$version-setup.exe", "release-files\\LeanRGBControl-$version-win64.zip",
                 "release-files\\SHA256SUMS.txt", "release-files\\build-info.txt"):
        assert part in command, part
    assert "GH_TOKEN: ${{ github.token }}" in _keys(step)


def test_the_token_appears_only_in_the_draft_job():
    text = RELEASE.read_text(encoding="utf-8")
    draft = "\n".join(_jobs(RELEASE)["draft"])
    assert text.count("github.token") == draft.count("github.token") == 1
    assert "github.token" not in CI.read_text(encoding="utf-8")


def test_the_release_checklist_follows_the_workflow():
    text = (REPO / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    building = text.split("## Building the Windows release", 1)[1].split("\n## ", 1)[0]
    assert "**On GitHub's runners.**" in building and "release.yml" in building and "prepare_runner.py" in building
    assert _buildinfo().RELEASE_PYTHON in building
    checklist = text.split("## Release checklist", 1)[1].split("\n## ", 1)[0]
    steps = re.findall(r"^(\d+)\. ", checklist, re.MULTILINE)
    assert steps == [str(n) for n in range(1, 9)]
    for part in ("release.yml", "SHA256SUMS.txt", "Windows Security", "--self-check",
                 "https://www.microsoft.com/en-us/wdsi/filesubmission"):
        assert part in checklist, part
    assert "build.py build" not in checklist           # releases are built by the workflow, not by hand
