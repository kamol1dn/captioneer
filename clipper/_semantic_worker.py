"""Build or query a project's search index in a child process.

The MCP server must not load torch and transformers itself. It is a long-lived
stdio process that has already deadlocked once on Windows when a second OpenMP
runtime was mapped into it mid-ingest (see ``_transcribe_worker``), and an
embedding model held in memory costs every session about a gigabyte for as long
as the server lives. A fresh interpreter has neither problem: it loads the
model, answers, and exits.

Invoked by ``semantic.run_out_of_process``; writes one JSON object to ``--out``.
"""
import argparse
import json
import sys
from pathlib import Path


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, help="project id")
    ap.add_argument("--out", required=True)
    ap.add_argument("--query", default="")
    ap.add_argument("-k", type=int, default=8)
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    from . import semantic
    from .project import Project

    project = Project.load(a.project)
    if project is None:
        raise SystemExit(f"no such project: {a.project!r}")
    result = (semantic.build(project, force=a.force) if a.build
              else semantic.search(project, a.query, a.k))
    Path(a.out).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
