# Contributing

## Running the tests

On Windows, from the repository's folder:

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest tests
```

The tests never reach a device, the registry or your real settings folder: `tests/conftest.py` blocks all three for every test. Keep it so in new tests.

The recordings under `tests/golden/recordings/` pin the bytes sent to each device. They are never edited or made again; a change that alters them changes what a device receives.

## Code and protocol facts

- Do not copy code from other projects that drive RGB devices. Bring protocol facts only, and say where each fact comes from: which device, which firmware, what was sent and what came back.
- A device report names the device, its firmware version and exactly what was tried. Say plainly what was not tried.
- When `tests/test_public_names.py` fails, it names the file and line. Reword that line; do not add an exception to the test.

## Licence

Contributions come under the MIT licence of [LICENSE](LICENSE).
