from __future__ import annotations

import argparse
import logging
import os
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.script.revision import RangeNotAncestorError
from alembic.util.exc import CommandError
from psycopg.sql import SQL, Identifier, Literal
from sqlalchemy import create_engine

from database.db_helper import (
    UserCredentials,
    get_connection_parameters,
    get_connection_string,
)
from services.secrets_helper import read_dba_credentials, read_su_credentials

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

"""
Hame-ryhti database manager, adapted from Tarmo db_manager.
"""

LOGGER = logging.getLogger()


# The name of the cluster's maintenance database (ADR 0009). UpCloud's is defaultdb.
DEFAULT_MAINTENANCE_DB_NAME = "defaultdb"


@cache
def dba_user_credentials() -> UserCredentials:
    """The DBA login, which is on every server.

    The SU login is not, so only setup_db reads it.
    """
    return read_dba_credentials()


def maintenance_db_name() -> str:
    return os.environ.get("DB_MAINTENANCE_NAME") or DEFAULT_MAINTENANCE_DB_NAME


def database_exists(conn: psycopg.Connection, db_name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)
        ).fetchone()
        is not None
    )


def create_dba_user_if_not_exists(conn: psycopg.Connection) -> None:
    if (
        conn.execute(
            SQL("SELECT 1 FROM pg_roles WHERE rolname = {username}").format(
                username=Literal(dba_user_credentials().user)
            )
        ).fetchone()
        is not None
    ):
        LOGGER.info("DBA user already exists.")
        return

    conn.execute(
        SQL(
            "CREATE ROLE {username} WITH CREATEROLE LOGIN ENCRYPTED PASSWORD {password}"
        ).format(
            username=Identifier(dba_user_credentials().user),
            password=Literal(dba_user_credentials().password),
        )
    )
    conn.commit()
    LOGGER.info("Created DBA user.")


def grant_dba_role_to_su_user(conn: psycopg.Connection) -> None:
    """Allow the SU user to SET ROLE to the DBA user.

    Since PostgreSQL 16, a CREATEROLE user that creates a role gets the role
    back with SET FALSE, and CREATE DATABASE ... OWNER requires being able to
    SET ROLE to the owner. The SU user holds ADMIN OPTION on the DBA user it
    created, so it may grant itself the SET option.

    This runs on every setup, both to cover databases where the DBA user was
    created without the SET option and because re-granting is a no-op.
    """
    conn.execute(
        SQL("GRANT {dba_user} TO CURRENT_USER WITH SET TRUE").format(
            dba_user=Identifier(dba_user_credentials().user)
        )
    )
    conn.commit()
    LOGGER.info("Granted the DBA role to the SU user.")


@contextmanager
def as_dba_user(conn: psycopg.Connection) -> Generator[None]:
    """Run statements as the DBA user, which owns the main database.

    The SU user owns neither the main database nor its public schema, so it
    cannot grant or revoke privileges on them on its own. Note that a REVOKE
    by a non-owner only warns instead of failing, so without this the
    statements would silently do nothing.
    """
    conn.execute(
        SQL("SET ROLE {dba_user}").format(
            dba_user=Identifier(dba_user_credentials().user)
        )
    )
    try:
        yield
    finally:
        conn.execute(SQL("RESET ROLE"))


def create_db_if_not_exists(conn: psycopg.Connection, db_name: str) -> None:
    """Creates empty db."""
    if database_exists(conn, db_name):
        msg = "Database already exists."
        LOGGER.info(msg)
        return

    conn.commit()  # Ensure no transaction is active
    original_autocommit = conn.autocommit
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(
            SQL("CREATE DATABASE {db_name} OWNER {dba_user}").format(
                db_name=Identifier(db_name),
                dba_user=Identifier(dba_user_credentials().user),
            )
        )
    conn.autocommit = original_autocommit
    LOGGER.info("Created empty database.")


