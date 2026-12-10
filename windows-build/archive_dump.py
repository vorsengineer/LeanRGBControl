"""Write out what PyInstaller packed into each built executable, for build.py to check.

Runs only inside .build\venv, with -I, started by build.py:

    python -I archive_dump.py <output folder> <executable> [<executable> ...]

Per executable it writes <output folder>\<executable name>\toc.txt, one line per entry:
"<index><TAB><kind><TAB><typecode><TAB><name>", kind "carchive" for the executable's own archive and
"pyz" for the module archive inside it, and the entry's bytes as entries\<index> (decompressed; for
the module archive the marshalled code, not loaded). It reads the files only; nothing is run.
"""
import sys
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

PYZ_TYPECODE = "z"


def _typecode(entry, position):
    value = entry[position]
    return value if isinstance(value, str) else str(value)


def dump(executable, out):
    out.mkdir(parents=True, exist_ok=False)
    entries = out / "entries"
    entries.mkdir()
    lines = []

    def keep(kind, typecode, name, data):
        index = len(lines)
        (entries / str(index)).write_bytes(data or b"")
        lines.append(f"{index}\t{kind}\t{typecode}\t{name}\n")

    reader = CArchiveReader(str(executable))
    for name in sorted(reader.toc):
        typecode = _typecode(reader.toc[name], -1)          # (offset, length, full length, compressed, typecode)
        keep("carchive", typecode, name, reader.extract(name))
        if typecode == PYZ_TYPECODE:
            pyz = reader.open_embedded_archive(name)
            for module in sorted(pyz.toc):
                keep("pyz", _typecode(pyz.toc[module], 0), module, pyz.extract(module, raw=True))
    (out / "toc.txt").write_text("".join(lines), encoding="utf-8", newline="\n")


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    out = Path(argv[0])
    for executable in map(Path, argv[1:]):
        dump(executable, out / executable.name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
