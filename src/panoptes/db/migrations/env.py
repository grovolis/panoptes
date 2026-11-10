from alembic import context
from sqlalchemy import create_engine

config = context.config

# Migrations only ever run online, at start-up, against the URL that migrate.py supplies.
engine = create_engine(config.attributes["url"])
with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
