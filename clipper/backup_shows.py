"""Pack the private client folders in shows/ for an off-machine backup.

    python -m clipper.backup_shows pack [show ...]   zip each show changed since its last backup
    python -m clipper.backup_shows mark <zip ...>    record those zips as sent
    python -m clipper.backup_shows restore <zip> <empty folder>

A zip holds the show's files as they are now (uncommitted ones too) and, when
the show is a git repo, `history.bundle` with every commit. Sending the zip
is the caller's job; `mark` runs only after the upload worked, so a failed
upload is packed again next time. State and zips stay in shows/.backup/.
"""
import argparse
import hashlib
import json
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from caption_engine.shows import root as shows_root

BUNDLE = "history.bundle"
MANIFEST = "backup.json"
SKIP_DIRS = {".git", "__pycache__", "node_modules"}


def _files(show: Path) -> list[Path]:
    return sorted(p for p in show.rglob("*")
                  if p.is_file() and not SKIP_DIRS & set(p.relative_to(show).parts))


def _git(show: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(show), *args], check=True,
                          capture_output=True, text=True).stdout


def fingerprint(show: Path) -> str:
    """Changes when a file's name or content changes, or a commit is added."""
    h = hashlib.sha256()
    for p in _files(show):
        h.update(p.relative_to(show).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    if (show / ".git").exists():
        h.update(_git(show, "for-each-ref", "--format=%(objectname) %(refname)").encode())
    return h.hexdigest()


def _state(root: Path) -> dict:
    f = root / ".backup" / "state.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def pack(root: Path, names: list[str] | None = None) -> list[Path]:
    """Zip the shows (and `_shared`) that changed since `mark`; a named show is packed regardless."""
    state, out = _state(root), []
    shows = [root / n for n in names] if names else sorted(
        d for d in root.iterdir() if d.is_dir() and not d.name.startswith("."))
    for show in shows:
        if not show.is_dir():
            raise SystemExit(f"no such show: {show.name}")
        fp = fingerprint(show)
        if not names and state.get(show.name, {}).get("fingerprint") == fp:
            continue
        (root / ".backup").mkdir(exist_ok=True)
        target = root / ".backup" / f"{show.name}_{time.strftime('%Y-%m-%d_%H%M%S')}.zip"
        with tempfile.TemporaryDirectory() as tmp, \
                zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for p in _files(show):
                z.write(p, f"{show.name}/{p.relative_to(show).as_posix()}")
            if (show / ".git").exists() and _git(show, "for-each-ref").strip():
                bundle = Path(tmp) / BUNDLE
                _git(show, "bundle", "create", str(bundle), "--all")
                z.write(bundle, BUNDLE)
            z.writestr(MANIFEST, json.dumps({"show": show.name, "fingerprint": fp}))
        out.append(target)
    return out


def _manifest(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read(MANIFEST))


def mark(root: Path, zips: list[Path]) -> None:
    state = _state(root)
    for path in zips:
        m = _manifest(path)
        state[m["show"]] = {"fingerprint": m["fingerprint"], "zip": path.name}
    (root / ".backup" / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def restore(path: Path, dest: Path) -> Path:
    """Rebuild a show in an empty folder: its history first, then the saved files on top."""
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"{dest} is not empty; restore into a new folder")
    name = _manifest(path)["show"]
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as tmp:
        z.extractall(tmp)
        show = dest / name
        bundle = Path(tmp) / BUNDLE
        if bundle.exists():
            subprocess.run(["git", "clone", "-q", "--no-checkout", str(bundle), str(show)], check=True)
            _git(show, "remote", "remove", "origin")
            _git(show, "reset", "-q")
        for p in sorted((Path(tmp) / name).rglob("*")):
            if p.is_file():
                target = show / p.relative_to(Path(tmp) / name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(p.read_bytes())
    return show


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pack").add_argument("shows", nargs="*")
    sub.add_parser("mark").add_argument("zips", nargs="+", type=Path)
    r = sub.add_parser("restore")
    r.add_argument("zip", type=Path)
    r.add_argument("dest", type=Path)
    a = ap.parse_args()
    root = shows_root()
    if a.cmd == "pack":
        zips = pack(root, a.shows)
        for z in zips:
            print(f"{z}  {z.stat().st_size / 1e6:.1f} MB")
        if not zips:
            print("nothing changed since the last backup")
    elif a.cmd == "mark":
        mark(root, a.zips)
        print("marked as sent:", ", ".join(z.name for z in a.zips))
    else:
        print("restored to", restore(a.zip, a.dest))


if __name__ == "__main__":
    main()
