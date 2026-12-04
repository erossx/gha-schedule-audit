"""Build a standalone Python zip application from the source tree."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    entrypoint = b"from gha_schedule_audit.__main__ import main\n\nraise SystemExit(main())\n"
    with ZipFile(args.output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("__main__.py", entrypoint)
        for path in [root / "LICENSE", *sorted((root / "gha_schedule_audit").glob("*.py"))]:
            archive.write(path, path.relative_to(root).as_posix())


if __name__ == "__main__":
    main()
