"""SQLite-backed offline AsyncSession helper executing SQLAlchemy Core SQL statements."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import sqlite as sa_sqlite
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import TextClause

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT"


class _FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def one(self) -> dict[str, Any]:
        assert len(self._rows) == 1, f"Expected 1 row, got {len(self._rows)}"
        return self._rows[0]

    def one_or_none(self) -> dict[str, Any] | None:
        assert len(self._rows) <= 1, f"Expected <= 1 row, got {len(self._rows)}"
        return self._rows[0] if self._rows else None

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]], tuples: list[tuple[Any, ...]]) -> None:
        self._rows = rows
        self._tuples = tuples

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def scalar_one(self) -> Any:
        assert len(self._tuples) == 1
        return self._tuples[0][0]

    def scalar_one_or_none(self) -> Any:
        if not self._tuples:
            return None
        return self._tuples[0][0]

    def one(self) -> tuple[Any, ...]:
        assert len(self._tuples) == 1
        return self._tuples[0]

    def first(self) -> tuple[Any, ...] | None:
        return self._tuples[0] if self._tuples else None

    def all(self) -> list[tuple[Any, ...]]:
        return list(self._tuples)


def _adapt_param(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    if isinstance(value, bool):
        return 1 if value else 0
    return value


def _strip_pg_casts(sql_text: str) -> str:
    return (
        sql_text.replace("::timestamptz", "")
        .replace("::jsonb", "")
        .replace("TIMESTAMPTZ", "TEXT")
        .replace("JSONB", "TEXT")
        .replace("NUMERIC(14, 2)", "NUMERIC")
        .replace("NUMERIC(5, 4)", "NUMERIC")
        .replace("BOOLEAN", "INTEGER")
        .replace("btrim(", "trim(")
        .replace("char_length(", "length(")
        .replace("NOW()", "CURRENT_TIMESTAMP")
    )


def _convert_ddl_for_sqlite(sql_text: str) -> str:
    """Adapt schema-agnostic PostgreSQL migration DDL for offline sqlite3 test checks."""
    import re

    # Strip PostgreSQL-only ALTER TABLE ... ADD CONSTRAINT ...; statements (checked on real PG)
    cleaned_sql = re.sub(
        r"ALTER TABLE\s+[a-z0-9_]+\s+ADD CONSTRAINT\b.*?;",
        "",
        sql_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    out_lines: list[str] = []
    for raw_line in cleaned_sql.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("--"):
            continue
        line = _strip_pg_casts(raw_line)
        line = re.sub(r"[a-z0-9_]+\s+~\s+'[^']+'", "1 = 1", line)
        line = line.replace("DEFAULT TRUE", "DEFAULT 1").replace("DEFAULT FALSE", "DEFAULT 0")
        line = line.replace("WHERE is_active = TRUE", "WHERE is_active = 1")
        out_lines.append(line)
    return "\n".join(out_lines)


def _deserialize_column_value(value: Any, col_type: Any) -> Any:
    if value is None:
        return None
    if isinstance(col_type, sa.Uuid):
        return value if isinstance(value, UUID) else UUID(str(value))
    if isinstance(col_type, sa.Boolean):
        return bool(value)
    if isinstance(col_type, sa.Date) and not isinstance(col_type, sa.DateTime):
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        return date.fromisoformat(str(value)[:10])
    if isinstance(col_type, sa.DateTime):
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=UTC)
        text = str(value).replace(" ", "T")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    if isinstance(col_type, sa.Numeric):
        return Decimal(str(value))
    if isinstance(col_type, (JSONB, sa.JSON)):
        if isinstance(value, str):
            return json.loads(value)
        return value
    if isinstance(col_type, sa.Integer):
        return int(value)
    return value


class _SqliteConstraintOrig(Exception):
    def __init__(self, msg: str, constraint_name: str | None = None) -> None:
        super().__init__(msg)
        self.constraint_name = constraint_name


class _FakeTxContext:
    def __init__(self, session: SqliteAsyncSession) -> None:
        self._session = session

    async def __aenter__(self) -> SqliteAsyncSession:
        self._session._in_tx = True
        return self._session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            await self._session.rollback()
        else:
            await self._session.commit()


class SqliteAsyncSession:
    """AsyncSession-compatible test runner backed by Python's in-memory sqlite3."""

    def __init__(self, *, load_phase4: bool = True) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self._dialect = sa_sqlite.dialect(paramstyle="named")
        self._in_tx = False
        self._load_schema(load_phase4=load_phase4)

    def _load_schema(self, *, load_phase4: bool) -> None:
        migrations = [
            "20261202165043_sanjeet_shared_tenancy_and_documents.sql",
            "20261202190000_sanjeet_bookkeeping_document_extractions.sql",
            "20261202200000_sanjeet_bookkeeping_accounting.sql",
        ]
        if load_phase4:
            migrations.append("20261202210000_sanjeet_bookkeeping_reconciliation.sql")
            migrations.append("20261203020000_sanjeet_bookkeeping_audit_corrections.sql")
        for filename in migrations:
            sql_text = (MIGRATIONS_DIR / filename).read_text(encoding="utf-8")
            self.conn.executescript(_convert_ddl_for_sqlite(sql_text))

    def get_bind(self) -> Any:
        class _DummyDialect:
            name = "sqlite"

        class _DummyBind:
            dialect = _DummyDialect()

        return _DummyBind()

    def in_transaction(self) -> bool:
        return self._in_tx

    def begin(self) -> _FakeTxContext:
        return _FakeTxContext(self)

    async def commit(self) -> None:
        self.conn.commit()
        self._in_tx = False

    async def rollback(self) -> None:
        self.conn.rollback()
        self._in_tx = False

    async def close(self) -> None:
        self.conn.close()

    async def execute(
        self, stmt: Any, params: dict[str, Any] | list[dict[str, Any]] | None = None
    ) -> _FakeResult:
        if isinstance(stmt, TextClause):
            raw = str(stmt)
            if "pg_advisory_xact_lock" in raw:
                return _FakeResult([], [])
            cur = self.conn.execute(raw, params or {})
            if cur.description:
                rows = [dict(r) for r in cur.fetchall()]
                return _FakeResult(rows, [tuple(r.values()) for r in rows])
            return _FakeResult([], [])

        # Strip PostgreSQL FOR UPDATE before sqlite compilation
        stmt_to_compile = stmt
        if hasattr(stmt, "_for_update_arg") and stmt._for_update_arg is not None:
            stmt_to_compile = stmt._clone()
            stmt_to_compile._for_update_arg = None

        compiled = stmt_to_compile.compile(
            dialect=self._dialect,
            compile_kwargs={"render_postcompile": True},
        )
        sql_str = str(compiled)

        merged = dict(compiled.params)
        if isinstance(params, dict):
            merged.update(params)
        exec_params = {k: _adapt_param(v) for k, v in merged.items()}

        try:
            cur = self.conn.execute(sql_str, exec_params)
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            constraint = None
            if "UNIQUE constraint failed: accounts.organization_id, accounts.code" in msg:
                constraint = "uq_accounts_org_code"
            elif (
                "UNIQUE constraint failed: accounting_parties.organization_id, "
                "accounting_parties.gstin"
            ) in msg:
                constraint = "uq_accounting_parties_org_gstin_not_null"
            elif (
                "UNIQUE constraint failed: journal_entries.organization_id, "
                "journal_entries.idempotency_key"
            ) in msg:
                constraint = "uq_journal_entries_org_idempotency"
            elif (
                "UNIQUE constraint failed: journal_entries.organization_id, "
                "journal_entries.reversal_of_journal_id"
            ) in msg:
                constraint = "uq_journal_entries_reversal_source_not_null"
            elif (
                "UNIQUE constraint failed: bank_accounts.organization_id, "
                "bank_accounts.gl_account_id"
            ) in msg:
                constraint = "uq_bank_accounts_org_gl_active"
            raise IntegrityError(
                sql_str, exec_params, _SqliteConstraintOrig(msg, constraint)
            ) from exc

        if not cur.description:
            return _FakeResult([], [])

        col_types_by_name: dict[str, Any] = {}
        try:
            result_cols = compiled._result_columns
            for name, _type_key, _, col_type in result_cols:
                col_types_by_name[name] = col_type
        except Exception:
            try:
                for col in stmt_to_compile.selected_columns:
                    col_types_by_name[col.key] = col.type
                    if hasattr(col, "name") and col.name:
                        col_types_by_name[col.name] = col.type
            except Exception:
                pass

        # Fallback: inspect returned table columns for INSERT/UPDATE RETURNING
        if getattr(stmt_to_compile, "_returning", None):
            for col in stmt_to_compile.table.columns:
                col_types_by_name.setdefault(col.key, col.type)
                col_types_by_name.setdefault(col.name, col.type)

        raw_rows = cur.fetchall()
        col_names = [desc[0] for desc in cur.description]
        dict_rows: list[dict[str, Any]] = []
        tuple_rows: list[tuple[Any, ...]] = []
        for raw_row in raw_rows:
            converted_dict: dict[str, Any] = {}
            converted_tuple: list[Any] = []
            for idx, col_name in enumerate(col_names):
                raw_val = raw_row[idx]
                col_type = col_types_by_name.get(col_name)
                conv = (
                    _deserialize_column_value(raw_val, col_type)
                    if col_type is not None
                    else raw_val
                )
                converted_dict[col_name] = conv
                converted_tuple.append(conv)
            dict_rows.append(converted_dict)
            tuple_rows.append(tuple(converted_tuple))
        return _FakeResult(dict_rows, tuple_rows)
