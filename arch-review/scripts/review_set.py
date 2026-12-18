"""Record file content by role and position. No paths are stored in the manifest."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def digest(path):
    before = path.stat()
    if not path.is_file():
        raise ValueError("Expected a regular file")
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (
            after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError("Input changed while reading")
    return h.hexdigest()


def sources(args):
    for group in ("basis", "item"):
        for i, path in enumerate(getattr(args, group), 1):
            yield f"{group}_{i:02d}", path


def capture(args):
    hashes = {}
    for key, path in sources(args):
        try:
            hashes[key] = digest(path)
        except (OSError, ValueError):
            raise ValueError(f"Cannot reliably read {key}") from None
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump({"format": "review-set-v1", "sha256": hashes}, stream, indent=2)
        stream.write("\n")
    print(f"Recorded {len(hashes)} files. Keep their order for verification.")
    return 0


def check(args):
    data = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    hashes = data["sha256"]
    if data["format"] != "review-set-v1" or not isinstance(hashes, dict):
        raise ValueError("Unsupported manifest")
    supplied = dict(sources(args))
    if set(hashes) != set(supplied):
        raise ValueError("Supply the original number of files for each role")
    code = 0
    for key, path in supplied.items():
        expected = hashes[key]
        if not isinstance(expected, str) or len(expected) != 64 or any(
                ch not in "0123456789abcdef" for ch in expected):
            raise ValueError("Invalid SHA-256")
        try:
            status = "unchanged" if digest(path) == expected else "different"
        except FileNotFoundError:
            status = "missing"
        except (OSError, ValueError):
            status = "unreadable"
            code = 2
        print(key, status)
        if status != "unchanged":
            code = max(code, 1)
    return code


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    new = sub.add_parser("capture")
    new.add_argument("--out", required=True, type=Path)
    old = sub.add_parser("check")
    old.add_argument("manifest", type=Path)
    for cmd in (new, old):
        cmd.add_argument("--basis", type=Path, action="append", default=[])
        cmd.add_argument("--item", type=Path, action="append", required=True)
    args = cli.parse_args()
    return capture(args) if args.command == "capture" else check(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FileExistsError:
        print("Output already exists. Choose a new manifest.", file=sys.stderr)
        sys.exit(2)
    except (ValueError, TypeError, OSError, KeyError) as error:
        print(str(error) if isinstance(error, ValueError) and not isinstance(
            error, (UnicodeError, json.JSONDecodeError)) else "Check files and manifest format.", file=sys.stderr)
        sys.exit(2)
