"""backup_shows: a client folder survives a lost drive, uncommitted edits included.

Run: venv\\Scripts\\python.exe -m clipper.tests.test_backup_shows
"""
import subprocess
import sys
import tempfile
from pathlib import Path

from clipper.backup_shows import mark, pack, restore

_failures = []


def check(cond, msg):
    if not cond:
        _failures.append(msg)
    return cond


def _git(d, *args):
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _show(root):
    show = root / "acme"
    show.mkdir(parents=True)
    (show / "RULES.md").write_bytes(b"one\r\n")
    (show / "old.md").write_bytes(b"old\n")
    _git(show, "init", "-q")
    _git(show, "add", ".")
    _git(show, "commit", "-qm", "first")
    (show / "RULES.md").write_bytes("two oʻ\n".encode())  # uncommitted
    (show / "old.md").unlink()                             # uncommitted delete
    (show / "new.md").write_bytes(b"new\n")                # untracked
    return show


def test_restore_brings_back_files_and_history():
    with tempfile.TemporaryDirectory() as t:
        show = _show(Path(t) / "shows")
        back = restore(pack(show.parent)[0], Path(t) / "back")
        check((back / "RULES.md").read_bytes() == (show / "RULES.md").read_bytes(), "uncommitted edit lost")
        check((back / "new.md").exists(), "untracked file lost")
        check(not (back / "old.md").exists(), "deleted file came back")
        check(_git(back, "rev-parse", "HEAD") == _git(show, "rev-parse", "HEAD"), "history lost")
        check(_git(back, "status", "--short") == _git(show, "status", "--short"), "git status differs")


def test_only_changed_shows_are_packed_and_only_after_mark():
    with tempfile.TemporaryDirectory() as t:
        show = _show(Path(t) / "shows")
        first = pack(show.parent)
        check(len(pack(show.parent)) == 1, "a backup that was never sent must be packed again")
        mark(show.parent, first)
        check(pack(show.parent) == [], "an unchanged show was packed")
        (show / "RULES.md").write_bytes(b"three\n")
        check(len(pack(show.parent)) == 1, "a changed show was missed")


def test_restore_refuses_a_folder_with_files():
    with tempfile.TemporaryDirectory() as t:
        show = _show(Path(t) / "shows")
        z = pack(show.parent)[0]
        try:
            restore(z, show)
        except SystemExit:
            return
        check(False, "restored over existing files")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        before = len(_failures)
        try:
            t()
        except Exception as e:
            _failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
        print(f"  {'ok' if len(_failures) == before else 'FAIL':4}  {t.__name__}")
    print()
    if _failures:
        print(f"{len(_failures)} failure(s):")
        for f in _failures:
            print("  -", f)
        return 1
    print(f"all {len(tests)} tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
