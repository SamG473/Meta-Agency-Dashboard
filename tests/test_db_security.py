"""Row-level security on the Postgres store (ingest/db.py init_db).

Supabase exposes every table in `public` through its auto-generated REST API
to the `anon` and `authenticated` roles. Nothing legitimate uses that API: the
frontend talks only to FastAPI, which connects directly as the table owner and
is unaffected by RLS. So init_db() turns RLS on with no policies, and revokes
the two API roles' grants where those roles exist.

These tests need Postgres (CI's TEST_DATABASE_URL); on SQLite they skip.
"""

import pytest
from sqlalchemy import text

from ingest.db import init_db, metadata

API_ROLES = ("anon", "authenticated")


@pytest.fixture
def pg(db):
    if db.dialect.name != "postgresql":
        pytest.skip("row-level security is a Postgres feature")
    return db


def _rls_off(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = current_schema() AND c.relkind = 'r' "
                "AND NOT c.relrowsecurity"
            )
        )
        return {name for (name,) in rows} & set(metadata.tables)


def _api_role_grants(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT grantee, table_name FROM information_schema.role_table_grants "
                "WHERE table_schema = current_schema() AND grantee IN ('anon', 'authenticated')"
            )
        )
        return {(grantee, table) for grantee, table in rows if table in metadata.tables}


def _roles_exist(engine):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT count(*) FROM pg_roles WHERE rolname IN ('anon', 'authenticated')")
        ).scalar()


def test_every_table_has_row_level_security(pg):
    assert _rls_off(pg) == set()


def test_rls_is_restored_if_switched_off(pg):
    with pg.begin() as conn:
        conn.execute(text("ALTER TABLE daily_insights DISABLE ROW LEVEL SECURITY"))
    init_db(pg)
    assert _rls_off(pg) == set()


def test_revoke_is_skipped_when_api_roles_do_not_exist(pg):
    # CI's plain Postgres has no Supabase roles; init_db must not error on them.
    if _roles_exist(pg):
        pytest.skip("anon/authenticated exist on this server")
    init_db(pg)
    assert _rls_off(pg) == set()


def test_api_roles_lose_all_grants(pg):
    if _roles_exist(pg):
        pytest.skip("anon/authenticated already exist; not touching shared roles")
    with pg.begin() as conn:
        for role in API_ROLES:
            conn.execute(text(f"CREATE ROLE {role} NOLOGIN"))
    try:
        # What Supabase's default privileges hand every new table.
        with pg.begin() as conn:
            for table in metadata.tables:
                conn.execute(text(f"GRANT ALL ON {table} TO anon, authenticated"))
        assert _api_role_grants(pg)

        init_db(pg)

        assert _api_role_grants(pg) == set()
        assert _rls_off(pg) == set()
    finally:
        with pg.begin() as conn:
            conn.execute(text("DROP OWNED BY anon, authenticated"))
            conn.execute(text("DROP ROLE anon, authenticated"))
