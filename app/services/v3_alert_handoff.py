"""Transfer alert ownership without stopping the running V1 collector."""

from contextlib import closing
from pathlib import Path
import sqlite3


MOVED_MESSAGE = "提醒與通知已移至 8001，請開啟 http://127.0.0.1:8001/v3。"
TABLES = {
    "alerts": "id, version, data",
    "alert_events": "sequence, alert_id, data",
    "notifications": "sequence, id, event_id, payload, created_epoch, read_at, desktop_status, claim_token, desktop_error",
}


def has_table(db, schema, table):
    return db.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def handoff_peer(db, schema):
    if has_table(db, schema, "v3_alert_handoff"):
        row = db.execute(f"SELECT peer_path FROM {schema}.v3_alert_handoff WHERE id=1").fetchone()
        return row[0] if row else None
    return None


def legacy_alerts_retired(path):
    path = Path(path).resolve()
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        return handoff_peer(db, "main") is not None


def handoff_alerts(destination, legacy):
    destination, legacy = Path(destination).resolve(), Path(legacy).resolve()
    legacy.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(destination, timeout=10)) as db, db:
        db.execute("ATTACH DATABASE ? AS legacy", (str(legacy),))
        db.execute("BEGIN IMMEDIATE")
        source_peer, destination_peer = handoff_peer(db, "legacy"), handoff_peer(db, "main")
        if source_peer == str(destination) and destination_peer == str(legacy):
            return
        if source_peer or destination_peer:
            raise RuntimeError("提醒移轉的來源與目的資料庫不符")
        for schema in ("main", "legacy"):
            mode = db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0]
            if mode not in {"delete", "truncate", "persist"}:
                raise RuntimeError(f"提醒移轉需要 SQLite rollback journal（{schema}: {mode}）")
        if any(db.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone() for table in TABLES):
            raise RuntimeError("8001 已有提醒或通知，無法安全匯入舊資料")

        legacy_tables = [table for table in TABLES if has_table(db, "legacy", table)]
        for table in legacy_tables:
            columns = TABLES[table]
            db.execute(f"INSERT INTO main.{table} ({columns}) SELECT {columns} FROM legacy.{table}")
            if table != "alerts":
                seq = db.execute("SELECT seq FROM legacy.sqlite_sequence WHERE name=?", (table,)).fetchone()
                if seq is not None:
                    db.execute("DELETE FROM main.sqlite_sequence WHERE name=?", (table,))
                    db.execute("INSERT INTO main.sqlite_sequence VALUES (?, ?)", (table, seq[0]))

        if "alerts" in legacy_tables:
            # In-flight legacy checks compare this version before committing their observations.
            db.execute("""UPDATE legacy.alerts SET version=version+1, data=json_set(data, '$.config.enabled', json('false'))
                WHERE json_extract(data, '$.config.enabled')=1""")
        for table in legacy_tables:
            for operation in ("INSERT", "UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER legacy.v3_moved_{table}_{operation.lower()} BEFORE {operation} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'V3 alerts moved to port 8001'); END""")
        for schema, peer in (("main", legacy), ("legacy", destination)):
            db.execute(f"CREATE TABLE {schema}.v3_alert_handoff (id INTEGER PRIMARY KEY CHECK(id=1), peer_path TEXT NOT NULL)")
            db.execute(f"INSERT INTO {schema}.v3_alert_handoff VALUES (1, ?)", (str(peer),))