def configure_db_permissions(conn: psycopg.Connection) -> None:
    """Revoke public access to the databases and hand the public schema to the DBA.

    The maintenance database is owned by the SU user, but the main database and
    its public schema are owned by the DBA user, so the two need different roles.
    """
    conn.execute(
        SQL("REVOKE ALL ON DATABASE {db_name} FROM PUBLIC").format(
            db_name=Identifier(maintenance_db_name())
        )
    )
    with as_dba_user(conn):
        conn.execute(
            SQL("REVOKE ALL ON DATABASE {db_name} FROM PUBLIC").format(
                db_name=Identifier(os.environ["DB_MAIN_NAME"])
            )
        )
        conn.execute(SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
        conn.execute(
            SQL("GRANT ALL ON SCHEMA public TO {dba_user}").format(
                dba_user=Identifier(dba_user_credentials().user)
            )
        )
    conn.commit()
    LOGGER.info("Configured database permissions.")


def install_postgis_extension(conn: psycopg.Connection, su_username: str) -> None:
    """Install the PostGIS extension to the given database connection.

    PostGIS is not a trusted extension, so on RDS only the SU user, which is a
    member of rds_superuser, may create it. The SU user does not own the public
    schema, so it is given CREATE on it for the duration of the install only.
    """
    su_user = Identifier(su_username)
    with as_dba_user(conn):
        conn.execute(
            SQL("GRANT CREATE ON SCHEMA public TO {su_user}").format(su_user=su_user)
        )
    conn.commit()
    try:
        conn.execute(SQL("CREATE EXTENSION IF NOT EXISTS postgis"))
        conn.commit()
    finally:
        conn.rollback()  # A failed install leaves the transaction aborted
        with as_dba_user(conn):
            conn.execute(
                SQL("REVOKE CREATE ON SCHEMA public FROM {su_user}").format(
                    su_user=su_user
                )
            )
        conn.commit()
    LOGGER.info("Installed PostGIS extension.")


def current_revision(alembic_cfg: Config) -> str | None:
    """Return the revision the main database is at, or None if it has none."""
    connection_string = get_connection_string(
        **alembic_cfg.attributes["connection_parameters"]
    )
    engine = create_engine(connection_string)
    try:
        with engine.connect() as conn:
            return MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()


def is_ancestor(script: ScriptDirectory, lower: str | None, upper: str | None) -> bool:
    """Whether upper is reached from lower by upgrading. None is the empty database."""
    try:
        # Only walks the revision graph, without touching the database
        list(script.iterate_revisions(upper, lower))
    except RangeNotAncestorError:
        return False
    return True


def migrate_db(version: str | None = None) -> None:
    """Migrate the main database.

    Without a version, upgrade to head. A database at a revision that this release
    does not know, as after a rollback, gets a warning and is left as it is.

    With a version, migrate up or down to it. Alembic's relative +N and -N step
    up or down. A revision that is not known, in the database or as the version,
    raises CommandError.
    """
    connection_params = get_connection_parameters(
        dba_user_credentials(), os.environ["DB_MAIN_NAME"]
    )
    alembic_cfg = Config(Path("alembic.ini"))
    alembic_cfg.attributes["connection_parameters"] = connection_params
    script = ScriptDirectory.from_config(alembic_cfg)

    current = current_revision(alembic_cfg)
    try:
        if current is not None:  # None is an empty database
            script.get_revision(current)
    except CommandError as error:
        if version is None:
            LOGGER.warning(
                "The database is at revision %s, which this release does not know. "
                "Not migrating.",
                current,
            )
            return
        msg = (
            f"The database is at revision {current}, which this release does not "
            f"know, so it cannot migrate to {version}."
        )
        raise CommandError(msg) from error

    if version is None:
        LOGGER.info("Upgrading the database from %s to head.", current)
        command.upgrade(alembic_cfg, "head")
        return

    if version.startswith("+"):
        LOGGER.info("Upgrading the database from %s by %s.", current, version)
        command.upgrade(alembic_cfg, version)
        return
    if version.startswith("-"):
        LOGGER.info("Downgrading the database from %s by %s.", current, version)
        command.downgrade(alembic_cfg, version)
        return

    target_script = script.get_revision(version)  # CommandError if not known
    target = target_script.revision if target_script else None  # None is base
    if target == current:
        LOGGER.info("The database is already at %s.", current)
    elif is_ancestor(script, current, target):
        LOGGER.info("Upgrading the database from %s to %s.", current, target)
        command.upgrade(alembic_cfg, version)
    elif is_ancestor(script, target, current):
        LOGGER.info("Downgrading the database from %s to %s.", current, target)
        command.downgrade(alembic_cfg, version)
    else:
        msg = f"Revision {version} is on another branch than {current}."
        raise CommandError(msg)


def setup_db() -> None:
    """Create the DBA user and the main database, and install PostGIS in it."""
    su_user_credentials = read_su_credentials()
    main_db_name = os.environ["DB_MAIN_NAME"]

    # Connect to maintenance db to create DBA user and main db
    with psycopg.connect(
        **get_connection_parameters(su_user_credentials, maintenance_db_name())
    ) as su_connection_to_maintenance_db:
        create_dba_user_if_not_exists(su_connection_to_maintenance_db)
        grant_dba_role_to_su_user(su_connection_to_maintenance_db)
        create_db_if_not_exists(su_connection_to_maintenance_db, main_db_name)

    # Connect to main db to install PostGIS and configure permissions
    with psycopg.connect(
        **get_connection_parameters(su_user_credentials, main_db_name)
    ) as su_connection_to_main_db:
        install_postgis_extension(su_connection_to_main_db, su_user_credentials.user)
        configure_db_permissions(su_connection_to_main_db)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="db_manager", description="Set up and migrate the main database."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup_db", help="create the DBA user and the main database")
    migrate = commands.add_parser("migrate_db", help="migrate the main database")
    migrate.add_argument(
        "--version",
        help="Alembic revision to migrate up or down to, or +N or -N to step; "
        "default: upgrade to head",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    if args.command == "setup_db":
        setup_db()
    elif args.command == "migrate_db":
        migrate_db(args.version)
