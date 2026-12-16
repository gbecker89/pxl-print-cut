"""SQLite-backed project library with folders, tags, and artwork reference protection."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_tags(tags: List[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for t in tags:
        clean = t.strip().lower()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


class ProjectLibrary:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    folder TEXT NOT NULL DEFAULT 'General',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '',
                    thumb_art_id TEXT,
                    summary TEXT NOT NULL DEFAULT '',
                    config_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "folder": row["folder"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "notes": row["notes"] or "",
            "thumb_art_id": row["thumb_art_id"],
            "thumb_url": f"/api/artworks/{row['thumb_art_id']}/image" if row["thumb_art_id"] else None,
            "summary": row["summary"] or "",
            "config": json.loads(row["config_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_projects(
        self,
        folder: Optional[str] = None,
        tag: Optional[str] = None,
        q: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()

        all_items = [self._row_to_dict(r) for r in rows]

        folder_counts: Dict[str, int] = {}
        tag_counts: Dict[str, int] = {}
        for item in all_items:
            f = item["folder"] or "General"
            folder_counts[f] = folder_counts.get(f, 0) + 1
            for t in item["tags"]:
                tag_counts[t] = tag_counts.get(t, 0) + 1

        filtered = all_items
        if folder and folder != "__all__":
            filtered = [p for p in filtered if p["folder"].lower() == folder.lower()]
        if tag:
            tl = tag.strip().lower()
            filtered = [p for p in filtered if tl in p["tags"]]
        if q:
            ql = q.strip().lower()
            filtered = [
                p
                for p in filtered
                if ql in p["name"].lower()
                or ql in p["folder"].lower()
                or ql in p["notes"].lower()
                or ql in p["summary"].lower()
                or any(ql in t for t in p["tags"])
            ]

        return {
            "total": len(all_items),
            "projects": filtered,
            "folders": [
                {"name": k, "count": v}
                for k, v in sorted(folder_counts.items(), key=lambda kv: kv[0].lower())
            ],
            "tags": [
                {"name": k, "count": v}
                for k, v in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            ],
        }

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def save_project(
        self,
        name: str,
        folder: str,
        tags: List[str],
        notes: str,
        config: Dict[str, Any],
        summary: str,
        thumb_art_id: Optional[str],
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = _utc_now()
        clean_folder = folder.strip() or "General"
        clean_name = name.strip() or "Untitled Project"
        clean_tags = _clean_tags(tags)

        with self._conn() as conn:
            existing = None
            if project_id:
                existing = conn.execute(
                    "SELECT id, created_at FROM projects WHERE id = ?", (project_id,)
                ).fetchone()

            if existing:
                pid = existing["id"]
                conn.execute(
                    """
                    UPDATE projects
                    SET name = ?, folder = ?, tags_json = ?, notes = ?,
                        thumb_art_id = ?, summary = ?, config_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        clean_folder,
                        json.dumps(clean_tags),
                        notes.strip(),
                        thumb_art_id,
                        summary,
                        json.dumps(config),
                        now,
                        pid,
                    ),
                )
            else:
                pid = uuid.uuid4().hex[:12]
                conn.execute(
                    """
                    INSERT INTO projects
                        (id, name, folder, tags_json, notes, thumb_art_id, summary, config_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        clean_name,
                        clean_folder,
                        json.dumps(clean_tags),
                        notes.strip(),
                        thumb_art_id,
                        summary,
                        json.dumps(config),
                        now,
                        now,
                    ),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
        return self._row_to_dict(row)

    def delete_project(self, project_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            conn.commit()
            return cur.rowcount > 0

    def referenced_artwork_ids(self) -> Set[str]:
        ids: Set[str] = set()
        with self._conn() as conn:
            rows = conn.execute("SELECT thumb_art_id, config_json FROM projects").fetchall()
        for r in rows:
            if r["thumb_art_id"]:
                ids.add(r["thumb_art_id"])
            try:
                cfg = json.loads(r["config_json"])
                if cfg.get("default_art_id"):
                    ids.add(cfg["default_art_id"])
                for v in (cfg.get("slot_art_map") or {}).values():
                    if v:
                        ids.add(v)
                for v in (cfg.get("distribute_art_ids") or []):
                    if v:
                        ids.add(v)
            except Exception:
                pass
        return ids
