from pathlib import Path
from logging.config import fileConfig
from alembic import context
from dotenv import load_dotenv
from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.db.metadata import metadata
from neareast_api.db.url import buildDatabaseUrl

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name, disable_existing_loggers=False)
    load_dotenv(Path(config.config_file_name).resolve().parent / ".env", override=False)
settings = Settings.fromEnv()

if context.is_offline_mode():
    context.configure(url=buildDatabaseUrl(settings), target_metadata=metadata,
                      literal_binds=True, dialect_opts={"paramstyle": "named"}, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = createDatabaseEngine(settings)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata, compare_type=True)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
