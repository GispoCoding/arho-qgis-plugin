# Tenant registry

Decided 2026-11-20. Issue #689. Related: [0004](0004-api-sign-in.md),
[0005](0005-database-credentials-per-tenant.md), [0006](0006-jobs-in-the-api-container.md),
[0008](0008-who-adds-database-users.md).

The shared platform serves many customers (tenants) from one API container, and each tenant
has its own PostgreSQL cluster ([transition plan](../transition-plan.md) decisions 4 and 5). The tenant registry is the single
source of truth for which tenants exist: OpenTofu creates a cluster for each, and the API
reads it to know where each tenant's database is and which X-Road identity to use. It holds no
database credentials: the user sends their own database login with every call
([0004](0004-api-sign-in.md)), and the credentials for migrations and setup are in a separate
file ([0005](0005-database-credentials-per-tenant.md)).

## Contents

One entry per tenant:

- `tenant_id`: a lowercase slug, `[a-z0-9-]`, such as `example-city`. It never changes once issued,
  because it names the cluster and appears in plugin settings, logs and monitoring labels.
- A display name.
- `enabled`.
- `tenant_secrets`: a list of tenant secrets ([0004](0004-api-sign-in.md)). A list, so that a
  secret can be rotated without downtime: add the new one, let users switch, remove the old
  one. Today each tenant has one secret shared by its users; per-user secrets would fit the
  same list. A secret has at least 32 characters, so a password typed by hand is refused.
- The cluster: plan size and `termination_protection` (default `true`), read by OpenTofu.
  A local registry has none.
- The database: address, port, database name and `sslmode`, by default `require`
  ([0004](0004-api-sign-in.md), "The connection to the cluster"). The address is filled in
  after OpenTofu has created the cluster, so it is optional until then.
