#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Internal flow runtime for pipeline state and background work.

This module intentionally knows nothing about UI, cloud accounts, or production
tools. It provides the small shared core the pipeline needs: atomic state merge,
duplicate-work protection, job heartbeats, and restart diagnostics.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _timestamp(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value or "")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _event_key(event: dict) -> str:
    data = event.get("data") or {}
    return "|".join(
        str(item or "")
        for item in (
            event.get("at"),
            event.get("role"),
            event.get("kind"),
            event.get("stage"),
            data.get("key"),
            event.get("text"),
        )
    )


def _merge_timed_map(current: dict, incoming: dict) -> dict:
    merged = copy.deepcopy(current or {})
    for key, value in (incoming or {}).items():
        old = merged.get(key)
        if not isinstance(value, dict) or not isinstance(old, dict):
            merged[key] = copy.deepcopy(value)
            continue
        if _timestamp(value.get("updated_at") or value.get("at")) >= _timestamp(
            old.get("updated_at") or old.get("at")
        ):
            merged[key] = copy.deepcopy(value)
    return merged


def merge_pipeline_state(current: dict | None, incoming: dict) -> dict:
    """Merge a possibly stale pipeline snapshot without losing newer work."""
    if not current:
        return copy.deepcopy(incoming)
    merged = copy.deepcopy(current)
    for key, value in incoming.items():
        if key in {"stages", "manual_stages"}:
            merged[key] = _merge_timed_map(current.get(key) or {}, value or {})
            continue
        if key in {"previz_batch", "storyboard_batch", "storyboard_missing"}:
            old = current.get(key) or {}
            new = value or {}
            if _timestamp(new.get("updated_at")) >= _timestamp(old.get("updated_at")):
                merged[key] = copy.deepcopy(new)
            continue
        if key == "events":
            events = []
            seen = set()
            for event in list(current.get("events") or []) + list(value or []):
                identity = _event_key(event)
                if identity in seen:
                    continue
                seen.add(identity)
                events.append(copy.deepcopy(event))
            events.sort(key=lambda item: str(item.get("at") or ""))
            merged[key] = events[-240:]
            continue
        if key == "notes":
            notes = []
            seen = set()
            for note in list(current.get("notes") or []) + list(value or []):
                identity = (note.get("at"), note.get("text"), note.get("model"))
                if identity in seen:
                    continue
                seen.add(identity)
                notes.append(copy.deepcopy(note))
            notes.sort(key=lambda item: str(item.get("at") or ""))
            merged[key] = notes
            continue
        merged[key] = copy.deepcopy(value)
    return merged


class AtomicJsonStore:
    def __init__(self) -> None:
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}

    def lock_for(self, path: Path) -> threading.RLock:
        key = str(path.resolve()).lower()
        with self._locks_guard:
            return self._locks.setdefault(key, threading.RLock())

    def read(self, path: Path) -> dict | None:
        if not path.exists():
            return None
        with self.lock_for(path):
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None

    def write(
        self,
        path: Path,
        value: dict,
        *,
        merge: Callable[[dict | None, dict], dict] | None = None,
    ) -> dict:
        with self.lock_for(path):
            current = self.read(path)
            value = copy.deepcopy(value)
            if merge and current:
                current_revision = int(current.get("_revision") or 0)
                incoming_revision = int(value.get("_revision") or 0)
                if incoming_revision < current_revision:
                    payload_value = merge(current, value)
                else:
                    payload_value = value
                payload_value["_revision"] = current_revision + 1
            else:
                payload_value = value
                if "id" in payload_value or "_revision" in payload_value:
                    payload_value["_revision"] = int(
                        (current or {}).get("_revision") or payload_value.get("_revision") or 0
                    ) + 1
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(payload_value, ensure_ascii=False, indent=2)
            last_error = None
            for attempt in range(6):
                temp = path.with_name(
                    f".{path.name}.{os.getpid()}.{threading.get_ident()}."
                    f"{uuid.uuid4().hex[:8]}.tmp"
                )
                try:
                    temp.write_text(payload, encoding="utf-8")
                    os.replace(temp, path)
                    return payload_value
                except OSError as exc:
                    last_error = exc
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass
            if last_error:
                raise last_error
            return payload_value


