# Management images: one-off containers on a plain Python image

Decided 2026-12-09. Issue #702. Related: [0003](0003-tenant-registry.md),
[0005](0005-database-credentials-per-tenant.md), [0007](0007-deploy-process.md).

db_manager, koodistot_loader and mml_loader stay three images, as
[0005](0005-database-credentials-per-tenant.md) decided. They are management commands run
from the command line, not functions behind an API: each run is a
`docker compose run --rm`, which does one job and exits. This ADR decides how the images are
built and run, which files they read, and how they are tested. ryhti_client is not part of
it: it becomes the long-running API container in #703.

## Code and the Lambda copies

The code moves to `backend/services/<name>/`, with the same files as in `backend/lambdas/`.
The `aws` branch is cut from `main` before the services replace the lambdas in
development and tests. From then on AWS work happens only on `aws`. The copies in
`backend/lambdas/` (and `backend/infra/`) stay on `main` for reference only: they are not
built, deployed or tested, and they are deleted when AWS is retired (#738).
`make build-lambda` is removed, so an AWS deploy from `main` fails instead of pushing images
that are not Lambda images.

The ryhti_client Lambda container stayed in `docker-compose.dev.yml` and in the tests until
#703 replaced it with the API ([0010](0010-api-service.md)). The tests of its actions now
run against the API, on a database that the new db_manager created and migrated. Its code
stays in `backend/lambdas/` for reference, like the other copies.

## The image

- Base: `python:3.13-slim-trixie`, pinned by digest and updated by Dependabot
  ([0007](0007-deploy-process.md), "Dependency updates"). It is the same Python as the Lambda
  image on glibc, so the same wheels install. What goes away is the Lambda runtime: the
  handler entry point, the runtime interface emulator on port 8080, and the preinstalled
  boto3.
- No boto3. The services read no AWS service, and `database/db_helper.py` has no AWS
  Secrets Manager code: it stays only on the `aws` branch.
- `WORKDIR /app`, `PYTHONDONTWRITEBYTECODE=1`.
- The image keeps the repository's layout under `/app`: `backend/<path>` is at
  `/app/<path>`. `services` is a package, with the service in `services/<name>/` and the
  shared modules next to it (see "Shared modules and operator commands"), so the imports are
  the same in the image and on the host. The development mounts use the same paths.
- A fixed non-root user and group, UID and GID 10001.

## The command line

The entry point is `python -m services.<name>`, with arguments parsed by argparse. The commands keep
the Lambda action names, so the two copies stay easy to compare. The one exception is
`setup_db`, the Lambda's `create_db`: it takes the name of the function and of the operator
target `make setup-db` ([0005](0005-database-credentials-per-tenant.md)).

```sh
db_manager setup_db
db_manager migrate_db [--version REV]
koodistot_loader [--no-suomifi-codes] [--no-local-codes]
mml_loader
```

Logs go to stdout and stderr. A failure exits non-zero, so cron and the deploy agent see it.
The SU login is read only by `setup_db`, so the other commands run without it; the DBA login
is on every server.

`migrate_db` no longer runs `setup_db` first, as the Lambda did. `setup_db` needs SU and
`migrate_db` runs as DBA, and SU never reaches the server
([0005](0005-database-credentials-per-tenant.md)). On an empty database `setup_db` comes
first.

The server Make targets of [0007](0007-deploy-process.md) (`make migrate`,
`make load-codelists`) and the operator targets of [0003](0003-tenant-registry.md) and
[0005](0005-database-credentials-per-tenant.md) (`make setup-db`, `make registry-check`,
`make registry-render`) wrap these commands.

## Tenants, credentials and the registry

The management commands take an optional tenant; without one they work on every tenant
(#711). They find the tenants and their addresses in the tenant registry, and their logins in
a credential file:

- `db-admin.<env>.yaml`: per `tenant_id`, the DBA `user` and `password`. Ansible places it on
  the server as it is.
- `db-su.<env>.yaml`: per `tenant_id`, the SU `user` and `password`. It is decrypted only on
  an operator's machine and never reaches the server.

Both are YAML, encrypted with sops in arho-deploy like the registry, and share one model in
which unknown fields are errors. Neither holds addresses: those are only in the registry. The
name of a cluster's maintenance database (`defaultdb` on UpCloud) is a setting of db_manager,
not a field of the files.

This changes [0003](0003-tenant-registry.md) and [0005](0005-database-credentials-per-tenant.md)
in three points; their text is updated with the pull requests that implement them:

- SU and DBA are in two files, not both in `db-admin.<env>.yaml`.
- The management services mount the rendered registry as well as `db-admin`. They see the
  tenants' SYKE and X-Road credentials, which are on the server anyway. The API still never
  mounts `db-admin`, and the deploy still fails if it does.
- The registry model lives in a module of its own, `backend/services/tenants_helper.py`, a
  shared module (see "Shared modules and operator commands") that every image that reads the
  registry copies in, as all images copy `database/`. It does not belong to the API or to
  `database/`. It reads its files through `secrets_helper`, which never imports it. Its
  commands are `python -m services.tenants_helper check` and `render`, run in the
  db_manager image. `check` also checks that `db-admin` and `db-su` list exactly the
  registry's tenants. Comparing the addresses with `tofu output` comes with the OpenTofu that
  creates the clusters (#716).

Every command that works on tenant databases first loads and checks the registry and its
credential file, with the same code as `services.tenants_helper check`. If any check fails, it touches no
tenant. A tenant with an address is migrated and loaded whether it is enabled or not, so its
schema stays current until it is offboarded; a tenant without an address is still being
onboarded and is skipped.

## Shared modules and operator commands

Code that several images need, and that is not a service of its own, is a shared module of
the `services` package: `services/secrets_helper.py` (#707) and `services/tenants_helper.py`
(#709).
Each is copied into every image that needs it, together with its commands, so a command is
in more images than the ones that run it. A Compose service definition decides which image
runs a command, and with which user, mounts and network. The operator commands run in the
db_manager image, each from its own service definition with only the access it needs, so
neither a new image nor a db_manager command is needed for them:

| Command | Where it runs | Runs as | Mounts | Network |
|---|---|---|---|---|
| `python -m services.secrets_helper check` | server: deploy agent, Ansible | root, no capabilities | the secrets' source directory, read-only | none |
| `python -m services.tenants_helper check`, `render` | an operator's machine | the operator | the decrypted registry, `db-admin`, `db-su` | none |

db_manager's own command line keeps only the database commands. If the image's name becomes
misleading, it can be renamed; nothing else depends on it.

## Isolation

Each container sees only what is mounted into it, so a secret that is not mounted cannot be
read from that container, whatever its UID. Without user namespace remapping, though, a UID in
a container is the same UID on the host, and a process that escapes into the host can read
the files of other containers that run with its UID through `/proc/<pid>/root`. So
containers share a UID only when they may see the same secrets: the management images run as
10001, the API (#703) as 10002. "Secrets" below decides how the secrets reach them.

Every service has:

- `cap_drop: [ALL]`: no Linux capabilities, so even root in the container cannot bypass file
  permissions, change owners or send raw packets. The services only make outbound
  connections and read files.
- `security_opt: [no-new-privileges:true]`: no setuid binary or file capability can raise a
  process's rights.
- `read_only: true`: the image cannot be changed at run time. mml_loader unpacks the MML zip
  into `/tmp`, so it gets a `tmpfs` there; the others write nothing.

No service uses the host's PID, IPC or network namespace, `privileged`, or the Docker socket.

## Secrets

A secret reaches a service as a file in `/run/secrets/`; a setting that is not secret is an
environment variable (#707). On the server the settings are in `/etc/arho-deploy/config.env`
and in the release's `release.env` and Compose file ([0007](0007-deploy-process.md)). The
secrets are:

| File | Contents | Read by |
|---|---|---|
| `tenants.yaml` | The rendered registry ([0003](0003-tenant-registry.md)): tenant ids, hashes of the tenant secrets, database addresses, `xroad` blocks | Management (10001), API (10002) |
| `db-admin.yaml` | The DBA login per tenant | Management (10001) |
| `db-su.yaml` | The SU login per tenant; never on the server | `db_manager setup_db` |
| `mml-apikey` | The MML API key | mml_loader (10001) |
| `api-db.yaml` | The API's database login per tenant, until #766 | API (10002) |
| `syke-apikey` | The key of SYKE's public Ryhti API | API (10002) |
| `object-storage.yaml` | The Object Storage access key and secret key (#706) | API (10002) |

So the tenant ids, the database addresses and the X-Road identifiers reach the server inside
the registry, and no secret is an environment variable. The API holds no tenant secret, only
its SHA-256 hash ([0004](0004-api-sign-in.md)).

The API has no database role of its own. From #709 on it connects as the user who called,
with the login that comes with each request ([0004](0004-api-sign-in.md),
[0005](0005-database-credentials-per-tenant.md)), so its tests pass a login with each call.
Until then, from #703, it reads one temporary login from `api-db.yaml`, in the format of
`db-admin.yaml`, for the tenant `TENANT_ID`; it never mounts `db-admin.yaml`. In
development and tests the file holds the DBA login, as the Lambda's environment does now:
the QGIS roles cannot write the `jobs` schema until #756. #709 keeps the file as a fallback
for development only: a call without the sign-in headers runs with this login, when a
setting that `docker-compose.dev.yml` sets turns the fallback on. #766 removes the file,
its reader, the connection the API opens at startup and the fallback, in the same pull
request as #714, when the plugin starts to send the headers.

Our code reads secrets in one way: the shared module `services/secrets_helper.py` reads a
named file from a directory, `/run/secrets` by default, with one function per secret, such
as `read_dba_credentials` and `read_mml_apikey`. It is copied into every image that reads
secrets. The database credentials are `UserCredentials`, the pydantic model of
`database/db_helper.py`, which `get_connection_parameters` takes. The in-process tests call
the same functions with the directory set to `secrets/` (below). No code reads a login or a key from an environment
variable.

The one exception was the ryhti_client Lambda, which stayed in development and tests until
#703 and #708 replaced it. It reads the DBA login and `SYKE_APIKEY` from the environment
through `get_user_credentials` and `get_secret` of `database/db_helper.py`. Nothing on
`main` runs it now, but those functions stay as long as the copies in `backend/lambdas/`
do, because the copies import them (#738). The services and their tests use only the
loader.

Each secret is a Compose secret with a `file:` source, listed only under the services that
may read it. Compose bind-mounts the file as it is on the host, so the host file's owner and
mode are what the container sees. The source directory is a Compose variable, and it is the
only difference between development, the tests and the server:

- On the server it is `/etc/arho-deploy/secrets/` ([0007](0007-deploy-process.md)), owned by
  root with mode `0700`. Ansible decrypts the sops files and writes each one there, owned by
  the UID of the services that mount it, with mode `0400`. Docker resolves the path as root,
  so the services read their files without being able to enter the directory. The registry,
  which both UIDs read, is written once per UID.
- In development and tests it is `backend/secrets/`, which git ignores. `make dev-secrets`
  writes it from `.env`, so `.env` stays the one file a developer edits, with `.env.dev` as
  its committed example, and shell values win as they do for the tests. The `dev-*`
  targets and the test session run it before Compose starts.

`make dev-secrets` plays the part of Ansible. It writes:

- `db-admin.yaml` and `db-su.yaml` from `DBA_USER`, `DBA_USER_PW`, `SU_USER` and
  `SU_USER_PW`, for the two tenants of the local registry (from #709; before, for the one
  tenant `TENANT_ID`);
- `postgres-user` and `postgres-password`, the SU login as plain values, for the
  development database container, which reads them through `POSTGRES_USER_FILE` and
  `POSTGRES_PASSWORD_FILE`. That container stands in for the cluster, whose SU UpCloud sets
  on the server, where `db-su.yaml` repeats it as well. The `setup_db` test fails at once if
  the two differ;
- from #703 until #766, `api-db.yaml`, the DBA login again, for the API;
- `mml-apikey` from `MML_APIKEY`, and every other key in the same way;
- from #709 on, `tenants.yaml`: the local registry, rendered by
  `python -m services.tenants_helper render`, the code that renders the server's registry.
  It has `local: true` and two tenants, `dev` and a second one, each on its own Postgres
  container of `docker-compose.dev.yml`, with `sslmode` `disable`; their tenant secrets come
  from `.env`. So the secrets are stored as their hashes and checked by the same model; the
  plugin, run locally, sends the plain secret. The test session renders the same registry,
  so development and tests use one registry, and #711 migrates both tenants through it.

Compose can also make a secret from an environment variable (an `environment:` source), which
would read `.env` directly, but it refuses that for `read_only` services. The services stay
`read_only` in development and tests too, so that a write the server would refuse fails there
first. Such a secret is also copied into the container, not mounted, so its owner and mode
would not be the server's.

`db-su.yaml` is in the source directory only where `setup_db` runs: an operator's machine,
development and tests.

A secret mounted into services of two UIDs could not have one owner, so the secrets check
refuses that.

### Checking the server

The modes on the server are set by Ansible, not by code the tests run, so the server checks
them itself. `make check-secrets`, in the release's `Makefile` (#748), runs
`python -m services.secrets_helper check` in the db_manager image, from its own service
definition: as root without capabilities, which may enter the root-owned directory but not
read the files, with no network, the source directory mounted read-only and the release's
`docker compose config` as input. It reads only owners and modes, and fails, naming the
file, if:

- a secret file that a service mounts is missing or is a link;
- a secret file is not owned by the UID of the services that mount it, or its mode is not
  `0400`;
- two services of different UIDs mount the same file;
- the source directory is not owned by root with mode `0700`.

It runs after every change to the server's secrets or services:

- The deploy agent runs it before it migrates ([0007](0007-deploy-process.md), step 6), so a
  release that mounts a secret the server does not hold correctly fails, and the old
  release keeps running (#748).
- Ansible runs it after it writes the secrets and before `make restart-api`, and the play
  fails if it does (#718).

The file modes stop only processes without capabilities: root with Docker's default
capabilities reads any file (`CAP_DAC_OVERRIDE`). The protection is that a file is mounted
only into the services of its UID, and that every service drops all capabilities.

The kernel's side was checked by hand on Docker 29.9.3 (Linux VM of Docker Desktop) on
2026-12-11, with the file on a named volume, because Docker Desktop does not apply owners
and modes to files bind-mounted from macOS: UID 10001 read its own `0400` file through a
read-only mount with no capabilities; UID 10002 and root without capabilities could not.

## Development and tests

`docker-compose.dev.yml` runs the three images under their old service names in the
`management` profile, so `docker compose up` does not start them. In development they mount
their code read-only. The `dev-*` Make targets keep their names and use
`docker compose run --rm`. The ryhti_client Lambda container stayed until #703.

The session fixture migrates the test database in-process, with `setup_db` and `migrate_db`
of `services.db_manager`, so a failing migration shows as a failing fixture with its
traceback. `test_services.py` runs each image once through `docker compose run --rm`:

- db_manager runs `setup_db`, then `migrate_db` without the SU login, on the session
  database, which is already at head, and checks that it is still at head. `setup_db`
  without the SU login fails. A throwaway database cannot be migrated on the same server:
  roles are cluster-wide, and the migrations create them without `IF NOT EXISTS`.
- koodistot_loader loads the code lists, as the earlier tests did through the Lambda.
- mml_loader loads the boundaries from the live MML API. Each run starts a job at MML, so
  the test has a skip marker; remove it to run the test locally. It also needs `MML_APIKEY`.

The secrets have their own tests (#707):

- The test fixtures read the logins through the loader, from `secrets/`, not from `.env`.

- The secrets check runs in-process on files in a temporary directory, and fails on each
  case of "Checking the server".
- In `docker compose config`, every management service drops all capabilities, and no
  secret file is mounted into services of two UIDs. The development services that stand in
  for the platform, such as the database container, are not ours to harden.
- `test_services.py` copies `secrets/` to a temporary directory with the server's
  owners and modes, using sudo, and checks that UID 10001 reads its files and that UID 10002
  and root without capabilities cannot. It needs passwordless sudo and Linux, so it is
  skipped elsewhere; CI's runners have both. On macOS, Docker Desktop does not apply the
  host's owners and modes to bind-mounted files, so the test would prove nothing there.

## Implementation

- #700: the `aws` branch is cut before #702 merges.
- #702, with the tenant-less command line of #705 and the three services of #708: the
  `services/` copies; `database/db_helper.py` without the Secrets Manager code; the image;
  the command line (`setup_db`, the Lambda's `create_db`, is the one command that reads the
  SU login); the hardening; the dev Compose services and Make targets; the tests, with the
  live MML test behind a skip marker; and the removal of `make build-lambda`.
- #705: `migrate_db` as [0007](0007-deploy-process.md) describes it: upgrade to head by
  default, a warning and no change on a revision the release does not know, `--version` to
  migrate up or down to a given revision.
- #707: secret files in `/run/secrets` instead of environment variables, read by one loader;
  `db-admin.<env>.yaml` and `db-su.<env>.yaml`, read for the tenant `TENANT_ID` until #711;
  `mml-apikey`; the maintenance database name as a setting; Compose secrets from a source
  directory; `make dev-secrets` and the git-ignored `secrets/`; the logins and keys out of
  the management services' test fixtures' environment, while the Lambda keeps its own;
  `services/secrets_helper.py` with its `check` command, tested against the development
  `docker compose config` and
  files in a temporary directory, as the server's Compose file (#717) and `Makefile`
  (#748) do not exist yet; `pydantic` and PyYAML in the services' `requirements.in`; the
  secrets tests (see "Secrets"); `services` as a package, kept at its repository path in the
  images; the text of
  [0005](0005-database-credentials-per-tenant.md) ("Admin accounts") and step 3 of the
  onboarding in [0003](0003-tenant-registry.md).
- #706: the Object Storage endpoint and bucket in `config.env`, its keys in
  `object-storage.yaml` for the API.
- #709: the API connects with each request's login; it keeps `api-db.yaml` only for the
  development fallback (`ARHO_DEV_LOGIN_FALLBACK`); its tests pass a login with each call;
  the registry model in `services/tenants_helper.py`, with
  `python -m services.tenants_helper check` and `render` run in the db_manager image; the
  local registry with two tenants and a second Postgres container, written by
  `make dev-secrets`; the text of [0003](0003-tenant-registry.md) ("Code"). Before #711.
- #711: the tenant argument; every tenant with an address, enabled or not; the checks before
  any tenant is touched; the management services mount the rendered registry and `db-admin`,
  and connect through `connection_parameters` of `services/tenants_helper.py`;
  the text of [0005](0005-database-credentials-per-tenant.md) ("Management containers").
- #703: ryhti_client as a web service instead of the API Gateway event handler, with the
  same actions and responses and a health endpoint: the new server code. Its image runs as
  UID 10002, without `db-admin`, and reads `syke-apikey` and, until #766, its temporary
  login from `api-db.yaml`; `backend/lambdas/` leaves mypy.
- #708: ryhti_client in development and tests, once #703 replaces its Lambda container;
  the Lambda's environment variables go with it. `get_user_credentials` and `get_secret`
  stay for the copies in `backend/lambdas/` until #738.
- #718: the nightly code list load from cron; Ansible writes the secrets with their owners
  and modes and runs `make check-secrets`.
- #748: `make check-secrets` in the server's `Makefile`; the deploy agent runs it before it
  migrates; the step goes into [0007](0007-deploy-process.md) with it.
- #766: the API loses `api-db.yaml`, its reader, its startup connection and the
  development fallback, in the same pull request as #714.
- #738: `backend/lambdas/` and `backend/infra/` are deleted when AWS is retired.

## Consequences

- The images are smaller and have no AWS code: the plain base image is about 200 MB, while
  the Lambda runtime alone took 510 MB of each Lambda image.
- `main` cannot deploy to AWS. A fix for an AWS instance is made on `aws`.
- The registry model and the command checks come in #709 and #711; until then the commands
  read one database's address from environment variables, and from #707 its login from
  `db-admin.yaml`.
- Until #709 the API connects with one login for every request, and in development and
  tests that login is DBA, so the tests cannot show that an action respects the QGIS
  roles' grants.
- A management container that is compromised gets the registry's SYKE and X-Road
  credentials as well as DBA.
- A new kind of secret means deciding which UID may read it, and so which containers it
  goes into. Ansible then needs the owner of its file.
- The owners and modes on the server are set by Ansible and checked only on the server, by
  the secrets check; CI tests the check and the kernel behaviour, not Ansible's settings.
- A secret that two UIDs read is written once per UID.
- `.env` still holds the development logins and keys, but only `make dev-secrets` reads
  them; the code reads files, the same way in every environment.
- Since #708 the running code reads the DBA login one way, through the loader. The
  environment path in `database/db_helper.py` stays only for the Lambda copies.
