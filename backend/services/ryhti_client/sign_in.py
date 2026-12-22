"""The sign-in of the API (ADR 0004): find the tenant and connect as the user.

Every call to the endpoint carries three headers: `X-Arho-Tenant`, `X-Arho-Tenant-Secret`
and `Authorization: Basic` with the user's database login. `sign_in` is the FastAPI
dependency that checks them, in order:

1. the tenant is in the registry, enabled, and the tenant secret matches one of its hashes;
2. the user's login connects to the tenant's cluster, which also reads the user's
   `arho_*` roles.

The registry and the development fallback are on `app.state`, where `app.py` puts
them at startup. Every failure of the first check, and a login that the cluster refuses,
raises `SignInFailedError`, so the answer does not tell which tenants exist; a cluster
that cannot be reached raises `DatabaseNotAvailableError`. The exception handler in
`app.py` turns both into the answer. Each failure is logged with its reason, the tenant id and the source address,
never with the tenant secret or the login.
"""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, ClassVar, NoReturn

import psycopg
from fastapi import Depends, Header, Request
from fastapi.security import APIKeyHeader
from fastapi.security.utils import get_authorization_scheme_param

from database.db_helper import UserCredentials
from services.tenants_helper import RegistryError, SignedIn, connection_parameters

if TYPE_CHECKING:
    from services.tenants_helper import RenderedRegistry, RenderedTenant

LOGGER = logging.getLogger(__name__)

# Our own scheme, so that no client opens a password prompt of its own on a 401: the
# plugin sends the login with every call and shows its own message instead.
CHALLENGE = "ArhoSignIn"

# The tenant secret is an API key in a header. Without auto_error the class only reads
# the header, so a missing secret gets our 401 and our log line, not FastAPI's answer.
tenant_secret_header = APIKeyHeader(name="X-Arho-Tenant-Secret", auto_error=False)

# Waiting longer for a cluster would only keep the caller waiting for the same 503.
CONNECT_TIMEOUT_SECONDS = 10

# The user's arho_* group roles. The role names are the same in every cluster (ADR
# 0005). The group roles cannot log in, which leaves out a user whose own name starts
# with arho_.
ROLES_QUERY = (
    "SELECT rolname FROM pg_roles"
    " WHERE rolname LIKE 'arho\\_%' AND NOT rolcanlogin"
    " AND pg_has_role(current_user, oid, 'MEMBER')"
)


class SignInError(Exception):
    """A call that did not sign in. Each subclass is one answer, with fixed texts."""

    status_code: ClassVar[int]
    title: ClassVar[str]
    error: ClassVar[str]
    headers: ClassVar[dict[str, str] | None] = None


class SignInFailedError(SignInError):
    """The one answer to every failed sign-in."""

    status_code = 401
    title = "Sign-in failed."
    error = "Check the tenant, the tenant secret and your database login."
    headers: ClassVar[dict[str, str] | None] = {"WWW-Authenticate": CHALLENGE}


class DatabaseNotAvailableError(SignInError):
    """The answer when the tenant's cluster cannot be reached."""

    status_code = 503
    title = "The database is not available."
    error = "The database could not be reached. Please try again later."


@dataclass(frozen=True)
class DevelopmentFallback:
    """The development fallback: a call without any sign-in header runs as this login.

    Only ARHO_DEV_LOGIN_FALLBACK=true turns it on, in the development Compose file alone,
    until the plugin sends the headers (#714); #766 removes it.
    """

    tenant_id: str
    login: UserCredentials


def decode_basic(authorization: str) -> UserCredentials | None:
    """The login of an `Authorization: Basic` header, or None if it is malformed.

    FastAPI's HTTPBasic is not used: it decodes the login as ASCII, which would refuse
    a password with ä or ö, and it answers a malformed header itself, without our 401
    and our log line. The user name ends at the first colon, as in HTTP Basic itself,
    so a password may contain a colon and a user name may not.
    """
    scheme, encoded = get_authorization_scheme_param(authorization)
    if scheme.lower() != "basic" or not encoded:
        return None
    try:
        decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None
    user, colon, password = decoded.partition(":")
    if not colon or not user or not password:
        return None
    return UserCredentials(user=user, password=password)


