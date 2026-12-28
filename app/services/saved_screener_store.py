import json
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.screener import ScreenerRequest


class StrategyConflict(Exception):
    pass


class InvalidStoredStrategy(Exception):
    pass


class StrategyDatabase:
    """Standalone strategy storage without any alert scheduler."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = time.time

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            yield db


class SavedScreenerStore:
    """Store reusable configuration in local SQLite."""

    @classmethod
    def standalone(cls, path, legacy_path):
        path, legacy_path = Path(path).resolve(), Path(legacy_path).resolve()
        if path == legacy_path or (path.exists() and legacy_path.exists() and path.samefile(legacy_path)):
            raise ValueError("V3 策略資料庫須與 8000 的提醒資料庫使用不同檔案")
        return cls(StrategyDatabase(path), legacy_path=legacy_path)

    def __init__(self, database, *, legacy_path=None):
        self.database = database
        with database.connection() as db:
            should_import = False
            if legacy_path is not None:
                db.execute("BEGIN IMMEDIATE")
                should_import = not self._has_strategy_table(db) and legacy_path.is_file()
            db.execute("""CREATE TABLE IF NOT EXISTS saved_screeners (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
                configuration TEXT NOT NULL, revision INTEGER NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            if should_import:
                with closing(sqlite3.connect(legacy_path.as_uri() + "?mode=ro", uri=True, timeout=10)) as source:
                    if self._has_strategy_table(source):
                        rows = source.execute("SELECT id,name,description,configuration,revision,created_at,updated_at "
                                              "FROM saved_screeners").fetchall()
                        db.executemany("INSERT INTO saved_screeners VALUES (?,?,?,?,?,?,?)", rows)

    @staticmethod
    def _has_strategy_table(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='saved_screeners'").fetchone() is not None

    def _now(self):
        return datetime.fromtimestamp(self.database.clock(), timezone.utc).isoformat()

    @staticmethod
    def _decode(row):
        if row is None:
            raise KeyError("strategy")
        try:
            configuration = ScreenerRequest.model_validate(json.loads(row[3])).model_dump(mode="json")
        except (ValidationError, ValueError, TypeError) as exc:
            raise InvalidStoredStrategy("已儲存策略格式無效，請檢查資料或重新建立策略") from exc
        return {"id": row[0], "name": row[1], "description": row[2], "configuration": configuration,
                "revision": row[4], "created_at": row[5], "updated_at": row[6]}

    def get(self, strategy_id):
        with self.database.connection() as db:
            return self._decode(db.execute("SELECT * FROM saved_screeners WHERE id=?", (strategy_id,)).fetchone())

    def list(self, limit=50, offset=0):
        with self.database.connection() as db:
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) FROM saved_screeners").fetchone()[0]
            rows = db.execute("SELECT * FROM saved_screeners ORDER BY created_at DESC,id LIMIT ? OFFSET ?", (limit, offset)).fetchall()
            return {"items": [self._decode(row) for row in rows], "total": total, "limit": limit, "offset": offset}

    def create(self, payload):
        strategy_id, now = str(uuid4()), self._now()
        configuration = json.dumps(payload.configuration.model_dump(mode="json"), ensure_ascii=False, allow_nan=False)
        row = (strategy_id, payload.name, payload.description, configuration, 1, now, now)
        with self.database.connection() as db:
            db.execute("INSERT INTO saved_screeners VALUES (?,?,?,?,?,?,?)", row)
        return self._decode(row)

    def update(self, strategy_id, payload):
        with self.database.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM saved_screeners WHERE id=?", (strategy_id,)).fetchone()
            if row is None:
                raise KeyError(strategy_id)
            if row[4] != payload.expected_revision:
                raise StrategyConflict("策略已被修改，請重新讀取最新 revision 後再更新")
            configuration = json.dumps(payload.configuration.model_dump(mode="json"), ensure_ascii=False, allow_nan=False)
            db.execute("UPDATE saved_screeners SET name=?,description=?,configuration=?,revision=revision+1,updated_at=? WHERE id=?",
                       (payload.name, payload.description, configuration, self._now(), strategy_id))
            return self._decode(db.execute("SELECT * FROM saved_screeners WHERE id=?", (strategy_id,)).fetchone())

    def delete(self, strategy_id):
        with self.database.connection() as db:
            if not db.execute("DELETE FROM saved_screeners WHERE id=?", (strategy_id,)).rowcount:
                raise KeyError(strategy_id)
