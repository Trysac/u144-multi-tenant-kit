"""Isolation on a real PostgreSQL. Runs only with PG_URL set (docs/TESTING.md)."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from multi_tenant_kit import bind_tenant, rls_policy_sql, tenant_scope

URL = os.environ.get("PG_URL")
pytestmark = pytest.mark.skipif(not URL, reason="PG_URL is not set")

ROLE = f"mtk_app_{os.getpid()}"
UUID_A = "6f1c7c1e-3f0e-4a53-9d53-0d2c3c0b6a01"
UUID_B = "6f1c7c1e-3f0e-4a53-9d53-0d2c3c0b6a02"


@pytest.fixture
def conn() -> Iterator[Any]:
    """A connection acting as an ordinary role that owns its tables."""
    import psycopg

    assert URL is not None
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute(f'CREATE ROLE "{ROLE}"')
        c.execute(f'CREATE SCHEMA "{ROLE}" AUTHORIZATION "{ROLE}"')
        c.execute(f'SET ROLE "{ROLE}"')
        c.execute(f'SET search_path TO "{ROLE}"')
        c.autocommit = False
        try:
            yield c
        finally:
            c.rollback()
            c.autocommit = True
            c.execute("RESET ROLE")
            c.execute(f'DROP SCHEMA "{ROLE}" CASCADE')
            c.execute(f'DROP ROLE "{ROLE}"')


def _seed(conn: Any, ddl_type: str, a: Any, b: Any, **policy: Any) -> None:
    conn.execute(f"CREATE TABLE orders (id int, tenant_id {ddl_type} NOT NULL)")
    conn.execute(rls_policy_sql("orders", **policy))
    conn.commit()
    for i, tenant in enumerate((a, b)):
        with tenant_scope(str(tenant)), conn.cursor() as cur:
            bind_tenant(cur)
            cur.execute("INSERT INTO orders VALUES (%s, %s)", (i, tenant))
        conn.commit()


def _ids(conn: Any, tenant: str | None) -> list[int]:
    with conn.cursor() as cur:
        if tenant is not None:
            with tenant_scope(tenant):
                bind_tenant(cur)
        cur.execute("SELECT id FROM orders ORDER BY id")
        rows = [r[0] for r in cur.fetchall()]
    conn.commit()
    return rows


def test_each_tenant_sees_only_its_rows_and_nobody_sees_them_unbound(conn: Any) -> None:
    _seed(conn, "text", "acme", "globex")
    assert _ids(conn, "acme") == [0]
    assert _ids(conn, "globex") == [1]
    # The binding ends with the transaction, on the same connection.
    assert _ids(conn, None) == []


def test_writes_for_another_tenant_are_refused(conn: Any) -> None:
    import psycopg

    _seed(conn, "text", "acme", "globex")
    with tenant_scope("acme"), conn.cursor() as cur:
        bind_tenant(cur)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("INSERT INTO orders VALUES (9, 'globex')")
    conn.rollback()
    with tenant_scope("acme"), conn.cursor() as cur:
        bind_tenant(cur)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("UPDATE orders SET tenant_id = 'globex'")
    conn.rollback()
    with tenant_scope("acme"), conn.cursor() as cur:
        bind_tenant(cur)
        cur.execute("DELETE FROM orders")
        assert cur.rowcount == 1
    conn.commit()
    assert _ids(conn, "globex") == [1]


@pytest.mark.parametrize(
    ("ddl_type", "a", "b"),
    [("uuid", uuid.UUID(UUID_A), uuid.UUID(UUID_B)), ("bigint", 41, 42), ("integer", 41, 42)],
)
def test_typed_tenant_columns(conn: Any, ddl_type: str, a: Any, b: Any) -> None:
    _seed(conn, ddl_type, a, b, column_type=ddl_type)
    assert _ids(conn, str(a)) == [0]
    assert _ids(conn, str(b)) == [1]
    assert _ids(conn, None) == []
