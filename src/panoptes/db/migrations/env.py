from alembic import context
from sqlalchemy import create_engine

config = context.config

# Migrations only ever run online, at start-up, against the URL that migrate.py supplies.
engine = create_engine(config.attributes["url"])
try:
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
finally:
    # A migration that fails must not leave its connection open behind the error.
    engine.dispose()
