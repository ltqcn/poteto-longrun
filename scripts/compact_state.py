#!/usr/bin/env python3
"""
Compact .poteto/TASKS.json by archiving 'done' tasks into .poteto/TASKS.archive.json
while preserving completed_ids for DAG dependency resolution. Uses atomic renames.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def main() -> int:
    repo = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    tasks_path = repo / ".poteto/TASKS.json"
    archive_path = repo / ".poteto/TASKS.archive.json"

    if not tasks_path.is_file():
        print(f"[COMPACT] Missing {tasks_path}", file=sys.stderr)
        return 1

    data = json.loads(tasks_path.read_text(encoding="utf-8"))
    completed_ids = set(data.get("completed_ids", []))
    active_tasks = []
    newly_archived = []

    for task in data.get("tasks", []):
        if task.get("status") == "done":
            completed_ids.add(task["id"])
            task["archived_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            newly_archived.append(task)
        else:
            active_tasks.append(task)

    if not newly_archived:
        print("[COMPACT] No completed tasks to archive.")
        return 0

    if archive_path.is_file():
        archive_data = json.loads(archive_path.read_text(encoding="utf-8"))
    else:
        archive_data = {"archived_tasks": []}

    archive_data["archived_tasks"].extend(newly_archived)
    atomic_write_json(archive_path, archive_data)

    data["completed_ids"] = sorted(completed_ids)
    data["tasks"] = active_tasks
    atomic_write_json(tasks_path, data)

    print(
        f"[COMPACT] Archived {len(newly_archived)} tasks -> .poteto/TASKS.archive.json "
        f"(active: {len(active_tasks)}, total completed: {len(completed_ids)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
