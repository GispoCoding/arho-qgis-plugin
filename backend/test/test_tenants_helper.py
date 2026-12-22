from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import yaml

from database.db_helper import UserCredentials
from services.tenants_helper import (
    RegistryError,
    RenderedRegistry,
    SignedIn,
    SourceRegistry,
    check_credential_files,
    connection_parameters,
    dump_registry,
    hash_secret,
    main,
    parse_registry,
    read_tenant_registry,
    render,
)

if TYPE_CHECKING:
    from pathlib import Path

SECRET = "hunter2-" + "s" * 36
OTHER_SECRET = "hunter3-" + "o" * 36
SYKE_SECRET = "hunter4-syke"  # noqa: S105
TLS_KEY = "hunter5-key"


def tenant(tenant_id: str = "example-city", **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    """A tenant of a source registry, as on the platform."""
    return {
        "tenant_id": tenant_id,
        "display_name": "Example City",
        "enabled": True,
        "tenant_secrets": [SECRET],
        "cluster": {"plan": "1x1xCPU-2GB-25GB"},
        "database": {"host": f"{tenant_id}.db.example", "port": 11569, "name": "arho"},
        "xroad": {
            "instance": "FI-TEST",
            "member_class": "MUN",
            "member_code": "0123456-7",
            "subsystem_code": "arho",
            "syke_client_id": "client",
            "syke_secret": SYKE_SECRET,
        },
        **fields,
    }


def registry(*tenants: dict[str, Any], **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"schema_version": 1, "tenants": list(tenants or [tenant()]), **fields}


def source(*tenants: dict[str, Any], **fields: Any) -> SourceRegistry:  # noqa: ANN401
    return SourceRegistry.model_validate(registry(*tenants, **fields))


def local_tenant(tenant_id: str = "dev") -> dict[str, Any]:
    """A tenant of the local registry: a container without TLS and no cluster."""
    return tenant(
        tenant_id,
        cluster=None,
        database={"host": "db", "port": 5432, "name": "arho", "sslmode": "disable"},
    )


# The model


def test_a_platform_registry_is_valid() -> None:
    parsed = source(tenant(), tenant("other-city"))

    assert [t.tenant_id for t in parsed.tenants] == ["example-city", "other-city"]
    assert parsed.local is False
    example = parsed.tenant("example-city")
    assert example is not None
    assert example.database.sslmode == "require"
    assert example.cluster is not None
    assert example.cluster.termination_protection is True
    assert parsed.tenant("nowhere") is None


def test_a_local_registry_may_disable_tls_and_leave_out_the_cluster() -> None:
    parsed = source(local_tenant(), local=True)

    assert parsed.tenants[0].database.sslmode == "disable"
    assert parsed.tenants[0].cluster is None


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (registry(tenant(color="blue")), "Extra inputs are not permitted"),
        (registry(local_tenant()), "only a local registry may set"),
        (registry(tenant(cluster=None)), "has no cluster"),
        (registry(tenant(), tenant()), "is listed twice"),
        (registry(tenant("Example City")), "tenant_id"),
        (registry(tenant(tenant_secrets=[])), "tenant_secrets"),
        (registry(tenant(tenant_secrets=["short"])), "at least 32 characters"),
        (registry(schema_version=2), "schema_version"),
        (
            registry(tenant(database={"name": "arho", "sslmode": "verify-full"})),
            "sslmode",
        ),
    ],
)
def test_the_model_refuses(data: dict[str, Any], problem: str) -> None:
    with pytest.raises(RegistryError, match=problem):
        parse_registry(yaml.safe_dump(data), SourceRegistry)


XROAD = tenant()["xroad"]


@pytest.mark.parametrize(
    ("xroad", "problem"),
    [
        ({**XROAD, "syke_secret": None}, "syke_secret"),
        ({k: v for k, v in XROAD.items() if k != "subsystem_code"}, "subsystem_code"),
        ({**XROAD, "tls_key": TLS_KEY}, "tls_certificate and tls_key"),
        ({**XROAD, "instance": "FI-TST"}, "instance"),
        ({**XROAD, "member_class": "mun"}, "member_class"),
        ({**XROAD, "member_code": "01234567"}, "member_code"),
        ({**XROAD, "subsystem_code": "arho/test"}, "subsystem_code"),
        ({**XROAD, "client_id": "FI-TEST/MUN/0123456-7/arho"}, "client_id"),
    ],
)
def test_the_xroad_block_is_complete_and_valid_or_missing(
    xroad: dict[str, str], problem: str
) -> None:
    with pytest.raises(RegistryError, match=f"xroad.*{problem}"):
        parse_registry(yaml.safe_dump(registry(tenant(xroad=xroad))), SourceRegistry)
    assert source(tenant(xroad=None)).tenants[0].xroad is None


