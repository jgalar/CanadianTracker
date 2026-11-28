import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import Connection

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Connection provided by the application when it upgrades the database itself.
# None when running the `alembic` command.
app_connection = config.attributes.get("connection")

# Require user to specify path to its inventory database.
if app_connection is None:
    config.set_main_option(
        "sqlalchemy.url",
        "sqlite:///" + os.path.abspath(os.environ["CTRACKER_DB_PATH"]),
    )

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
from canadiantracker.storage import _Base  # noqa: E402

target_metadata = _Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    config_section = config.get_section(config.config_ini_section)
    if config_section is None:
        raise RuntimeError("could not get config section")

    connectable = engine_from_config(
        config_section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


def run_migrations_on_connection(connection: Connection) -> None:
    """Run migrations on a connection whose transaction the caller manages."""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Called after each migration.
        on_version_apply=config.attributes.get("on_version_apply", ()),
    )

    with context.begin_transaction():
        context.run_migrations()


if app_connection is not None:
    run_migrations_on_connection(app_connection)
elif context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
