import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from app.models import Base


def test_foundation_migration_matches_models_and_preserves_public_tables():
    """本地验证DDL及隔离边界；不代替真实PostgreSQL迁移验收。"""
    path = Path(__file__).resolve().parents[1] / "migrations_v1/versions/001_foundation.py"
    spec = importlib.util.spec_from_file_location("foundation_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.execute(text("ATTACH DATABASE ':memory:' AS hub_v1"))
        connection.execute(text("CREATE TABLE legacy_marker (value TEXT)"))
        connection.execute(text("INSERT INTO legacy_marker VALUES ('unchanged')"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            inspector = inspect(connection)
            foundation = {"departments", "roles", "users", "user_roles", "platform_state", "audit_events", "tasks"}
            assert set(inspector.get_table_names(schema="hub_v1")) == foundation
            for table in Base.metadata.sorted_tables:
                if table.name not in foundation:
                    continue
                actual = inspector.get_columns(table.name, schema="hub_v1")
                expected = set(table.columns.keys())
                if table.name == "tasks":
                    expected -= {"revision_id", "phase"}
                assert {column["name"] for column in actual} == expected
            migration.downgrade()
        assert inspect(connection).get_table_names(schema="hub_v1") == []
        assert connection.scalar(text("SELECT value FROM legacy_marker")) == "unchanged"
    engine.dispose()
