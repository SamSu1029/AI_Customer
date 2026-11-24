from alembic import context
from sqlalchemy import text

from app.config import Settings
from app.database import make_engine
from app.models import Base

engine = make_engine(Settings())
with engine.connect() as connection:
    # 本项目专库内单独schema，不读取或改写旧public表和版本记录。
    connection.execute(text('CREATE SCHEMA IF NOT EXISTS hub_v1'))
    connection.commit()
    context.configure(connection=connection, target_metadata=Base.metadata,
                      version_table_schema="hub_v1", include_schemas=True,
                      include_name=lambda name, kind, parents: kind != "schema" or name == "hub_v1")
    with context.begin_transaction():
        context.run_migrations()
