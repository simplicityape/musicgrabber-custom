"""Songs an import was downloading when MusicGrabber stopped go back in the line.

A restart fails their download jobs, and the import carries on afterwards, but only with songs it hadn't started. These
stayed 'queued' for good, with nothing behind them. Runs once at start, after the jobs are failed and before the imports
carry on (core/db.py, _boot_cleanup).
"""
import sqlite3

STOPPED = "Interrupted by a restart"


def put_back() -> dict:
    """{what happened: how many songs}. Never raises: starting up matters more."""
    did = {}
    try:
        from core.db import db_conn
        with db_conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT t.id, t.import_id, t.artist, t.song, t.acquisition_target_id AS target, j.status AS job, j.error,
                          b.status IN ('pending', 'processing') AND NOT COALESCE(b.cancel_requested, 0) AS going
                   FROM bulk_import_tracks t
                   LEFT JOIN bulk_imports b ON b.id = t.import_id
                   LEFT JOIN jobs j ON j.id = t.job_id
                   WHERE t.status = 'queued' AND COALESCE(j.status, '') NOT IN ('queued', 'downloading', 'unsure')""").fetchall()
            for r in rows:
                stopped = r["job"] is None or r["job"] == "failed" and r["error"] == STOPPED
                if r["job"] in ("completed", "completed_with_errors"):
                    now, why = "completed", None                         # it had arrived, the import just never heard
                elif r["job"] == "cancelled":
                    now, why = "cancelled", r["error"]
                elif stopped and r["going"]:
                    now, why = "pending", None
                else:
                    now, why = "failed", r["error"] or STOPPED
                conn.execute("UPDATE bulk_import_tracks SET status = ?, error = ? WHERE id = ?", (now, why, r["id"]))
                if now == "pending":                                     # it will be counted again
                    conn.execute("""UPDATE bulk_imports SET searched = MAX(COALESCE(searched, 0) - 1, 0),
                                    queued = MAX(COALESCE(queued, 0) - 1, 0) WHERE id = ?""", (r["import_id"],))
                    print(f"Interrupted: trying {r['artist']} - {r['song']} again")
                elif r["target"]:
                    conn.execute("""UPDATE acquisition_targets SET status = ?, last_error = ?, updated_at = datetime('now')
                                    WHERE id = ? AND status = 'processing'""", (now, why, r["target"]))
                did[now] = did.get(now, 0) + 1
            conn.commit()
        if did:
            print("Interrupted songs sorted out: " + ", ".join(f"{n} {k}" for k, n in sorted(did.items())))
    except Exception as e:
        print(f"Interrupted songs: skipped, {type(e).__name__}: {e}")
    return did