def _refuse(reason: str, tenant_id: str | None, request: Request) -> NoReturn:
    """Log a failed sign-in and raise its 401."""
    source = request.client.host if request.client is not None else "unknown"
    LOGGER.warning("Sign-in failed: %s, tenant %r, from %s", reason, tenant_id, source)
    raise SignInFailedError


def _connect(
    tenant: RenderedTenant, login: UserCredentials, request: Request
) -> SignedIn:
    """Connect to the tenant's cluster with the login and read the user's roles.

    psycopg reports no SQLSTATE for a failed connection, so the answer depends on
    whether the server asked for the password (ADR 0004): if it did, the cluster refused
    the login; if not, the connection failed before the login was checked.
    """
    try:
        parameters = connection_parameters(tenant.database, login)
        with (
            psycopg.connect(
                **parameters, connect_timeout=CONNECT_TIMEOUT_SECONDS
            ) as conn,
            conn.cursor() as cursor,
        ):
            cursor.execute(ROLES_QUERY)
            roles = frozenset(str(row[0]) for row in cursor.fetchall())
    except psycopg.OperationalError as error:
        if error.pgconn is not None and error.pgconn.used_password:
            _refuse("failed database login", tenant.tenant_id, request)
        # libpq quotes the user name in its messages; the login is never logged.
        reason = str(error).splitlines()[0].replace(f'"{login.user}"', '"<user>"')
        # Not LOGGER.exception: the traceback would carry libpq's message, which names
        # the user, and the login is never logged (ADR 0004).
        LOGGER.error(  # noqa: TRY400
            "The database of tenant %r is not available: %s", tenant.tenant_id, reason
        )
        raise DatabaseNotAvailableError from None
    except (psycopg.Error, RegistryError) as error:
        # Not LOGGER.exception, for the same reason: only the type of the error is logged.
        LOGGER.error(  # noqa: TRY400
            "The sign-in to tenant %r failed: %s",
            tenant.tenant_id,
            type(error).__name__,
        )
        raise DatabaseNotAvailableError from None
    return SignedIn(
        tenant_id=tenant.tenant_id,
        database=tenant.database,
        xroad=tenant.xroad,
        login=login,
        roles=roles,
    )


def sign_in(
    request: Request,
    x_arho_tenant: Annotated[str | None, Header()] = None,
    x_arho_tenant_secret: Annotated[str | None, Depends(tenant_secret_header)] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> SignedIn:
    """The sign-in dependency of the endpoint.

    A plain def: FastAPI runs it in a worker thread, because it opens a connection.
    """
    registry: RenderedRegistry = request.app.state.tenant_registry
    fallback: DevelopmentFallback | None = request.app.state.development_fallback
    headers = (x_arho_tenant, x_arho_tenant_secret, authorization)
    if not any(headers):
        if fallback is None:
            _refuse("no sign-in", None, request)
        tenant = registry.tenant(fallback.tenant_id)
        if tenant is None:
            _refuse("fallback tenant not in the registry", None, request)
        return _connect(tenant, fallback.login, request)
    if not x_arho_tenant or not x_arho_tenant_secret or not authorization:
        _refuse("partial sign-in", x_arho_tenant, request)
    login = decode_basic(authorization)
    if login is None:
        _refuse("malformed sign-in", x_arho_tenant, request)
    tenant = registry.tenant(x_arho_tenant)
    if tenant is None:
        _refuse("unknown tenant", x_arho_tenant, request)
    if not tenant.enabled:
        _refuse("disabled tenant", x_arho_tenant, request)
    if not tenant.secret_matches(x_arho_tenant_secret):
        _refuse("wrong tenant secret", x_arho_tenant, request)
    return _connect(tenant, login, request)
