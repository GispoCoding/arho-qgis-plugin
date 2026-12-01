# Deploy process: signed releases, pulled by the server

Decided 2026-11-23. Issue #749. Related: [0003](0003-tenant-registry.md),
[0005](0005-database-credentials-per-tenant.md), [0006](0006-jobs-in-the-api-container.md).

A merge into `main` should reach the test platform without anyone running a deploy by hand,
and production should change only when we release and approve it. Every deploy runs our code
as DBA, the role that owns every tenant's schemas
([0005](0005-database-credentials-per-tenant.md)): the migrations, and everything else in the
db_manager image. Whoever can get code into a release can run any SQL in every tenant's
database, wherever the credential is kept. So GitHub decides what may be deployed, and only the
server holds the credentials to deploy it.

## Decision

GitHub Actions holds no credentials to the servers or the databases. It builds the images,
signs them with keyless cosign, and publishes a signed release manifest: the digests of all
images that belong together. A deploy agent on each platform server polls for a new manifest,
verifies that it and its images are signed by this repository's release workflow from the
platform's ref, refuses a manifest older than the deployed one, migrates every tenant, and then
switches the API. It alerts if the signature check, a migration or the API's health check
fails. It does not roll back on its own: an operator rolls back by pinning an earlier manifest
through Ansible, so moving a tag in GHCR is never enough to deploy an old release.

| | Test | Production (task 14, #667, later) |
|---|---|---|
| Data | No real customer data | Customers' real plans |
| Deploys | Every commit on `main` that passes the tests | A `v*` tag on a commit already released to test |
| Approval | None, migrations included | A reviewer other than the person who tagged |
| Images | Built from `main` | The same digests as on test, never rebuilt |

Ansible, run from an operator's machine, still does everything except moving the release
forward: it installs and configures the agent, and handles Compose files, secrets and new
tenants ([0003](0003-tenant-registry.md)). It also migrates a new tenant itself.

Migrations must work with the previous release of the API (expand, then contract), because the
old API runs against the new schema until the switch, and after a rollback. Code review checks
this. If one tenant's migration fails, the release stops for all tenants. For the same reason
the API itself must stay backward compatible within a release: during the switch the old and
the new API serve requests side by side.

Since a release runs as DBA, the path into one is the real boundary: `main` and `v*` tags are
protected, the workflows and the agent have code owners, and production needs a second
person's approval. The mechanics and the full checklist are in #748.

## Switching the API

The agent starts the new API container before it stops the old one, so that a deploy turns
no user away and the old container can finish its jobs
([0006](0006-jobs-in-the-api-container.md)). Docker Compose cannot do this by itself: `docker
compose up` stops the old container first, and `deploy.update_config.order` is read only by
Swarm. So the agent runs [docker rollout](https://github.com/wowu/docker-rollout):

```sh
docker rollout api --pre-stop-hook "sleep 10"
```

It scales `api` to two containers, waits until the new one is healthy, runs the hook and stops
the old one with `docker stop`. If the new container never becomes healthy, the old one keeps
running and the agent alerts. Ansible installs docker rollout pinned to a commit and its
checksum: it uses the Docker socket, which is root on the host, so it sits inside the same
boundary as the agent.

The `api` service has no host port and no `container_name`, because two containers run at
once; it has a `healthcheck`, and `stop_grace_period: 16m`, so that `docker stop` waits for its
jobs.

nginx runs in Compose, on the same network as `api`, and is the only service that publishes a
host port. It replaces the nginx on the host and terminates TLS; the certificates are mounted
read-only from the host, and certbot's renewal hook runs
`docker compose exec nginx nginx -s reload`. Its upstream for the API:

```nginx
resolver 127.0.0.11 valid=5s ipv6=off;   # Docker's DNS, so nginx sees containers come and go

upstream api {
    zone api 64k;
    server api:8000 resolve;             # nginx 1.27.3 or later; older: a variable in proxy_pass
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

Rejected for the switch: blue/green on two host ports behind the host nginx, because it needs
two service definitions and the agent must track the live colour; a `503` drain in the API
before a stop-first restart, because every test deploy would block new jobs for up to 15
minutes and the plugin would have to handle `503`.

## Consequences

- The test platform changes with every merge, migrations included. It must never hold real
  customer data; if it does ([transition plan](../transition-plan.md) open question on FI-TEST data), it needs the same approval
  as production.
- An urgent production fix still goes through `main` and the test platform first.
- GHCR cleanup must keep every released image and manifest.
- DBA stays on each platform server, mounted only into the management services, as
  [0005](0005-database-credentials-per-tenant.md) accepts.
- Some changes take two releases, because of expand-then-contract.
- nginx moves from the host into Compose.
- A deploy can take up to 16 minutes, while the old API container finishes its jobs. The next
  deploy waits for it.
