# Deploy process: signed releases, pulled by the server

Decided 2026-11-23, agent and Ansible details added 2026-12-08. Issue #749, implemented in
#748. Related: [0003](0003-tenant-registry.md), [0005](0005-database-credentials-per-tenant.md),
[0006](0006-jobs-in-the-api-container.md).

A merge into `main` should reach the test platform without anyone running a deploy by hand,
and production should change only when we release and approve it. Every deploy runs our code
as DBA, the role that owns every tenant's schemas
([0005](0005-database-credentials-per-tenant.md)): the migrations, and everything else in the
db_manager image. Whoever can get code into a release can run any SQL in every tenant's
database, wherever the credential is kept. So GitHub decides what may be deployed, and only the
server holds the credentials to deploy it.

## Decision

GitHub Actions holds no credentials to the servers or the databases. It builds the images,
signs them with keyless cosign, and publishes a signed release: the digests of all images that
belong together, and the files that run them. A deploy agent on each platform server polls for
a new release, verifies that it and its images are signed by this repository's release
workflow from the platform's ref, refuses a release older than the deployed one, migrates every
tenant, and then switches the API. It alerts if the signature check, a migration or the API's
health check fails. It does not roll back on its own: an operator rolls back by pinning an
earlier release through Ansible, so moving a tag in GHCR is never enough to deploy an old
release.

