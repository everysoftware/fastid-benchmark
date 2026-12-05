# ruff: noqa: INP001
"""Атомарно добавляет сессию runner в явный manifest исследования."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

DEFAULT_STUDY_ID = "2026-12-04-m2m"
DEFAULT_COHORT = "hs256-direct-saturation-2000"


def session_from_log(log_path, repo_root):
    root = Path(repo_root).resolve()
    runs = (root / "results" / "runs").resolve()
    for line in Path(log_path).read_text(encoding="utf-8").splitlines():
        if line.startswith("Artifacts:"):
            raw_path = Path(line.partition(":")[2].strip())
            if not raw_path.is_absolute():
                message = "Первая строка Artifacts должна содержать абсолютный путь сессии"
                raise ValueError(message)
            session = raw_path.resolve()
            if session == runs or not session.is_relative_to(runs) or not session.is_relative_to(root):
                message = "Сессия Artifacts должна находиться внутри repo/results/runs"
                raise ValueError(message)
            return session.relative_to(root).as_posix()
    message = "Журнал не содержит строки Artifacts: <absolute session path>"
    raise ValueError(message)


def update_manifest(log_path, manifest_path, cohort=DEFAULT_COHORT, *, repo_root=None):
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[1]
    session_path = session_from_log(log_path, root)
    manifest_path = Path(manifest_path)
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") != 1 or not isinstance(manifest.get("entries"), list):
            message = "Существующий manifest должен соответствовать v1 и содержать entries"
            raise ValueError(message)
    else:
        manifest = {"schema_version": 1, "study_id": DEFAULT_STUDY_ID, "entries": []}
    for entry in manifest["entries"]:
        if entry.get("session_path") == session_path:
            return entry
    entry = {"session_path": session_path, "role": "main", "cohort": cohort, "include": True, "exclusion_reason": None}
    manifest["entries"].append(entry)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=manifest_path.parent,
            prefix=f".{manifest_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            json.dump(manifest, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary_path.replace(manifest_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return entry


def main(argv=None):
    parser = argparse.ArgumentParser(description="Добавление сессии runner в manifest v1")
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--cohort", default=DEFAULT_COHORT)
    args = parser.parse_args(argv)
    try:
        entry = update_manifest(args.log, args.manifest, args.cohort)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Manifest: {args.manifest}; session: {entry['session_path']}")


if __name__ == "__main__":
    main()
