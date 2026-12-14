from __future__ import annotations

import os
from enum import Enum
from typing import TypedDict

from pydantic import BaseModel, ConfigDict, Field


class ConnectionParameters(TypedDict):
    host: str
    port: str
    dbname: str
    user: str
    password: str


class UserCredentials(BaseModel):
    """A database user and its password.

    Unknown fields are errors, as in the secret files (ADR 0009).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    user: str = Field(min_length=1)
    password: str = Field(min_length=1)


class DbUser(Enum):
    DBA = "dba"
    SU = "su"


# Only the ryhti_client Lambda reads credentials from the environment, until #708
# removes it. Everything else reads them from files (secrets_helper).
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


def get_connection_string(
    host: str, port: str, dbname: str, user: str, password: str
) -> str:
    return f"postgresql+psycopg://{user}:{password}@{host}:{port}/{dbname}"
