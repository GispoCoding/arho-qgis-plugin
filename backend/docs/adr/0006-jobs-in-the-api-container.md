# Jobs run in the API container

Decided 2026-11-19, revised 2026-11-23 (job rows, shutdown and deploys). Issue #691. Related:
[0004](0004-api-sign-in.md), [0005](0005-database-credentials-per-tenant.md),
[0007](0007-deploy-process.md).

On AWS a request could run as a job (`"run_as_job": true`, see
`docs/ryhti-client-jobs.md`) because API Gateway cut requests at 29 seconds. The first plan
for the shared platform had a separate worker that polls `jobs.job` in every tenant database.
That worker cannot work now: it would need database credentials for every tenant, and the
platform keeps none ([0005](0005-database-credentials-per-tenant.md)). The user's login
exists only in the request ([0004](0004-api-sign-in.md)). So there is no separate worker, and
jobs run in the API container that received the request, with the login held in memory.

Jobs are still needed. Our own proxy has no 29-second limit, but QGIS cuts network requests
after 60 seconds by default (one global user setting), customer firewalls drop idle
connections, and large exports, imports and WFS imports are not known to fit.

## How a request runs

The API container runs an async web server. Every request is answered in its own HTTP
response, unless the client sends `"run_as_job": true`; only then does the API store a job,
answer `202` with the `job_id` at once, and run the action in the background. The client
decides, as today: the plugin sets the flag for actions that can be slow, and the job API of
`docs/ryhti-client-jobs.md` stays as it is.

Work that uses the CPU, and every job, runs in a pool of worker processes started with the
container: 4 processes to begin with, at most 2 running jobs per tenant. A job that finds the
pool or its tenant's share full waits in a queue in the memory of the API process, together
with its login, and starts when a slot frees up. The queue only absorbs bursts: a user who
starts three exports gets the third one a little later instead of an error. A pool process is
replaced after a number of jobs, to contain leaks, and the container has a memory limit in
Docker Compose. The login reaches the pool process only through the pool's pipe in memory,
never as an environment variable or a command-line argument.

No container is started per request or per job. That would cost a Python start-up and its
imports on every job, would need the Docker socket in the API container, which is root on the
host, and would write the credentials to the container configuration on disk. To scale, run
more API replicas on more servers.

## Job rows

The row stores the job's response, so that any API container (the next one during a deploy,
another replica later) can answer the poll. The job itself can only run in the container that
received the login. The queue is in that container's memory; the row only shows the status.
No process reads `queued` rows to find work.

Job rows stay in each tenant's `jobs.job`. When a job is done, its whole response
(`{statusCode, body}`) goes into `result`, as on the lambda; a large payload, such as an
exported plan, goes to S3 and the result holds its `download_url`. `arho_read_write` gets
`SELECT`, `INSERT` and `UPDATE` on the table, and row-level security lets a user see their
own jobs (a new `created_by` column) and `arho_admin` see all jobs of its tenant.

A job has one deadline: 15 minutes after `created_at`, for waiting in the queue and running
together. The API process enforces it: at the deadline a queued job is dropped, a running
job's pool process is killed and replaced, and the job is written `failed`. A job that fails
while still queued is logged as such, so that long waits show up. A hard crash (an OOM kill,
a host failure) cannot write anything, so `get_job` reports a job that is still `queued` or
`running` past its deadline as `failed`, and stores that with the polling user's login. There
is no heartbeat. A crashed job is therefore reported up to 15 minutes late, which is
acceptable while crashes are rare.

The one deadline keeps the other limits short. The plugin gives up polling after 16 minutes,
and a container that stops is done 15 minutes after its last job was submitted. A job that
waits in the queue for most of its 15 minutes means the server is overloaded, and `failed` is
then the honest answer.

Jobs are still deleted 7 days after they were created, when a new job is submitted. The delete
goes through a `SECURITY DEFINER` function without arguments, `jobs.purge_expired()`, because
under row-level security a user's own delete would reach only their own jobs.

## Shutdown and deploys

On SIGTERM the API does what uvicorn does by default: it closes its socket and finishes the
open requests. Its shutdown then waits for its running and queued jobs, and exits when they
are all `done` or `failed`. A job still unfinished at its deadline is written `failed` by the
container itself, which still holds the login. Every job was submitted before SIGTERM, so a
container exits at most 15 minutes after it, and `stop_grace_period: 16m` covers that. The
API never answers `503` while it stops: nginx retries a refused connection on the new
container.

A deploy starts the new API container before it stops the old one
([0007](0007-deploy-process.md)). For 10–20 seconds both containers serve requests. Both are
full APIs on the same databases, and the poll of a job that runs in the old container is
answered by either one from the row. So nothing is lost and no user is turned away by a
deploy, and the old container's jobs finish in the background.

## Consequences

- Decision 3 of the [transition plan](../transition-plan.md) loses its job worker: the API container and the management
  containers ([0005](0005-database-credentials-per-tenant.md)) remain.
- A crash loses the running and queued jobs, because only the crashed container held their
  logins; `get_job` reports them `failed` after their deadline. A deploy loses none.
- API changes must stay backward compatible within a release, because the old and the new API
  serve requests side by side during a deploy, as the schema must
  ([0007](0007-deploy-process.md)).
- The per-tenant job limit and the rate limits of [0004](0004-api-sign-in.md) are counted per
  container, so a tenant can have 2 jobs in each container during a deploy. A shared store
  comes with the second replica.
- A test on the test platform runs a job of about a minute through a deploy while requests
  keep coming: no request gets `502`, the job ends `done`, and the new container answers its
  poll.
- The numbers (pool size, per-tenant limit, deadline) are starting values, to be tuned after
  measuring.
