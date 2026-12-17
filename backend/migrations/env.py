from logging.config import fileConfig
import os

from alembic import context
from alembic_utils.pg_extension import PGExtension
from alembic_utils.pg_grant_table import PGGrantTable
from alembic_utils.replaceable_entity import register_entities
from sqlalchemy import create_engine

# *ALL* sqlalchemy models have to be imported so that alembic detects all tables
from database.base import Base
from database.codes import *  # noqa
from database.db_helper import get_connection_parameters, get_connection_string
from services.secrets_helper import read_dba_credentials
from database.functions import functions
from database.models import *  # noqa
from database.triggers import (
    generate_add_plan_id_fkey_triggers,
    generate_instead_of_triggers_for_visualization_views,
    generate_modified_at_triggers,
    generate_new_lifecycle_status_triggers,
    generate_plan_cancellation_info_triggers,
    generate_plan_repealed_triggers,
    generate_created_at_triggers,
    generate_no_created_at_update_triggers
)
from database.valid_views import valid_views
from database.views import views

modified_at_trgs, modified_at_trgfuncs = generate_modified_at_triggers()

(
    new_lifecycle_status_trgs,
    new_lifecycle_status_trgfuncs,
) = generate_new_lifecycle_status_triggers()

add_plan_id_fkey_trgs, add_plan_id_fkey_trgfuncs = generate_add_plan_id_fkey_triggers()

(
    created_at_trgs,
    created_at_trgfuncs,
) =generate_created_at_triggers()

(
    no_created_at_update_trgs,
    no_created_at_update_trgfuncs,
) =generate_no_created_at_update_triggers()

(
    instead_of_trigger_func_for_visualization_view,
    instead_of_triggers_for_visualization_views,
) = generate_instead_of_triggers_for_visualization_views()

(
    plan_cancellation_info_trgs,
    plan_cancellation_info_trgfuncs,
) = generate_plan_cancellation_info_triggers()

plan_repealed_trgs, plan_repealed_trgfuncs = generate_plan_repealed_triggers()


imported_triggers = (
    modified_at_trgfuncs
    + modified_at_trgs
    + new_lifecycle_status_trgfuncs
    + new_lifecycle_status_trgs
    + add_plan_id_fkey_trgfuncs
    + add_plan_id_fkey_trgs
    + instead_of_trigger_func_for_visualization_view
    + instead_of_triggers_for_visualization_views
    + created_at_trgs
    + created_at_trgfuncs
    + no_created_at_update_trgs
    + no_created_at_update_trgfuncs
    + plan_cancellation_info_trgfuncs
    + plan_cancellation_info_trgs
    + plan_repealed_trgfuncs
    + plan_repealed_trgs
)

register_entities(imported_triggers)
register_entities(functions)
register_entities(views)
register_entities(valid_views)

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging, for the alembic command line.
# An application that calls Alembic from code sets configure_logger to False to
# keep its own logging. Keep the loggers of the calling application (lambdas,
# tests) enabled when it does not.
if config.config_file_name is not None and config.attributes.get(
    "configure_logger", True
):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata

target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def include_object(object, name, type_, reflected, compare_to):
    # Extension installs are managed by the AWS RDS.
    # Manage table grants manually for now.
    if isinstance(object, (PGGrantTable, PGExtension)):
        return False
    else:
        return True


def include_name(name, type_, parent_names):
    # Do not check PostGIS extension tables
    if type_ == "table" and name in {"spatial_ref_sys"}:
        return False
    if type_ == "view" and name in {
        "public.geometry_columns",
        "public.geography_columns",
    }:
        return False
    else:
        return True


# adapted from
# http://allan-simon.github.io/blog/posts/python-alembic-with-environment-variables/
def get_url():
    """The DBA login from its secret file, the rest of the connection from settings."""
    connection_parameters = get_connection_parameters(read_dba_credentials(), os.environ["DB_MAIN_NAME"])
    return get_connection_string(**connection_parameters)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        include_schemas=True,
        include_name=include_name,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    An existing psycopg connection cannot be used here.
    We have to provide an sqlalchemy connectable or nothing.
    """

    connection_parameters = config.attributes.get("connection_parameters", {})
    if not connection_parameters:
        connection_parameters = get_connection_parameters(
            read_dba_credentials(), os.environ["DB_MAIN_NAME"]
        )
    connectable = create_engine(get_connection_string(**connection_parameters))

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            include_schemas=True,
            include_name=include_name,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