class FlowCoordinator:
    def __init__(self, journal_path: Path) -> None:
        self.journal_path = journal_path
        self.store = AtomicJsonStore()
        self._guard = threading.RLock()
        self._active: dict[str, dict] = {}
        self._journal = self.store.read(journal_path) or {"jobs": []}
        self._recover_journal()

    @staticmethod
    def job_key(run_id: str, kind: str) -> str:
        return f"{run_id}:{kind}"

    def _running_for_run(self, run_id: str) -> dict | None:
        for job in self._active.values():
            if job.get("run_id") == run_id and job.get("status") == "running":
                return job
        return None

    def _recover_journal(self) -> None:
        changed = False
        for job in self._journal.get("jobs") or []:
            if job.get("status") == "running":
                job["status"] = "interrupted"
                job["finished_at"] = now_iso()
                job["error"] = "控制台重启，后台任务被中断"
                changed = True
        if changed:
            self._persist()

    def _persist(self) -> None:
        jobs = list(self._journal.get("jobs") or [])[-500:]
        self._journal = {"updated_at": now_iso(), "jobs": jobs}
        self.store.write(self.journal_path, self._journal)

    def _upsert_journal(self, job: dict) -> None:
        jobs = self._journal.setdefault("jobs", [])
        for index, current in enumerate(jobs):
            if current.get("id") == job.get("id"):
                jobs[index] = copy.deepcopy(job)
                break
        else:
            jobs.append(copy.deepcopy(job))
        self._persist()

    def submit(
        self,
        run_id: str,
        kind: str,
        target: Callable[..., Any],
        *,
        args: tuple = (),
        kwargs: dict | None = None,
        label: str = "",
    ) -> dict:
        reserved = self.reserve(run_id, kind, label=label)
        if not reserved.get("ok"):
            return reserved
        return self.start_reserved(
            reserved["job"],
            target,
            args=args,
            kwargs=kwargs,
        )

    def reserve(self, run_id: str, kind: str, *, label: str = "") -> dict:
        key = self.job_key(run_id, kind)
        with self._guard:
            current = self._running_for_run(run_id)
            if current:
                return {
                    "ok": False,
                    "error": f"{current.get('label') or current.get('kind')}已经在运行",
                    "job": copy.deepcopy(current),
                }
            job = {
                "id": uuid.uuid4().hex,
                "key": key,
                "run_id": run_id,
                "kind": kind,
                "label": label or kind,
                "status": "running",
                "started_at": now_iso(),
                "heartbeat_at": now_iso(),
                "finished_at": None,
                "error": None,
            }
            self._active[key] = job
            self._upsert_journal(job)
        return {"ok": True, "job": copy.deepcopy(job)}

    def start_reserved(
        self,
        job: dict,
        target: Callable[..., Any],
        *,
        args: tuple = (),
        kwargs: dict | None = None,
    ) -> dict:
        run_id = str(job.get("run_id") or "")
        kind = str(job.get("kind") or "")
        def runner() -> None:
            try:
                target(*args, **(kwargs or {}))
            except Exception as exc:
                self.finish(run_id, kind, error=f"{exc}\n{traceback.format_exc(limit=12)}")
                return
            self.finish(run_id, kind)

        thread = threading.Thread(
            target=runner,
            daemon=True,
            name=f"flow-{kind}-{run_id}",
        )
        thread.start()
        return {"ok": True, "job": copy.deepcopy(job)}

    def execute(
        self,
        run_id: str,
        kind: str,
        target: Callable[..., Any],
        *,
        args: tuple = (),
        kwargs: dict | None = None,
        label: str = "",
    ) -> dict:
        key = self.job_key(run_id, kind)
        with self._guard:
            current = self._running_for_run(run_id)
            if current:
                return {
                    "ok": False,
                    "error": f"{current.get('label') or current.get('kind')}已经在运行",
                    "job": copy.deepcopy(current),
                }
            job = {
                "id": uuid.uuid4().hex,
                "key": key,
                "run_id": run_id,
                "kind": kind,
                "label": label or kind,
                "status": "running",
                "started_at": now_iso(),
                "heartbeat_at": now_iso(),
                "finished_at": None,
                "error": None,
            }
            self._active[key] = job
            self._upsert_journal(job)
        try:
            result = target(*args, **(kwargs or {}))
        except Exception as exc:
            self.finish(run_id, kind, error=f"{exc}\n{traceback.format_exc(limit=12)}")
            raise
        self.finish(run_id, kind)
        return result

    def heartbeat(self, run_id: str, kind: str, detail: dict | None = None) -> None:
        key = self.job_key(run_id, kind)
        with self._guard:
            job = self._active.get(key)
            if not job or job.get("status") != "running":
                return
            job["heartbeat_at"] = now_iso()
            if detail is not None:
                job["detail"] = copy.deepcopy(detail)
            self._upsert_journal(job)

    def finish(self, run_id: str, kind: str, error: str | None = None) -> None:
        key = self.job_key(run_id, kind)
        with self._guard:
            job = self._active.get(key)
            if not job:
                return
            job["status"] = "error" if error else "done"
            job["error"] = error
            job["heartbeat_at"] = now_iso()
            job["finished_at"] = now_iso()
            self._upsert_journal(job)
            self._active.pop(key, None)

    def release(self, run_id: str, kind: str) -> None:
        key = self.job_key(run_id, kind)
        with self._guard:
            job = self._active.get(key)
            if not job:
                return
            jobs = self._journal.setdefault("jobs", [])
            self._journal["jobs"] = [
                current for current in jobs if current.get("id") != job.get("id")
            ]
            self._active.pop(key, None)
            self._persist()

    def snapshot(self, run_id: str | None = None) -> dict:
        with self._guard:
            active = [
                copy.deepcopy(job)
                for job in self._active.values()
                if not run_id or job.get("run_id") == run_id
            ]
            recent = [
                copy.deepcopy(job)
                for job in reversed(self._journal.get("jobs") or [])
                if not run_id or job.get("run_id") == run_id
            ][:20]
        return {
            "active": active,
            "recent": recent,
            "running": len(active),
            "updated_at": now_iso(),
        }
