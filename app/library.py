"""SQLite-backed project library with folders, tags, and artwork reference protection."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

# Unambiguous 32-char alphabet for printed recall codes (no 0/O or 1/I/L confusion)
_RECALL_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_RECALL_FINGERPRINT_KEYS = (
    "job_name",
    "sheet_w", "sheet_h", "top_band",
    "margin_left", "margin_right", "margin_bottom",
    "mark_buffer_mm", "mark_length_mm", "mark_stroke_mm", "show_corner_arrow",
    "split_mode", "split_rows", "split_cols", "gutter_in",
    "box_w", "box_h", "box_clearance", "trim_ticks",
    "shape", "width", "height", "corner_radius", "bleed", "gap", "pack_mode",
    "custom_contours", "art_contours",
    "kiss_cut_card", "cut_outer_card", "outer_card_radius", "outer_card_inset_mm", "card_trim_ticks",
    "disabled_indices", "slot_art_map", "default_art_id",
    "distribute_art_ids", "distribute_style", "art_transforms",
    "scale_x", "scale_y", "offset_x_mm", "offset_y_mm", "overcut_mm",
)


def format_recall_code(code: str) -> str:
    clean = normalize_recall_code(code)
    if len(clean) == 6:
        return f"{clean[:3]}-{clean[3:]}"
    return clean


def normalize_recall_code(raw: str) -> str:
    s = (raw or "").strip().upper()
    s = re.sub(r"^(CUT\s*CODE|CUT|CODE)\s*[:#]?\s*", "", s)
    s = re.sub(r"[^A-Z0-9]", "", s)
    return s


def _recall_fingerprint(config: Dict[str, Any]) -> str:
    subset = {k: config.get(k) for k in _RECALL_FINGERPRINT_KEYS}
    blob = json.dumps(subset, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS print_records (
                    code TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    job_name TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    label_count INTEGER NOT NULL DEFAULT 0,
                    thumb_art_id TEXT,
                    config_json TEXT NOT NULL,
                    print_count INTEGER NOT NULL DEFAULT 1,
                    last_action TEXT NOT NULL DEFAULT 'print',
                    created_at TEXT NOT NULL,
                    last_printed_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_print_records_fp ON print_records(fingerprint)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_print_records_last ON print_records(last_printed_at DESC)"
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
            proj_rows = conn.execute("SELECT thumb_art_id, config_json FROM projects").fetchall()
            rec_rows = conn.execute("SELECT thumb_art_id, config_json FROM print_records").fetchall()
        for r in list(proj_rows) + list(rec_rows):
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

    # --- Printed Sheet Recall Records ---

    def _record_row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        code = row["code"]
        return {
            "code": code,
            "display_code": format_recall_code(code),
            "job_name": row["job_name"],
            "summary": row["summary"] or "",
            "label_count": int(row["label_count"] or 0),
            "thumb_art_id": row["thumb_art_id"],
            "thumb_url": f"/api/artworks/{row['thumb_art_id']}/image" if row["thumb_art_id"] else None,
            "config": json.loads(row["config_json"]),
            "print_count": int(row["print_count"] or 1),
            "last_action": row["last_action"] or "print",
            "created_at": row["created_at"],
            "last_printed_at": row["last_printed_at"],
        }

    def record_print_snapshot(
        self,
        *,
        job_name: str,
        summary: str,
        label_count: int,
        thumb_art_id: Optional[str],
        config: Dict[str, Any],
        action: str = "print",
    ) -> Dict[str, Any]:
        """Store or reuse a 6-char recall code for an exact printed sheet configuration."""
        now = _utc_now()
        clean_name = (job_name or "labels").strip() or "labels"
        fp = _recall_fingerprint(config)

        with self._conn() as conn:
            existing = conn.execute(
                "SELECT * FROM print_records WHERE fingerprint = ? ORDER BY last_printed_at DESC LIMIT 1",
                (fp,),
            ).fetchone()
            if existing:
                code = existing["code"]
                conn.execute(
                    """
                    UPDATE print_records
                    SET job_name = ?, summary = ?, label_count = ?, thumb_art_id = ?,
                        config_json = ?, print_count = print_count + 1,
                        last_action = ?, last_printed_at = ?
                    WHERE code = ?
                    """,
                    (
                        clean_name,
                        summary,
                        int(label_count),
                        thumb_art_id,
                        json.dumps(config),
                        action,
                        now,
                        code,
                    ),
                )
            else:
                code = ""
                for _ in range(32):
                    cand = "".join(secrets.choice(_RECALL_ALPHABET) for _ in range(6))
                    taken = conn.execute("SELECT 1 FROM print_records WHERE code = ?", (cand,)).fetchone()
                    if not taken:
                        code = cand
                        break
                if not code:
                    code = uuid.uuid4().hex[:6].upper()
                conn.execute(
                    """
                    INSERT INTO print_records
                        (code, fingerprint, job_name, summary, label_count, thumb_art_id,
                         config_json, print_count, last_action, created_at, last_printed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        code,
                        fp,
                        clean_name,
                        summary,
                        int(label_count),
                        thumb_art_id,
                        json.dumps(config),
                        action,
                        now,
                        now,
                    ),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM print_records WHERE code = ?", (code,)).fetchone()
        return self._record_row_to_dict(row)

    def get_print_record(self, raw_code: str) -> Optional[Dict[str, Any]]:
        """Look up a print record by exact 6-char code or unique >=3-char prefix."""
        norm = normalize_recall_code(raw_code)
        if not norm:
            return None
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM print_records WHERE code = ?", (norm,)).fetchone()
            if row:
                return self._record_row_to_dict(row)
            if len(norm) >= 3:
                rows = conn.execute(
                    "SELECT * FROM print_records WHERE code LIKE ? ORDER BY last_printed_at DESC LIMIT 5",
                    (f"{norm}%",),
                ).fetchall()
                if len(rows) == 1:
                    return self._record_row_to_dict(rows[0])
                if len(rows) > 1:
                    matches = ", ".join(format_recall_code(r["code"]) for r in rows[:4])
                    raise ValueError(f"Multiple print codes start with '{norm}' ({matches}) — enter all 6 characters.")
        return None

    def list_print_records(self, q: Optional[str] = None, limit: int = 60) -> List[Dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM print_records ORDER BY last_printed_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
        items = [self._record_row_to_dict(r) for r in rows]
        if q and q.strip():
            needle = q.strip().lower()
            norm_q = normalize_recall_code(q)
            items = [
                it
                for it in items
                if (norm_q and norm_q in it["code"])
                or needle in it["display_code"].lower()
                or needle in it["job_name"].lower()
                or needle in it["summary"].lower()
            ]
        return items

    def delete_print_record(self, raw_code: str) -> bool:
        norm = normalize_recall_code(raw_code)
        if not norm:
            return False
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM print_records WHERE code = ?", (norm,))
            conn.commit()
            return cur.rowcount > 0
