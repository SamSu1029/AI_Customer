from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings


def make_engine(settings: Settings):
    url = settings.database_url.get_secret_value()
    options = {"connect_timeout": 5} if url.startswith("postgresql") else {}
    return create_engine(url, pool_pre_ping=True, hide_parameters=True, connect_args=options)


def make_sessions(settings: Settings):
    return sessionmaker(make_engine(settings), expire_on_commit=False)
