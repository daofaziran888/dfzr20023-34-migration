"""Durable module records; a write transaction holds its snapshot through validation.

除了按模块存 JSON 的 ``modules`` 表外，重量协议迁移还使用三张关系表：

* ``migration_ledger`` —— 计量迁移对账单（每条存量重量字段一行，含原值与公斤值）
* ``idempotency_keys`` —— 提交幂等键，重复提交直接返回首次回执，不重复扣减
* ``migration_runs``   —— 回填批次，中断重跑时按批次和台账跳过已处理记录
"""

from contextlib import closing, contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any

from app.seed import SEED_ROWS


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


class Store:
    def __init__(self):
        # 路径在每次连接时按环境变量解析：测试切换 WORKBENCH_DB 后无需重建单例，
        # 运行期环境变量不变时行为与固定路径完全一致。
        # 事务状态用线程本地存储：FastAPI 同步端点跑在线程池线程上，线程会被
        # 不同请求复用，ContextVar 的值可能跨请求残留，导致拿旧快照整表写回。
        self._local = threading.local()
        # 模块级写锁：模块表是整表 JSON 存整行，迁移批量回填与业务登记必须
        # 互斥，否则迁移持有的快照会在提交时覆盖并发期间新登记的记录。
        # SQLite 写锁只保证不产生脏页，保证整表 JSON 语义不丢更新要靠这把锁。
        self._module_locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            self._ensure_schema(db)

    def module_lock(self, module: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._module_locks.get(module)
            if lock is None:
                lock = threading.RLock()
                self._module_locks[module] = lock
            return lock

    @property
    def path(self) -> Path:
        return Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        # 新库（含测试临时库）首次连接时确保表结构与种子数据就绪。
        self._ensure_schema(db)
        return db

    def _ensure_schema(self, db: sqlite3.Connection) -> None:
        if db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='modules'"
        ).fetchone() is not None:
            return
        db.execute(
            "CREATE TABLE modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
        )
        db.executemany(
            "INSERT OR IGNORE INTO modules VALUES (?,?)",
            [
                (name, json.dumps(rows, ensure_ascii=False))
                for name, rows in SEED_ROWS.items()
            ],
        )
        db.execute(
            """
            CREATE TABLE migration_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                module TEXT NOT NULL,
                entry_id INTEGER NOT NULL,
                field TEXT NOT NULL,
                raw_value TEXT,
                unit TEXT,
                kg REAL,
                source TEXT,
                status TEXT NOT NULL,
                reason TEXT,
                run_id TEXT,
                migrated_at TEXT,
                UNIQUE(module, entry_id, field)
            )
            """
        )
        db.execute(
            """
            CREATE TABLE idempotency_keys (
                request_key TEXT PRIMARY KEY,
                module TEXT NOT NULL,
                entry_id INTEGER,
                response TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE migration_runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                summary TEXT
            )
            """
        )
        db.commit()

    @property
    def active(self):
        """当前线程正在进行的写事务 ``(db, module, records)``，无事务时为 None。"""
        return getattr(self._local, "transaction", None)

    @contextmanager
    def edit(self, module):
        """打开立即写事务并把连接交给业务层，事务内可同时写模块表与协议表。

        事务内对 ``store.rows(module)`` 返回快照的修改会在退出时整体写回。
        模块锁保证整表 JSON 的读-改-写不会与迁移或其他登记交叉覆盖。
        """
        with self.module_lock(module):
            with closing(self.connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                records = self.read(db, module)
                self._local.transaction = (db, module, records)
                try:
                    yield db
                    self.write_module(db, module, records)
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
                finally:
                    self._local.transaction = None

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    @staticmethod
    def write_module(db, module, records) -> None:
        db.execute(
            "UPDATE modules SET records=? WHERE name=?",
            (json.dumps(records, ensure_ascii=False), module),
        )

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active
        if active is not None:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    # ==================== 计量迁移台账 ====================

    @staticmethod
    def ledger_find(db, module: str, entry_id: int, field: str | None = None):
        if field is None:
            return db.execute(
                "SELECT * FROM migration_ledger WHERE module=? AND entry_id=?",
                (module, entry_id),
            ).fetchall()
        return db.execute(
            "SELECT * FROM migration_ledger WHERE module=? AND entry_id=? AND field=?",
            (module, entry_id, field),
        ).fetchone()

    def ledger_list(
        self, module: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM migration_ledger WHERE 1=1"
        params: list[Any] = []
        if module:
            sql += " AND module=?"
            params.append(module)
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY module, entry_id, field"
        with closing(self.connect()) as db:
            columns = [info[0] for info in db.execute(sql, params).description]
            return [dict(zip(columns, row)) for row in db.execute(sql, params)]

    @staticmethod
    def ledger_upsert(
        db,
        *,
        module: str,
        entry_id: int,
        field: str,
        raw_value: str,
        unit: str | None,
        kg: float | None,
        source: str | None,
        status: str,
        reason: str,
        run_id: str,
    ) -> None:
        """登记/更新一条台账。已存在的公斤值不会被重跑覆盖（迁移服务另有防护）。"""
        db.execute(
            """
            INSERT INTO migration_ledger
                (module, entry_id, field, raw_value, unit, kg, source, status, reason, run_id, migrated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(module, entry_id, field) DO UPDATE SET
                status=excluded.status,
                reason=excluded.reason,
                run_id=excluded.run_id,
                migrated_at=excluded.migrated_at
            """,
            (module, entry_id, field, raw_value, unit, kg, source, status,
             reason, run_id, _now()),
        )

    # ==================== 幂等键 ====================

    @staticmethod
    def idempotency_get(db, request_key: str):
        row = db.execute(
            "SELECT response FROM idempotency_keys WHERE request_key=?", (request_key,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def idempotency_put(db, request_key: str, module: str, entry_id: int | None,
                        response: dict[str, Any]) -> None:
        db.execute(
            "INSERT OR IGNORE INTO idempotency_keys VALUES (?, ?, ?, ?, ?)",
            (request_key, module, entry_id,
             json.dumps(response, ensure_ascii=False), _now()),
        )

    # ==================== 回填批次 ====================

    def start_run(self, run_id: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO migration_runs VALUES (?, ?, NULL, ?, NULL)",
                (run_id, _now(), "running"),
            )

    def finish_run(self, run_id: str, status: str, summary: dict[str, Any]) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE migration_runs SET finished_at=?, status=?, summary=? WHERE run_id=?",
                (_now(), status, json.dumps(summary, ensure_ascii=False), run_id),
            )

    def list_runs(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            columns = [info[0] for info in db.execute(
                "SELECT * FROM migration_runs ORDER BY started_at DESC").description]
            return [dict(zip(columns, row))
                    for row in db.execute(
                        "SELECT * FROM migration_runs ORDER BY started_at DESC")]

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