def test_errors_never_show_a_secret() -> None:
    data = registry(
        tenant(tenant_secrets=[SECRET, "hunter9"], xroad={**XROAD, "member_code": "x"})
    )

    with pytest.raises(RegistryError) as error:
        parse_registry(yaml.safe_dump(data), SourceRegistry)

    assert "hunter" not in str(error.value)
    assert error.value.__cause__ is None


def test_repr_and_str_never_show_a_secret() -> None:
    with_tls = tenant(
        xroad={**XROAD, "tls_certificate": "certificate", "tls_key": TLS_KEY}
    )
    parsed = source(with_tls)
    rendered = render(parsed)

    for model in (parsed, parsed.tenants[0], rendered, rendered.tenants[0]):
        for text in (repr(model), str(model)):
            assert "hunter" not in text
            assert "sha256:" not in text


def test_signed_in_never_shows_the_password_or_an_xroad_secret() -> None:
    with_tls = source(
        tenant(xroad={**XROAD, "tls_certificate": "certificate", "tls_key": TLS_KEY})
    ).tenants[0]
    signed_in = SignedIn(
        tenant_id=with_tls.tenant_id,
        database=with_tls.database,
        xroad=with_tls.xroad,
        login=UserCredentials(user="planner", password="hunter6-password"),  # noqa: S106
        roles=frozenset({"arho_read_write"}),
    )

    for text in (repr(signed_in), str(signed_in)):
        assert "hunter" not in text
        assert "planner" in text


# Rendering


def test_render_hashes_the_secrets_and_keeps_the_rest() -> None:
    parsed = source(tenant(tenant_secrets=[SECRET, OTHER_SECRET]))

    rendered = render(parsed)

    assert rendered.tenants[0].tenant_secrets == [
        hash_secret(SECRET),
        hash_secret(OTHER_SECRET),
    ]
    assert rendered.tenants[0].database == parsed.tenants[0].database
    assert rendered.tenants[0].xroad == parsed.tenants[0].xroad
    text = dump_registry(rendered)
    assert SECRET not in text
    assert parse_registry(text, RenderedRegistry) == rendered


def test_render_refuses_an_enabled_tenant_without_an_address() -> None:
    without_address = {"name": "arho"}
    parsed = source(
        tenant("new-city", database=without_address),
        tenant("waiting-city", enabled=False, database=without_address),
    )

    with pytest.raises(RegistryError, match="new-city") as error:
        render(parsed)

    assert "waiting-city" not in str(error.value)


def test_render_refuses_a_rendered_registry() -> None:
    rendered = dump_registry(render(source()))

    with pytest.raises(RegistryError, match="already rendered"):
        parse_registry(rendered, SourceRegistry)


def test_a_rendered_tenant_matches_only_its_own_secrets() -> None:
    rendered = render(source(tenant(tenant_secrets=[SECRET, OTHER_SECRET])))
    example = rendered.tenants[0]

    assert example.secret_matches(SECRET)
    assert example.secret_matches(OTHER_SECRET)
    assert not example.secret_matches(SECRET[:-1])
    assert not example.secret_matches(hash_secret(SECRET))


# Reading the rendered registry, as the API does


def test_read_tenant_registry(tmp_path: Path) -> None:
    rendered = render(source())
    (tmp_path / "tenants.yaml").write_text(dump_registry(rendered), encoding="utf-8")

    assert read_tenant_registry(tmp_path) == rendered


def test_read_tenant_registry_refuses_a_plain_registry(tmp_path: Path) -> None:
    (tmp_path / "tenants.yaml").write_text(yaml.safe_dump(registry()), encoding="utf-8")

    with pytest.raises(RegistryError, match="not rendered") as error:
        read_tenant_registry(tmp_path)

    assert "hunter" not in str(error.value)


@pytest.mark.parametrize(
    ("contents", "problem"),
    [
        (None, "missing"),
        ("tenants: [", "not valid YAML"),
        ("schema_version: 1\ntenants: [{tenant_id: x}]\n", "not valid"),
    ],
)
def test_read_tenant_registry_refuses(
    tmp_path: Path, contents: str | None, problem: str
) -> None:
    if contents is not None:
        (tmp_path / "tenants.yaml").write_text(contents, encoding="utf-8")

    with pytest.raises(RegistryError, match=problem):
        read_tenant_registry(tmp_path)


