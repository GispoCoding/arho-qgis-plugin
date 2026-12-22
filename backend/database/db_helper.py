from __future__ import annotations

import os
from enum import Enum
from typing import TypedDict

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import URL


class ConnectionParameters(TypedDict):
    host: str
    port: str
    dbname: str
    user: str
    password: str


class UserCredentials(BaseModel):
    """A database user and its password.

    Unknown fields are errors, as in the secret files (ADR 0009). The password stays out
    of repr and str, so that a log line or a traceback never shows it (ADR 0004).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    user: str = Field(min_length=1)
    password: str = Field(min_length=1, repr=False)


class DbUser(Enum):
    DBA = "dba"
    SU = "su"


# local_user_credentials, get_secret and get_user_credentials exist only so that the
# Lambdas in lambdas/ still import. They read credentials and API keys from the
# environment; the services read them from files (secrets_helper). Remove them, and the
# fallback in get_connection_parameters, when lambdas/ is removed from main.
local_user_credentials = {
    DbUser.DBA: UserCredentials(user=username, password=password)
    if (username := os.environ.get("DBA_USER"))
    and (password := os.environ.get("DBA_USER_PW"))
    else None,
    DbUser.SU: UserCredentials(user=username, password=password)
    if (username := os.environ.get("SU_USER"))
    and (password := os.environ.get("SU_USER_PW"))
    else None,
}


def get_secret(name: str) -> str:
    """Return a secret, such as an API key, from the environment variable name."""
    secret = os.environ.get(name)
    if not secret:
        raise ValueError(f"{name} is not set in environment variables.")
    return secret


def get_user_credentials(user: DbUser) -> UserCredentials:
    credentials = local_user_credentials.get(user)
    if credentials is None:
        raise ValueError(
            f"Credentials for user {user} are not set in environment variables."
        )
    return credentials


def get_connection_parameters(
    user_credentials: UserCredentials | None = None, db_name: str | None = None
) -> ConnectionParameters:
    if user_credentials is None:
        # For the Lambdas only; remove with get_user_credentials.
        user_credentials = get_user_credentials(DbUser.DBA)
    if db_name is None:
        db_name = os.environ["DB_MAIN_NAME"]
    return {
        "host": os.environ["DB_INSTANCE_ADDRESS"],
        "port": os.environ["DB_INSTANCE_PORT"],
        "dbname": db_name,
        "user": user_credentials.user,
        "password": user_credentials.password,
    }


def get_connection_string(  # noqa: PLR0913 (one argument per connection setting)
    host: str,
    port: str,
    dbname: str,
    user: str,
    password: str,
    *,
    sslmode: str | None = None,
    channel_binding: str | None = None,
    require_auth: str | None = None,
) -> str:
    """The SQLAlchemy URL of a connection, with the password and the query escaped.

    The three settings are libpq's and go in the query string, which psycopg passes on.
    They are optional for the connections built from the environment; every connection
    to a tenant's cluster gets them from tenants_helper.connection_parameters.
    """
    query = {
        name: value
        for name, value in (
            ("sslmode", sslmode),
            ("channel_binding", channel_binding),
            ("require_auth", require_auth),
        )
        if value is not None
    }
    url = URL.create(
        "postgresql+psycopg",
        username=user,
        password=password,
        host=host,
        port=int(port),
        database=dbname,
        query=query,
    )
    return url.render_as_string(hide_password=False)
