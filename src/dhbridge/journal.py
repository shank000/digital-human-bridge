"""Durable per-action receipts. SQLite is the bridge's only private state."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3
import time

from .contracts import BrainAction, Receipt, clean_detail


@dataclass(frozen=True)
class Claim:
    action_id: int
    fresh: bool
    acked: bool
    receipt: Receipt | None
    kind: str


class Journal:
    """Claim -> finish(receipt) -> acked.

    A row whose owner disappeared between claim and finish is never re-executed:
    on the next claim it gets a `failed` receipt explaining the restart. The
    The key is `(action_id, action_at)`, not just the id. Brain action ids are
    SQLite AUTOINCREMENT values: a fresh brain database starts again at 1. The
    timestamp distinguishes that new action from an old receipt with the same
    numeric id, while a replay of the same row keeps an identical timestamp.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS delivery (
                action_id INTEGER NOT NULL,
                action_at REAL NOT NULL,
                kind TEXT NOT NULL,
                claimed_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                receipt_status TEXT,
                receipt_detail TEXT,
                acked INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (action_id, action_at)
            );
            """
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def claim(self, action: BrainAction) -> Claim:
        now = time.time()
        with self.db:
            row = self.db.execute(
                "SELECT * FROM delivery WHERE action_id=? AND action_at=?", (action.id, action.at)
            ).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO delivery(action_id,action_at,kind,claimed_at,updated_at) VALUES(?,?,?,?,?)",
                    (action.id, action.at, action.kind, now, now),
                )
                return Claim(action.id, True, False, None, action.kind)
            if row["acked"]:
                return Claim(action.id, False, True, None, row["kind"])
            if row["receipt_status"] is not None:
                detail = row["receipt_detail"] or ""
                return Claim(
                    action.id, False, False,
                    Receipt(action.id, row["receipt_status"], detail),
                    row["kind"],
                )
            # A previous bridge process stopped after receiving/starting this
            # action but before recording a terminal result. Do not replay it.
            detail = clean_detail("bridge_restarted_before_completion")
            self.db.execute(
                "UPDATE delivery SET receipt_status='failed',receipt_detail=?,updated_at=? "
                "WHERE action_id=? AND action_at=? AND receipt_status IS NULL",
                (detail, now, action.id, action.at),
            )
            return Claim(action.id, False, False, Receipt(action.id, "failed", detail), row["kind"])

    def finish(self, action: BrainAction, status: str, detail: str) -> Receipt:
        existing = self.get(action.id, action.at)
        if existing is not None and existing["receipt_status"] is not None:
            return Receipt(action.id, existing["receipt_status"], existing["receipt_detail"] or "")
        receipt = Receipt(action.id, status, clean_detail(detail))
        now = time.time()
        with self.db:
            self.db.execute(
                "UPDATE delivery SET receipt_status=?,receipt_detail=?,updated_at=? "
                "WHERE action_id=? AND action_at=? AND receipt_status IS NULL",
                (receipt.status, receipt.detail, now, action.id, action.at),
            )
        return receipt

    def mark_acked(self, action_id: int, action_at: float) -> None:
        with self.db:
            self.db.execute(
                "UPDATE delivery SET acked=1,updated_at=? WHERE action_id=? AND action_at=?",
                (time.time(), action_id, action_at),
            )

    def get(self, action_id: int, action_at: float | None = None) -> dict | None:
        if action_at is None:
            row = self.db.execute(
                "SELECT * FROM delivery WHERE action_id=? ORDER BY updated_at DESC LIMIT 1",
                (action_id,),
            ).fetchone()
        else:
            row = self.db.execute(
                "SELECT * FROM delivery WHERE action_id=? AND action_at=?",
                (action_id, action_at),
            ).fetchone()
        return dict(row) if row else None

    def pending_ack(self) -> list[tuple[float, Receipt]]:
        rows = self.db.execute(
            "SELECT action_id,action_at,receipt_status,receipt_detail FROM delivery "
            "WHERE acked=0 AND receipt_status IS NOT NULL ORDER BY action_id"
        ).fetchall()
        return [
            (
                row["action_at"],
                Receipt(row["action_id"], row["receipt_status"], row["receipt_detail"] or ""),
            )
            for row in rows
        ]

    def counts(self) -> dict[str, int]:
        row = self.db.execute(
            "SELECT COUNT(*) AS total,"
            "SUM(CASE WHEN acked=1 THEN 1 ELSE 0 END) AS acked,"
            "SUM(CASE WHEN receipt_status='done' THEN 1 ELSE 0 END) AS done,"
            "SUM(CASE WHEN receipt_status='failed' THEN 1 ELSE 0 END) AS failed,"
            "SUM(CASE WHEN receipt_status='interrupted' THEN 1 ELSE 0 END) AS interrupted,"
            "SUM(CASE WHEN acked=0 AND receipt_status IS NULL THEN 1 ELSE 0 END) AS claimed "
            "FROM delivery"
        ).fetchone()
        return {key: int(row[key] or 0) for key in row.keys()}
