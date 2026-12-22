"""The tenant registry (ADR 0003): its model, its loader and its commands.

A module of the services package, not a service: every image that reads the registry
copies it in, at the same path as in the repository (ADR 0009, "Shared modules and
operator commands"). It reads its files through `secrets_helper`, which never imports it.

The registry has two forms, which share every field except the tenant secrets:

- the source form, with the plain tenant secrets, which an operator keeps encrypted in
  arho-deploy and which `check` and `render` read;
- the rendered form, with each tenant secret as `sha256:<hex>`, which `render` writes for
  the server. It is the only form the API accepts, so the API never holds a working
  tenant secret.

`python -m services.tenants_helper check` validates a source registry against the
credential files;
`python -m services.tenants_helper render` writes the rendered copy.

`SignedIn` is a tenant and a database login that the API has checked (ADR 0004).

Errors never include a secret, so they are safe to log.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, NotRequired, Self, TypedDict

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from database.db_helper import (
    UserCredentials,  # noqa: TC001 (SignedIn needs it at runtime)
)
from services.secrets_helper import (
    SecretError,
    TenantId,
    read_credentials_file,
    read_secret,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

REGISTRY_FILE = "tenants.yaml"
SECRET_HASH_PREFIX = "sha256:"  # noqa: S105 (a prefix, not a secret)
# A tenant secret is a random token from `openssl rand -base64 32` (ADR 0003): 44
# characters. The minimum refuses a password typed by hand.
MIN_SECRET_LENGTH = 32


class RegistryError(Exception):
    """The registry is missing, not valid, or not in the expected form."""


def _not_a_hash(secret: str) -> str:
    if secret.startswith(SECRET_HASH_PREFIX):
        msg = "is already a hash: the registry is already rendered"
        raise ValueError(msg)
    return secret


def _not_plain(secret: object) -> object:
    # Runs before the pattern, so a plain secret, such as one in a source registry
    # mounted by mistake in the API, gets a message that says what to do.
    if isinstance(secret, str) and not secret.startswith(SECRET_HASH_PREFIX):
        msg = (
            "is a plain secret: the registry is not rendered; render it with "
            "`python -m services.tenants_helper render`"
        )
        raise ValueError(msg)
    return secret


PlainSecret = Annotated[
    str, Field(min_length=MIN_SECRET_LENGTH), AfterValidator(_not_a_hash)
]
SecretHash = Annotated[
    str, Field(pattern=r"^sha256:[0-9a-f]{64}$"), BeforeValidator(_not_plain)
]


class _Model(BaseModel):
    # Unknown fields are errors, so that a misspelt field fails loudly (ADR 0003).
    model_config = ConfigDict(extra="forbid", frozen=True)


class TenantDatabase(_Model):
    """The tenant's database.

    The address comes from OpenTofu after the cluster exists, so it is optional until
    then. `sslmode` is `require`, with channel binding (ADR 0004, "The connection to the
    cluster"); only a local registry may set `disable`.
    """

    host: str | None = Field(default=None, min_length=1)
    port: int = Field(default=5432, ge=1, le=65535)
    name: str = Field(min_length=1)
    sslmode: Literal["require", "disable"] = "require"


class TenantXRoad(_Model):
    """The tenant's X-Road identity and SYKE credentials, complete or missing.

    The X-Road client id in its four parts, as `RyhtiClient` takes them: it joins them into
    the `X-Road-Client` header, such as `FI-TEST/MUN/0123456-7/arho`, and puts the instance
    in the request path. The TLS client certificate and key come together or not at all
    (#665 settles whether they are needed).
    """

    # The Finnish X-Road environments that Ryhti has: production and test.
    instance: Literal["FI", "FI-TEST"]
    # The member classes of the Finnish X-Road.
    member_class: Literal["GOV", "MUN", "ORG", "COM"]
    # A Finnish business id (Y-tunnus).
    member_code: str = Field(pattern=r"^\d{7}-\d$")
    # X-Road identifiers may not contain these characters or whitespace.
    subsystem_code: str = Field(pattern=r"^[^\s/\\:;%]+$")
    syke_client_id: str = Field(min_length=1)
    syke_secret: str = Field(min_length=1, repr=False)
    tls_certificate: str | None = Field(default=None, min_length=1)
    tls_key: str | None = Field(default=None, min_length=1, repr=False)

    @model_validator(mode="after")
    def _tls_pair(self) -> Self:
        if (self.tls_certificate is None) != (self.tls_key is None):
            msg = "tls_certificate and tls_key come together or not at all"
            raise ValueError(msg)
        return self


class TenantCluster(_Model):
    """The tenant's cluster, as OpenTofu creates it. A local registry has none."""

    plan: str = Field(min_length=1)
    termination_protection: bool = True


class TenantBase(_Model):
    """Every field of a tenant except its secrets."""

    tenant_id: TenantId
    display_name: str = Field(min_length=1)
    enabled: bool
    cluster: TenantCluster | None = None
    database: TenantDatabase
    xroad: TenantXRoad | None = None


class SourceTenant(TenantBase):
    """A tenant of the source registry, with its plain tenant secrets."""

    tenant_secrets: list[PlainSecret] = Field(min_length=1, repr=False)


class RenderedTenant(TenantBase):
    """A tenant of the rendered registry, with the hashes of its tenant secrets."""

    tenant_secrets: list[SecretHash] = Field(min_length=1, repr=False)

    def secret_matches(self, secret: str) -> bool:
        """Whether secret is one of the tenant's secrets.

        Compares the hash with every stored hash in constant time, without stopping at
        the first match, so the time does not tell which one matched.
        """
        candidate = hash_secret(secret)
        matches = [
            hmac.compare_digest(candidate, stored) for stored in self.tenant_secrets
        ]
        return any(matches)


class Registry[TenantT: TenantBase](_Model):
    """The registry: one entry per tenant (ADR 0003).

    `local: true` marks a registry for development and tests, whose databases are
    containers without TLS.
    """

    schema_version: Literal[1]
    local: bool = False
    tenants: list[TenantT]

    @model_validator(mode="after")
    def _registry_rules(self) -> Self:
        problems = []
        seen: set[str] = set()
        for tenant in self.tenants:
            if tenant.tenant_id in seen:
                problems.append(f"the tenant {tenant.tenant_id} is listed twice")
            seen.add(tenant.tenant_id)
            if tenant.database.sslmode == "disable" and not self.local:
                problems.append(
                    f"the tenant {tenant.tenant_id} has sslmode disable, which only a "
                    "local registry may set"
                )
            if tenant.cluster is None and not self.local:
                problems.append(f"the tenant {tenant.tenant_id} has no cluster")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def tenant(self, tenant_id: str) -> TenantT | None:
        """The tenant with the id, or None."""
        return next((t for t in self.tenants if t.tenant_id == tenant_id), None)


class SourceRegistry(Registry[SourceTenant]):
    """The registry as the operator keeps it, with the plain tenant secrets."""


class RenderedRegistry(Registry[RenderedTenant]):
    """The registry as the server holds it: the only form the API accepts."""


def hash_secret(secret: str) -> str:
    """The stored form of a tenant secret: `sha256:` and the hex digest.

    A plain SHA-256 is enough, because the secrets are random 256-bit tokens, not
    passwords (ADR 0003).
    """
    return SECRET_HASH_PREFIX + hashlib.sha256(secret.encode()).hexdigest()


def _problems(error: ValidationError) -> str:
    """The problems of a validation error, without the values, which may be secrets."""
    return "; ".join(
        f"{'.'.join(str(part) for part in problem['loc']) or 'file'}: {problem['msg']}"
        for problem in error.errors(include_input=False, include_url=False)
    )


def _load_yaml(text: str, name: str) -> Any:  # noqa: ANN401
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        # The error would quote the file, so it is not chained.
        msg = f"The registry {name} is not valid YAML."
        raise RegistryError(msg) from None


def parse_registry[RegistryT: Registry[Any]](
    text: str, form: type[RegistryT], name: str = REGISTRY_FILE
) -> RegistryT:
    """Parse a registry in the given form: SourceRegistry or RenderedRegistry."""
    data = _load_yaml(text, name)
    try:
        return form.model_validate(data)
    except ValidationError as error:
        msg = f"The registry {name} is not valid: {_problems(error)}."
        raise RegistryError(msg) from None


def read_tenant_registry(directory: Path | None = None) -> RenderedRegistry:
    """The rendered registry, from the secret file tenants.yaml.

    Refuses a source registry, so a plain registry mounted by mistake stops the API.
    """
    try:
        text = read_secret(REGISTRY_FILE, directory)
    except SecretError as error:
        raise RegistryError(str(error)) from None
    return parse_registry(text, RenderedRegistry)


def render(registry: SourceRegistry) -> RenderedRegistry:
    """The rendered copy of a source registry, for the server.

    Refuses an enabled tenant without an address, because the API could not reach it.
    """
    missing = [
        t.tenant_id for t in registry.tenants if t.enabled and t.database.host is None
    ]
    if missing:
        msg = f"Enabled tenants without an address: {', '.join(missing)}."
        raise RegistryError(msg)
    data = registry.model_dump()
    for tenant in data["tenants"]:
        tenant["tenant_secrets"] = [
            hash_secret(secret) for secret in tenant["tenant_secrets"]
        ]
    return RenderedRegistry.model_validate(data)


class SignedIn(_Model):
    """A call that passed both checks of ADR 0004: the tenant and the user's login.

    The API makes one per call and passes it on as an argument, so nothing about the
    tenant or the login is kept between calls. It holds no tenant secret and no whole
    registry entry; repr and str show no password and no X-Road secret.
    """

    tenant_id: TenantId
    database: TenantDatabase
    xroad: TenantXRoad | None
    login: UserCredentials
    # The user's arho_* group roles, read when the login was checked.
    roles: frozenset[str]


def dump_registry(registry: Registry[Any]) -> str:
    """The registry as YAML, without the fields that are not set."""
    return yaml.safe_dump(
        registry.model_dump(mode="json", exclude_none=True), sort_keys=False
    )


class TenantConnectionParameters(TypedDict):
    """The libpq parameters of a connection to a tenant's database."""

    host: str
    port: str
    dbname: str
    user: str
    password: str
    sslmode: str
    require_auth: str
    channel_binding: NotRequired[str]


def connection_parameters(
    database: TenantDatabase, login: UserCredentials
) -> TenantConnectionParameters:
    """The parameters of a connection to the tenant's database with login.

    The connection is encrypted and the password goes only through SCRAM, bound to the
    TLS connection; the cluster's certificate is not checked (ADR 0004, "The connection
    to the cluster"). Without TLS, in a local registry, there is nothing to bind to.
    """
    if database.host is None:
        msg = "The tenant's database has no address yet."
        raise RegistryError(msg)
    parameters: TenantConnectionParameters = {
        "host": database.host,
        "port": str(database.port),
        "dbname": database.name,
        "user": login.user,
        "password": login.password,
        "sslmode": database.sslmode,
        "require_auth": "scram-sha-256",
    }
    if database.sslmode != "disable":
        parameters["channel_binding"] = "require"
    return parameters


def check_credential_files(registry: Registry[Any], *paths: Path) -> list[str]:
    """Return the problems of credential files that do not match the registry.

    Each file, such as db-admin.yaml or db-su.yaml, must list exactly the registry's
    tenants. Works with either form of the registry: `check` passes the source form with
    db-admin and db-su; the management commands pass the rendered form with db-admin
    alone, which is all they get (ADR 0005). The registry itself is validated when it is
    parsed. Comparing the addresses with the clusters comes with the OpenTofu that
    creates them (ADR 0003).
    """
    problems = []
    tenant_ids = {t.tenant_id for t in registry.tenants}
    for path in paths:
        try:
            credentials = read_credentials_file(path.name, path.parent)
        except SecretError as error:
            problems.append(str(error))
            continue
        missing = sorted(tenant_ids - credentials.keys())
        extra = sorted(credentials.keys() - tenant_ids)
        if missing:
            problems.append(f"{path.name} has no login for: {', '.join(missing)}.")
        if extra:
            problems.append(
                f"{path.name} has logins for tenants not in the registry: "
                f"{', '.join(extra)}."
            )
    return problems


def _read_source(path: Path) -> SourceRegistry:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        msg = f"The registry {path} cannot be read: {error.strerror}."
        raise RegistryError(msg) from None
    return parse_registry(text, SourceRegistry, str(path))


def _fail(problems: Sequence[str]) -> None:
    for problem in problems:
        print(problem, file=sys.stderr)  # noqa: T201
    sys.exit(1)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="tenants_helper", description="Check and render the tenant registry."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser(
        "check", help="check a source registry and its credential files"
    )
    check.add_argument("registry", type=Path, help="the decrypted source registry")
    check.add_argument("--db-admin", type=Path, required=True, help="db-admin.yaml")
    check.add_argument("--db-su", type=Path, required=True, help="db-su.yaml")
    render_command = commands.add_parser(
        "render", help="write the rendered copy of a source registry for the server"
    )
    render_command.add_argument(
        "registry", type=Path, help="the decrypted source registry"
    )
    render_command.add_argument(
        "--output", type=Path, required=True, help="the file to write"
    )
    args = parser.parse_args(argv)

    try:
        registry = _read_source(args.registry)
        if args.command == "check":
            problems = check_credential_files(registry, args.db_admin, args.db_su)
            if problems:
                _fail(problems)
            print(f"The registry {args.registry} is in order.")  # noqa: T201
        else:
            rendered = dump_registry(render(registry))
            # Only the owner may read it: it holds the tenants' SYKE and X-Road secrets.
            descriptor = os.open(
                args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(rendered)
            print(f"Rendered {args.registry} into {args.output}.")  # noqa: T201
    except RegistryError as error:
        _fail([str(error)])


if __name__ == "__main__":
    main()
