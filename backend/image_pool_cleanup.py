"""Reviewed duplicate plans and recoverable per-image deletion transactions."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

from .atomic_write import write_text_atomic
from .image_pool import list_media_images
from .image_pool_backup import original_file, original_label_file
from .image_status import _lock as status_lock, read_status_rows, remove_status_row
from .label_store import require_unique_label, workspace_lock
from .workspace_layout import WorkspaceLayout, label_candidates


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _optional_hash(path: Path) -> str | None:
    try:
        return _sha256_file(path)
    except FileNotFoundError:
        return None


def _choose_keeper(filenames: list[str], with_status: set[str]) -> str:
    return min(filenames, key=lambda name: (name not in with_status, len(name), name.casefold(), name))


def find_image_pool_duplicates(layout: WorkspaceLayout) -> dict[str, Any]:
    with workspace_lock(layout), status_lock(layout.image_status):
        rows = {row["filename"]: row for row in read_status_rows(layout)}
        images = [layout.media / name for name in list_media_images(layout)]
        with_status = set(rows)
        by_size: dict[int, list[Path]] = {}
        stem_index: dict[str, list[str]] = {}
        for image in images:
            by_size.setdefault(image.stat().st_size, []).append(image)
            stem_index.setdefault(image.stem.casefold(), []).append(image.name)
        label_candidates_by_stem = {stem: tuple(names) for stem, names in stem_index.items()}
        groups = []
        for size, candidates in by_size.items():
            if len(candidates) < 2:
                continue
            by_hash: dict[str, list[Path]] = {}
            for image in candidates:
                by_hash.setdefault(_sha256_file(image), []).append(image)
            for digest, matches in by_hash.items():
                if len(matches) < 2:
                    continue
                names = sorted(path.name for path in matches)
                labels = {n: _optional_hash(layout.image_label_file(n)) for n in names}
                proposals = {n: _optional_hash(layout.path("proposals") / f"{n}.json") for n in names}
                present_labels = {v for v in labels.values() if v is not None}
                clf = {rows[n].get("clf_class") for n in names if n in rows and rows[n].get("clf_class")}
                states = {json.dumps({k: v for k, v in rows[n].items() if k != "filename"}, sort_keys=True) for n in names if n in rows}
                have_proposals = any(proposals.values())
                have_status = not with_status.isdisjoint(names)
                complete = [n for n in names
                            if (not present_labels or labels[n] is not None)
                            and (not have_proposals or proposals[n] is not None)
                            and (not have_status or n in rows)]
                conflict = (len(present_labels) > 1 or len(clf) > 1 or len(states) > 1
                            or len(set(proposals.values()) - {None}) > 1 or not complete)
                try:
                    for name in names:
                        require_unique_label(layout, name, candidates=label_candidates_by_stem)
                except ValueError:
                    conflict = True
                annotated = {n for n in names if labels[n] or rows.get(n, {}).get("reviewed") == "1"}
                keeper = _choose_keeper(complete or names, annotated or with_status)
                groups.append({"hash": digest, "size": size, "count": len(names), "filenames": names,
                               "inMetadata": [n for n in names if n in rows], "keeper": keeper,
                               "remove": [] if conflict else [n for n in names if n != keeper],
                               "conflict": conflict, "labels": labels, "proposals": proposals,
                               "status": {n: rows.get(n) for n in names}})
        groups.sort(key=lambda g: (-g["count"], g["filenames"][0]))
        plan_id = hashlib.sha256(json.dumps(groups, sort_keys=True).encode()).hexdigest()
        return {"ok": True, "totalImages": len(images), "groupCount": len(groups),
                "duplicateFiles": sum(len(g["remove"]) for g in groups), "planId": plan_id, "groups": groups}


def delete_pool_image_completely(layout: WorkspaceLayout, filename: str) -> dict[str, Any]:
    with workspace_lock(layout), status_lock(layout.image_status):
        name = Path(str(filename).replace("\\", "/")).name
        if name != filename:
            raise ValueError("Invalid media filename.")
        label = require_unique_label(layout, name)
        image = layout.media / name
        if not image.is_file():
            raise FileNotFoundError(f"Image not found in media: {name}")
        backups = [original_file(layout, f"media/{name}"),
                   *(original_label_file(layout, c) for c in label_candidates(f"media/{name}"))]
        paths = [image, label, layout.path("proposals") / f"{name}.json", *backups]
        paths = list(dict.fromkeys(p for p in paths if p.is_file()))
        snapshot = layout.image_status.read_bytes() if layout.image_status.exists() else None
        recovery = layout.root / "backups" / "trash" / uuid.uuid4().hex
        journal = recovery / "transaction.json"
        record = {"status": "preparing", "filename": name, "paths": [layout.relative(p) for p in paths]}
        write_text_atomic(journal, json.dumps(record))
        if snapshot is not None:
            (recovery / "status.before.csv").write_bytes(snapshot)
        moved = []
        try:
            for path in paths:
                target = recovery / "files" / layout.relative(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, target)
                moved.append((path, target))
            removed_status = remove_status_row(layout, name)
            record["status"] = "committed"
            write_text_atomic(journal, json.dumps(record))
        except Exception as error:
            rollback_errors = []
            for original, saved in reversed(moved):
                try:
                    if original.exists():
                        raise FileExistsError(f"Cannot overwrite a concurrent file: {original}")
                    os.replace(saved, original)
                except OSError as rollback_error:
                    rollback_errors.append(str(rollback_error))
            try:
                current = layout.image_status.read_bytes() if layout.image_status.exists() else None
                if current != snapshot:
                    if snapshot is None:
                        layout.image_status.unlink(missing_ok=True)
                    else:
                        write_text_atomic(layout.image_status, snapshot.decode("utf-8"))
            except OSError as rollback_error:
                rollback_errors.append(str(rollback_error))
            record.update(status="rollback_failed" if rollback_errors else "rolled_back", errors=rollback_errors)
            try:
                write_text_atomic(journal, json.dumps(record))
            except OSError:
                pass
            return {"ok": False, "filename": name, "deletedPaths": [], "deletedExtras": [],
                    "failedPaths": [{"path": layout.relative(image), "error": str(error) + (f"; rollback incomplete, recover from {recovery}" if rollback_errors else ""), "phase": "transaction"}],
                    "rolledBack": not rollback_errors, "recoveryPath": str(recovery), "rollbackErrors": rollback_errors}
        return {"ok": True, "filename": name, "deletedPaths": [layout.relative(p) for p in paths],
                "deletedExtras": ["status row"] if removed_status else [], "failedPaths": [], "recoveryPath": str(recovery)}


def clear_image_pool_duplicates(layout: WorkspaceLayout, plan_id: str | None = None) -> dict[str, Any]:
    with workspace_lock(layout), status_lock(layout.image_status):
        scan = find_image_pool_duplicates(layout)
        if not plan_id or scan["planId"] != plan_id:
            raise ValueError("Duplicate plan changed or was not confirmed. Scan and confirm the current plan again.")
        results, failed = [], []
        for group in scan["groups"]:
            for name in group["remove"]:
                try:
                    result = delete_pool_image_completely(layout, name)
                    results.append(result)
                    if not result["ok"]:
                        failed.append(result)
                except (OSError, ValueError) as error:
                    failed.append({"filename": name, "error": str(error)})
        return {"ok": not failed, "removedCount": sum(bool(r["ok"]) for r in results),
                "groupsProcessed": len(scan["groups"]), "plan": scan["groups"], "deleted": results,
                "failed": failed, "blockedGroups": sum(bool(g["conflict"]) for g in scan["groups"]),
                "scan": {key: scan[key] for key in ("totalImages", "groupCount", "duplicateFiles")}}