# Connections


def test_a_platform_connection_is_bound_to_tls_and_scram() -> None:
    database = source().tenants[0].database

    parameters = connection_parameters(
        database, UserCredentials(user="u", password="p")
    )

    assert parameters == {
        "host": "example-city.db.example",
        "port": "11569",
        "dbname": "arho",
        "user": "u",
        "password": "p",
        "sslmode": "require",
        "channel_binding": "require",
        "require_auth": "scram-sha-256",
    }


def test_a_local_connection_has_no_tls_to_bind_to() -> None:
    database = source(local_tenant(), local=True).tenants[0].database

    parameters = connection_parameters(
        database, UserCredentials(user="u", password="p")
    )

    assert parameters["sslmode"] == "disable"
    assert "channel_binding" not in parameters
    assert parameters["require_auth"] == "scram-sha-256"


def test_no_connection_without_an_address() -> None:
    database = source(tenant(database={"name": "arho"})).tenants[0].database

    with pytest.raises(RegistryError, match="no address"):
        connection_parameters(database, UserCredentials(user="u", password="p"))


# The check, with the credential files


def credentials_file(path: Path, *tenant_ids: str) -> Path:
    path.write_text(
        yaml.safe_dump({t: {"user": "dba", "password": "pw"} for t in tenant_ids}),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def credential_files(tmp_path: Path) -> tuple[Path, Path]:
    return (
        credentials_file(tmp_path / "db-admin.yaml", "example-city", "other-city"),
        credentials_file(tmp_path / "db-su.yaml", "example-city", "other-city"),
    )


def test_check_accepts_matching_files(credential_files: tuple[Path, Path]) -> None:
    assert (
        check_credential_files(
            source(tenant(), tenant("other-city")), *credential_files
        )
        == []
    )


def test_check_accepts_the_rendered_form_and_one_file(tmp_path: Path) -> None:
    rendered = render(source(tenant(), tenant("other-city")))
    db_admin = credentials_file(
        tmp_path / "db-admin.yaml", "example-city", "other-city"
    )

    assert check_credential_files(rendered, db_admin) == []


def test_check_finds_tenants_missing_from_the_credential_files(tmp_path: Path) -> None:
    db_admin = credentials_file(tmp_path / "db-admin.yaml", "example-city")
    db_su = credentials_file(tmp_path / "db-su.yaml", "example-city", "gone-city")

    problems = check_credential_files(
        source(tenant(), tenant("other-city")), db_admin, db_su
    )

    assert problems == [
        "db-admin.yaml has no login for: other-city.",
        "db-su.yaml has no login for: other-city.",
        "db-su.yaml has logins for tenants not in the registry: gone-city.",
    ]


# The commands


def test_main_renders_a_file_only_its_owner_may_read(tmp_path: Path) -> None:
    (tmp_path / "source.yaml").write_text(yaml.safe_dump(registry()), encoding="utf-8")
    output = tmp_path / "tenants.yaml"

    main(["render", str(tmp_path / "source.yaml"), "--output", str(output)])

    assert output.stat().st_mode & 0o777 == 0o600
    assert isinstance(read_tenant_registry(tmp_path), RenderedRegistry)


def test_main_check_fails_on_a_problem(
    tmp_path: Path,
    credential_files: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "source.yaml").write_text(yaml.safe_dump(registry()), encoding="utf-8")
    db_admin, db_su = credential_files
    args = ["check", str(tmp_path / "source.yaml")]
    args += ["--db-admin", str(db_admin), "--db-su", str(db_su)]

    with pytest.raises(SystemExit) as exit_info:
        main(args)

    assert exit_info.value.code == 1
    assert "not in the registry: other-city" in capsys.readouterr().err


def test_main_check_accepts_a_registry_in_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "source.yaml").write_text(yaml.safe_dump(registry()), encoding="utf-8")
    db_admin = credentials_file(tmp_path / "db-admin.yaml", "example-city")
    db_su = credentials_file(tmp_path / "db-su.yaml", "example-city")

    main(
        [
            "check",
            str(tmp_path / "source.yaml"),
            "--db-admin",
            str(db_admin),
            "--db-su",
            str(db_su),
        ]
    )

    assert "is in order" in capsys.readouterr().out
