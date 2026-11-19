from typing import Any

from alembic import context
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Connection

config = context.config

# Migrations only ever run online, at start-up, against the URL that migrate.py supplies.
engine = create_engine(config.attributes["url"])


# pysqlite opens a transaction only before a data change, so a migration's leading ADD COLUMN
# would commit on its own and a failure after it would leave a database no retry can migrate.
# The driver is told to keep out of it and SQLAlchemy begins the transaction itself, so that the
# whole upgrade, its schema changes and the revision stamp, commits or rolls back as one.
@event.listens_for(engine, "connect")
def _no_driver_transactions(dbapi_connection: Any, _record: object) -> None:
    dbapi_connection.isolation_level = None


@event.listens_for(engine, "begin")
def _begin(connection: Connection) -> None:
    connection.exec_driver_sql("BEGIN")


try:
    with engine.connect() as connection:
        context.configure(connection=connection, transactional_ddl=True)
        with context.begin_transaction():
            context.run_migrations()
finally:
    # A migration that fails must not leave its connection open behind the error.
    engine.dispose()
