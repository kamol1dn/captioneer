"""Serve a project's review page, and keep what the reviewer does on it.

The review page opens from disk, but a page opened from disk cannot write a
file, so anything typed on it (names, flagged shots, a corrected body range,
verdicts on clips) lived only in that browser. Served from here instead, the
page posts its notes as they change and this writes them beside the page as
``review.notes.json``. That file is then the one place the notes live: the page
loads it on opening, in any browser, and ``clipper.process`` and the planning
session read it.

Two things a plain static server does not do are needed:

* byte ranges, or the browser cannot seek in the video;
* accepting the notes. Only ``review.notes.json`` in a folder that holds a
  ``review.html`` may be written, and only as JSON, so the page cannot be used
  to write anything else anywhere else.

It listens on this computer only.

    python -m clipper.review_server <project id> [--port 8791]
"""
import json
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import paths

NOTES_NAME = "review.notes.json"
MAX_NOTES_BYTES = 2_000_000


def notes_path(project) -> Path:
    return project.dir / NOTES_NAME


def read_notes(project) -> dict:
    """The reviewer's notes: ``{names, body, flags, clips}``; empty if none."""
    return paths.read_json(notes_path(project), {}) or {}


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def end_headers(self):
        # The page and its notes change between loads; never serve a stale one.
        if self.path.split("?")[0].endswith((".html", ".json")):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        path = self.translate_path(self.path)
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d*)-(\d*)$", rng or "")
        if not m or not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        first = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2) or 0))
        last = min(int(m.group(2)) if m.group(1) and m.group(2) else size - 1, size - 1)
        if first > last:
            self.send_error(416)
            return None
        f = open(path, "rb")
        f.seek(first)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.send_header("Content-Length", str(last - first + 1))
        self.end_headers()
        self._left = last - first + 1
        return f

    def copyfile(self, source, outputfile):
        left = getattr(self, "_left", None)
        if left is None:
            return super().copyfile(source, outputfile)
        self._left = None
        try:
            while left > 0:
                buf = source.read(min(1 << 16, left))
                if not buf:
                    break
                outputfile.write(buf)
                left -= len(buf)
        except ConnectionError:
            pass                      # the browser moved on to another range

    def do_POST(self):
        target = Path(self.translate_path(self.path.split("?")[0]))
        root = Path(self.directory).resolve()
        try:
            inside = root in target.resolve().parents
        except OSError:
            inside = False
        length = int(self.headers.get("Content-Length") or 0)
        # Beside a review page, and nowhere else: a notes file belongs to a page.
        if (target.name != NOTES_NAME or not inside
                or not (target.parent / "review.html").is_file()):
            self.send_error(403, "only review.notes.json beside a review page may be written")
            return
        if not 0 < length <= MAX_NOTES_BYTES:
            self.send_error(413)
            return
        try:
            notes = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(notes, dict):
                raise ValueError("notes must be an object")
        except (ValueError, UnicodeDecodeError) as e:
            self.send_error(400, str(e))
            return
        paths.write_json_atomic(target, notes)
        self.send_response(204)
        self.end_headers()


def serve(root: str, port: int = 8791) -> ThreadingHTTPServer:
    handler = lambda *a, **k: Handler(*a, directory=str(root), **k)
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main(argv=None) -> None:
    import argparse

    from .project import Project

    ap = argparse.ArgumentParser(description="serve a project's review page "
                                 "and save the reviewer's notes into the project")
    ap.add_argument("project_id")
    ap.add_argument("--port", type=int, default=8791)
    args = ap.parse_args(argv)
    project = Project.load(args.project_id)
    if project is None:
        raise SystemExit(f"no project {args.project_id!r}")
    page = project.dir / "review.html"
    cam = project.camera(project.primary_audio_camera)
    # The page plays the video by relative path, so serve a folder holding both.
    root = Path(os.path.commonpath([str(page.resolve()), str(Path(cam.path).resolve())]))
    if root.is_file():
        root = root.parent
    url = f"http://localhost:{args.port}/{page.resolve().relative_to(root).as_posix()}"
    server = serve(str(root), args.port)
    print(f"review page: {url}\nnotes are saved to {notes_path(project)}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