- `xroad`, optional: the X-Road client id as four fields, each checked on its own: the
  instance (`FI` or `FI-TEST`), the member class (`GOV`, `MUN`, `ORG` or `COM`), the member
  code (a business id) and the subsystem code; together, for example,
  `FI-TEST/MUN/0123456-7/arho`. Then the SYKE `clientId` and `secret`, and the X-Road TLS client certificate and key if the security server requires
  client TLS per subsystem (task 12, #665, settles that). The block is complete or missing; a
  block with only some of its fields is an error.

A tenant without `xroad` uses only the database. The actions that need Ryhti (validate,
finalize, get permanent identifier) answer `409` with "X-Road is not configured for this
tenant" before doing any work; the local actions (get plan, import, copy, WFS import, jobs)
work as usual. Such a tenant needs none of the DVV and SYKE steps of task 01.

A registry for development and tests has `local: true` at the top. Only such a registry
may set a tenant's `sslmode` to `disable`, because the database containers there have no
TLS. The model refuses `disable` anywhere else, so `check`, `render` and the API at startup
refuse it too.

The list of fields is not final. A new field goes into the code first, as an optional field
with a default, and then into the registry. A `schema_version` at the top of the file makes a
larger reshape explicit.

The registry holds only machine-readable data that code reads. Free-form notes about a tenant,
such as who manages its users ([0008](0008-who-adds-database-users.md)), do not go in it.

## Storage

The registry is one YAML file per environment in arho-deploy (`tenants.test.yaml`,
`tenants.prod.yaml`), encrypted with sops like the other secrets ([transition plan](../transition-plan.md) decision 8). Every
value is encrypted; nothing in it is plain text in the repository. The tenant secrets are
stored there in plain text under that encryption, so they can be handed out again.

## Code

The registry model (Pydantic) lives in `services/tenants_helper.py`, a shared module that
every image that reads the registry copies in ([0009](0009-management-images.md), "Shared
modules and operator commands"). Unknown fields are errors, so a misspelt field fails loudly
instead of being ignored. The model has two forms, which share every field except the tenant
secrets: the source form, with the plain secrets, which the commands read, and the rendered
form, with each secret as `sha256:<hex>`, the only form the API accepts. A plain registry
mounted by mistake therefore stops the API at startup, and the API never holds a working
tenant secret. The module has two commands, run in the db_manager image as
`python -m services.tenants_helper …`, not as a new tool:

- `check` validates the decrypted file and checks that `db-admin` and `db-su` list exactly
  its tenants. Once OpenTofu creates the clusters, it also reports, given
  `tofu output -json`, any tenant whose address differs from the cluster OpenTofu knows,
  which catches copy mistakes and recreated clusters. That comparison comes with the
  OpenTofu code, when the shape of its output is known.
- `render` does the same and writes the copy for the server: each tenant secret replaced by
  its SHA-256 hash, so the server never holds a working tenant secret. A plain SHA-256 is
  enough because the secrets are random 256-bit tokens, not passwords. It refuses an enabled
  tenant without an address, and a file that is already rendered.

Make targets in this repository's `backend/new_infra/Makefile` wrap them
(`make registry-check`, `make registry-render`). They run only on the operator's machine,
take the path of an arho-deploy working copy, and run the db_manager image built from the
local checkout. They change nothing remote, so they run from any checkout, also with modified code.
The render that reaches the server is run by Ansible, which requires the checkout to be the
commit of the release that the platform runs ([0007](0007-deploy-process.md), "Ansible"), so
the model that checks the file is the one that reads it.
arho-deploy holds no Make targets: its pre-commit hook calls the check here. Ansible runs the render and copies its output to the server as a
Docker Compose secret (`/run/secrets/tenants.yaml`), readable only by the container user. All
logic is in Python; Ansible only calls the targets and copies files. CI holds no sops key and
only checks that the file is encrypted.

The API reads the file at startup, when its module is imported, and refuses to start if it
does not parse or is not rendered. A change to the
registry takes an Ansible run, which switches the API container with `make restart-api` while
the old one finishes its jobs ([0006](0006-jobs-in-the-api-container.md),
[0007](0007-deploy-process.md)). There is no hot reload.

No endpoint ever returns registry contents. The registry is used on the server only, after
the caller has passed both checks of [0004](0004-api-sign-in.md).

## OpenTofu

A Make target in `backend/new_infra/Makefile` extracts the tenant ids and the cluster fields
from the decrypted registry and passes them to OpenTofu as `TF_VAR_tenants`, next to the
existing variable file. OpenTofu creates one managed PostgreSQL cluster per tenant with
`for_each`. No other field, and no secret, reaches OpenTofu or its state.

Removing an entry, or misspelling an id, would make OpenTofu destroy that tenant's cluster
and its data. Two guards stop that:

- Each cluster has UpCloud's termination protection, which refuses to delete or power off the
  cluster, set from the tenant's `termination_protection`. OpenTofu's `prevent_destroy`
  cannot do this, because it applies to every instance of a `for_each` resource at once.
  Task 03 (#656) tests that a protected cluster cannot be destroyed.
- The Make target refuses to apply a plan that destroys any cluster, unless a flag is given.

`make tf-apply` changes real infrastructure, so like Ansible it requires the checkout to be
the platform's release (`check-release.sh`, [0007](0007-deploy-process.md)). `make tf-plan`
runs from any checkout.

## Onboarding a tenant

An operator does this by hand, from their own machine, in a local arho-deploy working copy,
with the Make targets of this repository. Nothing is pushed until the tenant works.

1. Pull current `main`. With `sops edit tenants.<env>.yaml`, add the tenant: id, display name,
   cluster fields, a tenant secret from `openssl rand -base64 32`, and the `xroad` block if
   the tenant uses X-Road. No address yet.
2. `make tf-plan`, check that exactly one new cluster appears with the right name and size,
   then `make tf-apply`.
3. From `tofu output`, put the address into the registry entry and the SU credentials into
   the tenant's entry in `db-su.<env>.yaml`. Generate the DBA password into its entry in
   `db-admin.<env>.yaml` ([0005](0005-database-credentials-per-tenant.md)).
4. `make setup-db tenant=<id>` over WireGuard. As SU it creates the DBA role, the database
   and PostGIS, then as DBA it migrates the database to the head of the release that the
   platform runs, which proves that SU, DBA and the address are right. Its checkout is that
   release's commit ([0007](0007-deploy-process.md), "Ansible"), so the schema matches the
   API. Both parts do nothing when run again.
5. Run Ansible: the registry is rendered and checked against `tofu output` and copied to the
   server, and the API is switched with `make restart-api` ([0007](0007-deploy-process.md)).
   Finally, Ansible should check that the API answers for the new tenant with a test login.
   If a release was deployed after step 4, Ansible refuses, because the checkout is no
   longer the platform's commit: pull, run step 4 again to migrate to the new head, and run
   Ansible. Once the registry is on the server, every later release migrates the tenant.
6. Commit, push and merge into `main`.
7. As SU, create the personal logins of the Gispo staff; as DBA, create the admin logins the
   customer asks for ([0008](0008-who-adds-database-users.md)).
8. Hand the tenant secret, the admin passwords and the plugin settings to the customer.
   Whoever manages the tenant's users, the customer's admins or we, creates the users and
   grants `arho_finalize`.

`make tf-apply` and the Ansible run accept uncommitted changes in the arho-deploy working
copy, but refuse to run when its local branch is behind `origin/main`, so that a local run
never rolls back a colleague's merge. While the new tenant exists only locally, a colleague who applies from `main` gets a
plan that would destroy its cluster, which the guards above refuse; a colleague who runs
Ansible from `main` drops the tenant from the API until the merge, which does no harm before
the hand-off.
If the operator's machine is lost midway, SU can be read again from `tofu output`, DBA reset
with it, and the steps repeated from step 3.

## Offboarding a tenant

1. Set `enabled: false` and run Ansible, so the API refuses the tenant.
2. Take a final `pg_dump` to Object Storage ([transition plan](../transition-plan.md) decision 10) and agree its retention
   with the customer.
3. Set `termination_protection: false` and apply.
4. Remove the entry and its `db-admin` and `db-su` entries, and apply with the destroy flag.

## Consequences

- Adding a tenant needs a OpenTofu apply and an Ansible run. With tens of tenants this is
  acceptable; a platform database or OpenBao can replace the file later without changing what
  the API reads.
- The address exists in two places, the registry and the OpenTofu state. The check against
  `tofu output` at each Ansible run keeps them in step.
- The registry and the SYKE secrets sit on the platform server, so a compromise of that server
  exposes every tenant's X-Road and SYKE credentials. Only the tenant secrets are protected by
  hashing.