| | Test | Production (task 14, #667, later) |
|---|---|---|
| Data | No real customer data | Customers' real plans |
| Deploys | Every commit on `main` that passes the tests | A `v*` tag on a commit already released to test |
| Approval | None, migrations included | A reviewer other than the person who tagged |
| Images | Built from `main` | The same digests as on test, never rebuilt |

Ansible, run from an operator's machine, does everything except moving the release forward:
it installs and configures the agent and the host, places the secrets, and handles new tenants
([0003](0003-tenant-registry.md)). The server has no git checkout and builds nothing: the code
arrives only inside the signed images, and the files that run them only inside the signed
release.

Migrations must work with the previous release of the API (expand, then contract), because the
old API runs against the new schema until the switch, and after a rollback. Code review checks
this. If one tenant's migration fails, the release stops for all tenants. For the same reason
the API itself must stay backward compatible within a release: during the switch the old and
the new API serve requests side by side.

Since a release runs as DBA, the path into one is the real boundary: `main` and `v*` tags are
protected, the workflows, the agent and the Ansible roles have code owners, and production
needs a second person's approval. The mechanics and the full checklist are in #748.

## The release

The release workflow (`.github/workflows/backend-release.yml`) runs after the tests pass on
`main`. It builds the API, db_manager, koodistot_loader and mml_loader images, pushes them to
GHCR and signs each digest. Then it pushes one OCI artifact, `ghcr.io/gispocoding/arho-release`,
tagged `test-<commit>`, signs it and moves the channel tag `test` to it. The artifact holds four
files, all from the released commit:

- `manifest.json`:

  ```json
  {
    "schema": 1,
    "channel": "test",
    "version": "1423-ca851e3",
    "sequence": 1423,
    "commit": "ca851e3f2b…",
    "created": "2026-12-08T09:14:02Z",
    "alembic_head": "a1b2c3d4e5f6",
    "images": {
      "api": "ghcr.io/gispocoding/arho-api@sha256:…",
      "db_manager": "ghcr.io/gispocoding/arho-db-manager@sha256:…",
      "koodistot_loader": "ghcr.io/gispocoding/arho-koodistot-loader@sha256:…",
      "mml_loader": "ghcr.io/gispocoding/arho-mml-loader@sha256:…"
    }
  }
  ```

- `compose.yml`: the services. It starts with `name: arho`, so that every release directory
  belongs to the same Compose project, and refers to each of our images as `${API_IMAGE}`
  and so on. Relative paths (`./nginx.conf`) are used only for files in the release; files
  from Ansible have absolute paths under `/etc/arho-deploy`.
- `Makefile`: the operations on the server (see "Operations on the server").
- `nginx.conf`: a static config with no variables (see "Switching the API").

`sequence` is the number of commits on `main` up to the released commit
(`git rev-list --count`). It grows with every merge, because `main` is linear and force
pushes are blocked, so a higher number is always newer. On production the `v*` manifest has
the same `sequence` and digests as the test release of the same commit.

`schema` is the format of `manifest.json`. A new optional field keeps the number, and the
agent ignores fields it does not know. A renamed or removed field, or a changed meaning,
raises it. The agent refuses a schema it does not know, so the agent changes first and its pin
is rolled out (see "Ansible"), then the workflow.

Later, production: on a `v*` tag the workflow looks up `test-<commit>`, verifies that it is
signed from `refs/heads/main`, and fails if it does not exist. Then, in the environment
`production`, it writes a manifest with the same digests and the same files, signs it from
`refs/tags/v*` and moves the channel tag `production`.

## The deploy agent

A Python script in this repository, with code owners. It uses only the standard library and
runs on the OS's own `python3`: the platform servers run Ubuntu 26.04 LTS, which has Python
3.14, and CI tests the agent on 3.14. It runs as root, because the Docker socket it needs is
root on the host anyway. A cron line runs it every minute:

```cron
* * * * *  root  /opt/arho-deploy/arho-deploy.py 2>&1 | logger -t arho-deploy
```

It first takes an exclusive lock on `/run/lock/arho-deploy.lock` (`fcntl.flock`) and exits
quietly if another run holds it, so a deploy of up to 16 minutes never overlaps the next cron
run or a manual one. Its output goes to the journal and from there to Loki.

On each run:

1. Resolve the channel tag, or the pin from `agent.conf` if one is set. Stop if it is the
   deployed release, or a release already recorded as failed.
2. Verify the release artifact with `cosign verify`: the identity
   `https://github.com/GispoCoding/arho/.github/workflows/backend-release.yml@<platform ref>`
   and the issuer `https://token.actions.githubusercontent.com`. Verify each image digest in
   it against `refs/heads/main`.
3. Refuse a `schema` it does not know, a `channel` other than its own, and a `sequence`
   lower than the deployed one unless the release is pinned. The signature identity already
   tells the platforms apart; the `channel` check gives a readable error and still holds if
   an agent is configured with the wrong identity.
4. Unpack the release into `releases/<sequence>-<short commit>/`, write `release.env` there
   from the verified `images`, and pull the images by digest.
5. If the resolved nginx service differs from the deployed one, test the new `nginx.conf`
   with `nginx -t` in a throwaway container, with the real certificates.
6. Migrate every tenant with `make migrate`.
7. Switch the API (see "Switching the API"), then recreate nginx if step 5 found a change.
8. Move `current` to the new release, record it in `state.json`, and remove release
   directories and images beyond the last 5.

A failure in steps 2 to 7 leaves the old release running and the API on it. The agent records
the release as failed in `state.json`, alerts and does not try it again: a newer release
replaces it, or an operator runs `make deploy-retry`. Every run logs the digests it verified,
refused or deployed.

The agent writes node_exporter textfile metrics: the deployed `sequence`, commit and
`created` time, the time of the last completed run, the start time of a run in progress, the
last failure and its reason, and whether a pin is set. From these, Prometheus alerts on:

- a failed or refused release;
- no completed run for 10 minutes while no run is in progress (the agent has stopped);
- a run in progress for more than 30 minutes (a deploy is stuck; draining the old API takes
  up to 16);
- a pin older than 24 hours, so a forgotten pin does not leave a platform behind `main`.

Grafana shows the deployed version and commit of each platform. The test platform starts
without monitoring: the agent writes the metrics from the start, and the alerts in this ADR
come with monitoring (task 11, #664), once the test platform works and before production.
Until then a failure on test shows in the agent's log and in `make deploy-status`.

The agent needs cosign and crane (to resolve tags and read the artifact). It runs both as
their official images, pinned by digest in a Compose file next to the agent, which Dependabot
updates; the cosign cache lives in `/var/lib/arho-deploy/sigstore`. docker rollout is vendored
into the repository next to the agent, with its licence, and updated only when we need a fix
or a feature. None of these reaches a server until the agent pin is raised.

## Files on the server

| Path | Owner | Contents |
|---|---|---|
| `/opt/arho-deploy/` | Ansible | The agent at the pinned commit, with its tool images and docker rollout |
| `/etc/cron.d/arho` | Ansible | The agent's line and the nightly code list load |
| `/etc/arho-deploy/agent.conf` | Ansible | The channel, the expected signing identity, an optional pin |
| `/etc/arho-deploy/config.env` | Ansible | Host settings that are not secret and differ between platforms |
| `/etc/arho-deploy/secrets/` | Ansible | The Compose secrets: the rendered registry, the DBA file |
| `/etc/arho-deploy/tls/` | Ansible | Links to certbot's certificate and key for the platform's domain |
| `/var/lib/arho-deploy/state.json` | Agent | The deployed release, its `sequence` and commit, any failed release |
| `/var/lib/arho-deploy/releases/<sequence>-<commit>/` | Agent | The release's four files and `release.env` |
| `/var/lib/arho-deploy/current` | Agent | A link to the deployed release directory |

Ansible never writes under `/var/lib/arho-deploy`, and the agent writes nowhere else.
`release.env` holds only digests that the agent has just verified, so no image that skipped
the signature check can run.

## Operations on the server

Every operation on the server is a target of the `Makefile` in the release, run in its
directory, usually `cd /var/lib/arho-deploy/current`. The agent, Ansible, cron and operators
all call these targets and never their own Compose commands. Each target passes
`--env-file release.env --env-file /etc/arho-deploy/config.env` to Compose.

| Target | Run by |
|---|---|
| `make migrate [tenant=<id>] [version=<revision>]` | The agent (all tenants), operators |
| `make load-codelists [tenant=<id>]` | Cron, nightly; operators |
| `make restart-api` | Ansible after a registry change: the same `docker rollout` as a deploy |
| `make reload-nginx` | certbot's renewal hook |
| `make deploy`, `make deploy-retry`, `make deploy-status` | Operators: run the agent now, clear a failed release and run, show the state |

The `deploy` targets only call `/opt/arho-deploy/arho-deploy.py` (with `--retry` or
`--status`). On a new server, or when a release's Makefile is broken, an operator runs the
script directly. Their names stay the same in every release, because a rollback brings an
older Makefile back.

The server Makefile has only DBA operations. Anything that needs SU or the unrendered
registry (`setup-db`, `registry-check`, `registry-render`, the `tf-*` targets) is in
`backend/new_infra/Makefile` and runs from the operator's machine
([0003](0003-tenant-registry.md), [0005](0005-database-credentials-per-tenant.md)).

There is no lock between callers. The agent never overlaps itself, and code lists load at
night. A load that meets a deploy's migration makes one of them wait or fail; a failure alerts
and is run again.

`migrate` without `version` upgrades to the release's head, and running it again does
nothing. When a tenant's database is at a revision that this release's migrations do not
know, which is the case after a rollback, db_manager logs a warning and does nothing instead
of failing. `version` migrates to that revision, up or down, and fails if the database or
the revision is one the release does not know. Only operators use it: to step through
migrations, or to downgrade after a rollback (see "Rolling back").

## Switching the API

The agent starts the new API container before it stops the old one, so that a deploy turns
no user away and the old container can finish its jobs
([0006](0006-jobs-in-the-api-container.md)). Docker Compose cannot do this by itself: `docker
compose up` stops the old container first, and `deploy.update_config.order` is read only by
Swarm. So the agent runs [docker rollout](https://github.com/wowu/docker-rollout) with the new
release's files:

```sh
docker rollout -p arho -f <release>/compose.yml \
  --env-file <release>/release.env --env-file /etc/arho-deploy/config.env \
  --pre-stop-hook "sleep 10" api
```

docker rollout finds the running `api` container by project and service name, so the
container that the previous release directory started is found from the new one. It scales
`api` to two containers with `--no-recreate`, which creates the new one from the new file and
leaves the old one alone. It waits until the new one is healthy, runs the hook in the old one
and stops it with `docker stop`. If the new container never becomes healthy, docker rollout
removes it, the old one keeps running and the agent alerts. The hook runs with `sh`, so the
API image needs one, and the API must become healthy within docker rollout's timeout (60
seconds by default, `-t` to change).

The `api` service has no host port and no `container_name`, because two containers run at
once; it has a `healthcheck`, and `stop_grace_period: 16m`, so that `docker stop` waits for its
jobs.

nginx runs in Compose, on the same network as `api`, and is the only service that publishes a
host port. It replaces the nginx on the host and terminates TLS. Its image is pinned as
`nginx:<stable version>@sha256:<index digest>` in `compose.yml`. Its config is the release's
static `nginx.conf`, mounted read-only: `listen 443 ssl default_server`, `server_name _`, and
the certificate and key at fixed paths under `/etc/arho-deploy/tls/`, which Ansible links to
certbot's files. CI tests it with `nginx -t` in the pinned image. certbot's renewal hook runs
`make reload-nginx`. The upstream for the API:

```nginx
resolver 127.0.0.11 valid=5s ipv6=off;   # Docker's DNS, so nginx sees containers come and go

upstream api {
    zone api 64k;
    server api:8000 resolve;             # nginx 1.27.3 or later
    # No keepalive: a request sent on a kept-alive connection that the stopping container
    # closes is a sent POST, which nginx does not retry, and the client gets 502.
}

# in the location:
proxy_pass http://api;
proxy_next_upstream error timeout;
```

During a switch, `api` resolves to both containers and nginx sends requests to both. The
hook's `sleep 10` lets nginx find the new container before the old one stops. After SIGTERM
the old container refuses new connections, and nginx sends those requests to the new one.

nginx itself changes only when a release changes `nginx.conf` or the nginx image, which is
rare. The agent compares `docker compose config nginx` of the deployed and the new release
and, only if they differ, runs `up -d --no-deps --force-recreate nginx` after the API switch.
That drops the connections open at that moment, for about a second. The new config has
already passed `nginx -t` before the migrations (step 5), so a broken config stops the
release before anything changes.

Rejected for the switch: blue/green on two host ports behind the host nginx, because it needs
two service definitions and the agent must track the live colour; a `503` drain in the API
before a stop-first restart, because every test deploy would block new jobs for up to 15
minutes and the plugin would have to handle `503`.

## Rolling back

1. Find the release to go back to: its `manifest.json` in an older release directory, the
   deployed versions in Grafana, or `crane digest ghcr.io/gispocoding/arho-release:test-<commit>`.
2. Set the pin for the platform in the arho-deploy inventory and run the agent part of the
   playbook from the local working copy; the pull request for the pin follows. Ansible
   writes the pin into `agent.conf` and changes nothing else. The pin only chooses which
   signed release runs: the agent verifies it like any other.
3. On its next run the agent deploys the pinned release, without the `sequence` check. Its
   `make migrate` does nothing, because the databases are at a newer revision, and the older
   API runs on the newer schema (expand, then contract). The agent stays on the pin.
4. Only if the schema itself must go back: in the newer release's directory, which the agent
   keeps, take a `pg_dump` of the tenant and run
   `make migrate version=<older release's alembic_head> tenant=<id>`, one tenant at a time.
   A downgrade can drop data. Only the newer release has the downgrade steps, so it never
   runs from `current`, and only after step 3, so the newer API is no longer running.
5. Fix forward on `main`, then remove the pin through Ansible. The agent deploys the newest
   release, which migrates again as usual.

A rollback restores the code, not the data. Data damaged by a migration is restored from the
tenant's backup ([transition plan](../transition-plan.md) decision 10).

## Ansible

The playbooks and roles are in this repository, in `backend/new_infra/ansible/`, with code
owners. arho-deploy holds only what belongs to one installation: the inventory and variables of
test and production, the tenant registry and the sops files.

Whatever changes a remote system runs only from the code that the platform runs.
`backend/new_infra/check-release.sh <platform>` refuses unless this repository's checkout has
no uncommitted changes under `backend/` and `HEAD` is the `commit` in the signed manifest that
the platform's channel, or its pin, points to in GHCR. The playbooks run it as their first
task, and so do the two Make targets that change remote systems: `tf-apply` (UpCloud) and
`setup-db` (a tenant cluster, as SU and DBA). So an operator works on test from
`origin/main` once its release is built, and on production from the `v*` tag that
production runs; changes to the roles reach production only with a release, after test. The other targets
(`registry-check`, `registry-render`, `tf-plan`) change nothing remote and run from any
checkout, also with modified code.

Ansible installs the agent from `deploy_agent_commit`, a pin per platform in the arho-deploy
inventory. On the operator's machine it runs `git fetch`, refuses the commit unless
`git merge-base --is-ancestor <commit> origin/main` succeeds, and copies the agent's files from
`git archive <commit>`, never from the working tree. The server needs no git. The agent does
not update itself, so a broken release can never break the agent that would deploy its fix.
A change to the agent is merged into `main`, the test pin is raised in a pull request in
arho-deploy, and after a deploy on test has worked, the production pin.

On a platform server Ansible:

- installs Docker Engine and the Compose plugin from Docker's apt repository, held at the
  current major version, and sets `"live-restore": true` so that a daemon upgrade or restart
  does not stop the containers;
- keeps `unattended-upgrades` on Ubuntu's security pockets, adds Docker's repository within
  the held major version, and never reboots: a kernel reboot is done by hand, and an alert
  fires when `/var/run/reboot-required` is older than 7 days;
- writes the files it owns (see "Files on the server") and the cron file;
- after a registry or secret change, runs `make restart-api` in `current`. It does not
  migrate: `make setup-db` migrates a new tenant's database
  ([0003](0003-tenant-registry.md), "Onboarding a tenant"), and the agent every tenant on
  each release.

Ansible sets up the host with its own modules: packages, files, cron, secrets. It acts on the
running application only with `make restart-api` from the release's `Makefile` (see
"Operations on the server"), run in `current`, and never through its own Compose commands.
Ansible decides when it runs; the release decides what it does, so after a rollback Ansible
still runs the commands that fit the deployed release. Of the targets in
`backend/new_infra/Makefile`, Ansible runs only `make registry-render`, on the operator's
machine ([0003](0003-tenant-registry.md)); `tf-*` and `setup-db` are steps an operator runs
by hand.

On a new server Ansible only installs. The agent's first run deploys the channel's newest
release; Ansible never starts the API with an image of its own choosing.

## Dependency updates

nginx and the tools run on the server, so their updates follow the same path as code: a pull
request, the tests, a release. Dependabot covers the `docker-compose` files (nginx, the agent's
tool images), the Dockerfiles (the Python base image), `pip`, and GitHub Actions. For `pip`,
`open-pull-requests-limit: 0` switches off version updates, so every Python pull request from
Dependabot is a security update. Ordinary Python upgrades are a reviewed `make pip-upgrade`
pull request on our own schedule.

A workflow merges a Dependabot pull request without review, after the protected checks pass,
only when `dependabot/fetch-metadata` reports:

- an nginx patch version, or a new digest of the same tag;
- a new digest of the same tag of our Python base image;
- a Python security update at patch level.

Everything else waits for review. GitHub Actions, the agent's tool images and anything under
the agent or `.github/workflows/` are never merged automatically, because they can sign or
verify releases.

A merge reaches only test. With production (#667) come two checks: Prometheus alerts when
production is behind test and its release is more than 14 days old, and a daily workflow
opens an issue when a security pull request has been on `main` for 7 days without a `v*` tag.

## Consequences

- The test platform changes with every merge, migrations included. It must never hold real
  customer data; if it does ([transition plan](../transition-plan.md) open question on FI-TEST data), it needs the same approval
  as production.
- An urgent production fix still goes through `main` and the test platform first.
- While GitHub or GHCR is down, the deployed release keeps running and deploys wait. There is
  no way to deploy around the signature check.
- GHCR cleanup must keep every released image and artifact.
- DBA stays on each platform server, mounted only into the management services, as
  [0005](0005-database-credentials-per-tenant.md) accepts.
- Some changes take two releases, because of expand-then-contract.
- nginx moves from the host into Compose.
- A deploy can take up to 16 minutes, while the old API container finishes its jobs. The next
  deploy waits for it.
- A change to the agent or its tools reaches a server only when an operator raises its pin.

Rejected: a git checkout on the server, also of signed commits, because a commit signature
does not prove that the commit is on `main` or passed the tests; building images on the
server, because production must run the tested digests and the build would run third-party
code next to DBA; an agent that updates itself from the release; systemd timers, for one
scheduler (cron) on the host; a lock between callers, for the reason above; and the nginx
config inline in `compose.yml`, because Compose would interpolate every `$` of nginx's own
variables.

Rejected: Ansible as the deploy agent, run on the server from cron in an execution
environment container, so that operators could deploy with the same playbook. A deploy is a
sequence of checks and steps, not a state to converge on: the playbook would wrap the same
cosign, crane, `make` and docker rollout calls in `command` tasks and move the lock, the
failed-release record and the metrics into YAML, where they are harder to test than in the
agent's unit tests. It would add ansible-core, its collections and an image to pin and update,
running as root with the Docker socket next to DBA. It would reach the server through the same
pinned `git archive` as the agent, so it saves no work there. And a playbook that deploys from
an operator's machine would let Ansible choose the release, which this ADR keeps on the server.
An operator deploys by hand by running the agent with `make deploy` on the server.
