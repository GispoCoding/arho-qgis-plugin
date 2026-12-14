# Database credentials per tenant: the API runs as the user

Decided 2026-11-20. Issue #693. Related: [0003](0003-tenant-registry.md),
[0004](0004-api-sign-in.md), [0006](0006-jobs-in-the-api-container.md),
[0008](0008-who-adds-database-users.md).

On AWS the ryhti_client lambda connects as the DBA role, which owns the `hame` and `codes`
schemas. On the shared platform the API container holds no database credentials at all: every
action runs as the user who called it, with the login from the request
([0004](0004-api-sign-in.md)). Privileged work that is not an API action, migrations and code
list loads, runs in separate management containers, and the provider admin account never
reaches the server.

## Privileged steps in the API

A QGIS login (`arho_read_write`) cannot do everything the API does today:

- Import and copy disable triggers with `ALTER TABLE … DISABLE TRIGGER`, which needs table
  ownership (`_disable_cancellation_triggers` and `_disable_edit_triggers` in
  `database_client.py`).
- Finalize sets `hame.plan.final`, and `arho_read_write` has no grant on that column.
- Import and WFS import with overwrite delete from `hame.plan` and `hame.plan_matter`, which
  only `arho_admin` may do.
- Jobs are stored in `jobs.job`, where the QGIS roles have no grants.

Each of these goes through a narrow `SECURITY DEFINER` function owned by DBA, which checks its
arguments and does only its one step: disabling and enabling the triggers, setting `final`,
purging expired jobs ([0006](0006-jobs-in-the-api-container.md)). Users get `EXECUTE` on these
functions, not wider table rights, so they cannot do the same steps with plain SQL beyond what
the functions allow. Overwrite uses the delete grant that `arho_admin` already has.

The trigger functions disable triggers inside the caller's transaction, as today. The tables
stay locked until it ends, so other users' edits wait for an import or a copy to commit.
Because a user can call the disabling function by hand in QGIS or psql, it also inserts a row
into a guard table with a `DEFERRABLE INITIALLY DEFERRED` constraint trigger, which enables
the triggers again at commit. A transaction that never calls the enabling function still
leaves the triggers enabled when it ends. Monitoring also checks for disabled triggers, as a
backstop.

## Roles per action

| Action | Role |
|---|---|
| get plan, validate, get permanent identifier, get job | `arho_read_write` |
| import plan, copy plan, WFS import | `arho_read_write` |
| import plan or WFS import with overwrite | `arho_admin` |
| finalize | `arho_finalize` (new) |

`arho_finalize` is a new role, because sending a plan to Ryhti is an official act and managing
users is a different responsibility. The migration gives it to `arho_admin` with admin option,
so a customer's admin grants it to the users who finalize. Nobody has it by default. When the
AWS instances move (task 13, #666), we ask each customer who finalizes and grant the role then.
A tenant without X-Road cannot finalize at all ([0003](0003-tenant-registry.md)).

The API checks the role with `pg_has_role` before it does any work or calls Ryhti, and
answers `403` with the name of the missing role. The database grants stay the real
enforcement.

## Admin accounts

Each tenant cluster has two privileged accounts, used at different times:

- SU, the provider's admin account, created by UpCloud with the cluster. It is needed to create
  the DBA role and the database and to install PostGIS, which is not a trusted extension, and
  later for rare maintenance such as PostGIS version updates.
- DBA, our own role, created by SU with `CREATEROLE LOGIN`. It owns the schemas; migrations and
  code list loads run as it.

They are kept per tenant in two files in arho-deploy, encrypted with sops: SU in
`db-su.<env>.yaml` and DBA in `db-admin.<env>.yaml`, each `{tenant_id: {user, password}}`
under the same `tenant_id` as the registry, and never in the registry
([0009](0009-management-images.md), "Secrets"). SU is copied there from
`tofu output` when the cluster is created; the DBA password is generated then
([0003](0003-tenant-registry.md), onboarding). The DBA role has the same name in every cluster,
so the migrations and grants are the same for all tenants, and a random password of its own in
each.

SU never reaches the server. The setup runs from the operator's machine: `make setup-db
tenant=<id>`, in this repository's `backend/new_infra/Makefile`, runs the existing `setup_db`
of db_manager in its image, against the tenant's cluster over WireGuard, with SU from the
locally decrypted `db-su` file. Because it runs as SU, it requires the checkout to be the commit of the
platform's release, with no local changes (`check-release.sh`,
[0007](0007-deploy-process.md)). Other work that needs SU is done by
hand in the database, without scripts. A migration that would need SU fails until someone does
that step by hand.

The deploy places only `db-admin` on the server, as a Docker Compose secret file mounted
into the management services alone; `db-su` never leaves the operator's machine. People never use the DBA password: Gispo staff have
personal logins that reach DBA rights through `SET ROLE`
([0008](0008-who-adds-database-users.md)).

## Management containers

The management code keeps its current images: db_manager, koodistot_loader and mml_loader,
each on a standard Python base image (#702), all tagged with the same release version as the
API image so that the migrations match the code. The command line around them is Make targets
that run these images, not a new tool, and all logic in them stays in Python, never in
Ansible. On the server the targets are in the `Makefile` that ships in each release, so they
always match its images, and only DBA operations are there; the targets that need SU or the
unrendered registry are in `backend/new_infra/Makefile` and run from the operator's machine
([0007](0007-deploy-process.md), "Operations on the server").

- The management services are in a Docker Compose profile `management`, so `docker compose up`
  starts only the API and the proxy. They run only as `docker compose run --rm`, and exit.
- Migrations run on each deploy, for every tenant, started by the deploy agent
  ([0007](0007-deploy-process.md)).
- Code list loads run nightly from a cron job that Ansible installs. A run never overlaps the
  next one, and there is no lock against a deploy: a load that meets a deploy's migration
  makes one of them wait or fail, and a failure alerts and is run again.
- They offer no API.

On a healthy server only the API image runs. Monitoring alerts when a management container has
run for more than about an hour, or when any container other than the API and the proxy is up
outside those runs. Loads log to Loki, and a failure raises an alert.

The code and the images are public. Only the configuration files are secret, so the separation
comes from what each service mounts, not from what its image contains: the API service mounts
only the rendered registry, the management services only the DBA file. The deploy fails if the
API service ever references the DBA file.

## Consequences

- The audit trail in the database shows the real user for every API action.
- The new definer functions, the guard table, the `arho_finalize` role and the grants on
  `jobs.job` need migrations. Task 07 (#660) needs a test showing that a transaction that
  disables triggers and commits without enabling them leaves them enabled.
- The code that today reads one DBA connection at startup must take its connection from the
  request instead. Nothing tenant-specific may be kept in module-level state.
- The DBA file and the tenant registry sit on the same platform server. A compromise of that
  server exposes both; that is accepted. SU is not there.
- Every DBA login is logged, and an alert is raised when DBA logs in while neither the deploy
  agent nor the code list cron job is running, if UpCloud Managed PostgreSQL lets us turn on
  `log_connections` (task 03, #656).
