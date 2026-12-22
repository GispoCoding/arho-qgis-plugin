# The API service: the ryhti_client code behind FastAPI

Decided 2026-12-15. Issues #703 and #708. Related: [0004](0004-api-sign-in.md),
[0006](0006-jobs-in-the-api-container.md), [0007](0007-deploy-process.md),
[0009](0009-management-images.md).

The ryhti_client Lambda becomes the long-running API container of the shared platform. Its
behaviour stays the same: the same actions, the same request bodies, the same answers. The
code is the Lambda's code, copied. We delete what only Lambda needs, and we add only what a
web server needs. Anything else changes in a later issue: jobs in the pool (#704), the
sign-in and the tenant's cluster (#709), X-Road per tenant (#712), file storage (#706).

"The API" is the running service: the Compose service `api`, its port, image and secrets.
`services/ryhti_client` is all of its code; the API runs nothing outside it.

## The server

The container runs FastAPI on uvicorn, in one process. ADR 0006 needs exactly one process
per container, because the job queue and the per-tenant limits of #704 are in its memory.
There is no gunicorn: more capacity means more replicas behind nginx, not more processes.

On the server nginx is in front of the API ([0007](0007-deploy-process.md)). It terminates
TLS and switches the upstream during a deploy. In development the plugin calls uvicorn
directly.

The entry point is `python -m services.ryhti_client`, as for the management images
([0009](0009-management-images.md)). Its `__main__.py` sets up logging and calls
`uvicorn.run` on port 8000, with uvicorn's defaults for the rest:

- `proxy_headers` is on, and uvicorn reads the trusted proxy from `FORWARDED_ALLOW_IPS`,
  by default `127.0.0.1`, which trusts no one inside a container. On the server it is
  nginx's fixed address in the Compose network (#717), so the access log and the log of
  failed sign-ins (#709) see the real client. It is never `*`.
- Graceful shutdown has no time limit of its own. Compose's `stop_grace_period` is the one
  outer bound ([0006](0006-jobs-in-the-api-container.md)).

The Dockerfile starts it in exec form, `CMD ["python", "-m", "services.ryhti_client"]`, so
that the process gets SIGTERM itself. A shell in between would swallow it, and every stop
would end in SIGKILL after 16 minutes.

## Requests and responses

| Method and path | What it does |
|---|---|
| `POST /v0/ryhti` | Every action, with the same JSON body as before: `{"action": ..., ...}` |
| `GET /health` | Liveness only: `200` with no database call and no sign-in |

The path is the path of the AWS API Gateway URL, so a user moving to UpCloud changes only
the host. A later API with a route per action can live beside it under another prefix.

The action's `{statusCode, body}` is no longer sent as such. `statusCode` is the HTTP status
and `body` is the JSON body, as API Gateway sent them. Compression is standard HTTP:
`GZipMiddleware` compresses when the request sends `Accept-Encoding: gzip`
(`minimum_size=1000`, `compresslevel=6`). The app, not nginx, compresses, so development,
the tests and the server behave the same. The Lambda's two encodings (base64 for API Gateway,
`"encoding": "gzip+base64"` in a direct invocation) go away.

The endpoint reads the raw JSON body. It declares no pydantic model, so FastAPI never
answers with its own `422`. `check_request` stays the only validation, and the copied
`return_500_on_unhandled_exceptions` turns any other error, a malformed body included,
into the `500` body that API Gateway gave.

The endpoint is a plain `def`. FastAPI runs it in anyio's thread pool, at the default of
40 threads. The action code blocks on SQLAlchemy, `requests` and owslib, and most of its
time is spent waiting for the database or a remote API, which releases the GIL. An
`async def` would block the event loop, and with it every other request and the health
check.

## The code

The Lambda's code is copied to `backend/services/ryhti_client/` without changes first,
in a commit of its own, so that `git diff` from that commit shows everything that leaving
Lambda changed. `lambda_function.py` becomes `app.py`.

Deleted, because only Lambda needs it:

- In `app.py`: `LambdaContext`, the API Gateway payload and response types,
  `CompressedResponse`, `compress`, the `format_*_response` functions,
  `is_api_gateway_event`, `normalize_payload`, `handler` and `run_job_event`, the boto3
  Lambda client, the `READ_FROM_AWS` Secrets Manager block, and `JOB_RUNNER` with
  `choose_job_starter`.
- In `jobs.py`: `LambdaClient`, `lambda_job_starter`, `worker_event`, `is_worker_event`
  and the `botocore` import, with their tests.

Changed, because a web server needs it:

- The DBA login comes from `api-db.yaml` and the SYKE key from `syke-apikey`, through the
  loader of #707, instead of from the environment ([0009](0009-management-images.md),
  "Secrets").
- Both `create_engine` calls (`DatabaseClient` and `JobStore`) get `poolclass=NullPool`.
  An engine is still made per request, as on Lambda, and from #709 on it has to be, because
  each request brings its own login. On Lambda the process froze after the call. A server
  that runs for weeks would keep each request's pooled connections open until the garbage
  collector found the old engine. With `NullPool` a connection closes when its session
  returns it, at the end of each transaction and of each `with Session()` block. A request
  then opens a few more connections than before, and the WFS import one per plan.

  Measured on the development plan, `get_plan` opens three connections, one after another,
  and takes about 330 ms instead of the Lambda's 180 ms. Opening a connection costs about
  25 ms, and each new connection is a new server process that loads the table definitions
  and PostGIS before its first query. That cost is accepted until it matters. Keeping
  connections warm across requests would need a pool per login, because from #709 on each
  request brings its own. #709 decided against it: such a pool would keep each user's
  password in memory after the request, which [0004](0004-api-sign-in.md) does not allow,
  so the engine per request stays, with one more connection for the sign-in check.
- The `Received payload` line logs at `debug`, on `getLogger(__name__)` instead of the root
  logger (see "Logging").

Kept as it is: everything else. The module-level `os.environ` reads stay, and there is no
settings object: #709 and #712 move the tenant settings to the registry anyway. From #709 the
registry is read at import as well, with `read_tenant_registry()` of
`services/tenants_helper.py`, so a missing, plain or broken registry stops the API before it
listens. The registry is the same for every request; the tenant and the login of a request
never go into module-level state. The S3
client stays a module-level boto3 client, configured as before, until #706. The debugpy
block stays, and `make dev-debug-ryhti` starts the new service for the debugger. Comments
and docstrings that say "lambda" stay, unless they describe deleted code.
`JobNotStartedError`, `JobStore.fail` and the `502` for a job that cannot start stay too:
the inline run cannot fail that way, but #704's pool can.

`get_permanent_plan_identifier` needs X-Road. Without the `XROAD_*` settings it gives the
same `500` as on the Lambda, until #712 sets X-Road up per tenant.

The image keeps boto3, for S3 only. The "No boto3" of [0009](0009-management-images.md)
concerns the management images.

## Jobs until #704

`run_as_job` works as it does in development today: the job runs inline. The API stores the
job row, runs the action inside the submit request, writes the result and answers `202`
with the `job_id`. `get_job` then finds the job `done`. The plugin's submit-then-poll flow
works unchanged, but the submit returns only after the work is done.

#704 replaces the inline run with the process pool of [0006](0006-jobs-in-the-api-container.md).
The pool does not depend on the sign-in, so #704 and #709 can come in either order.

A job needs a login that may write `jobs.job`. Until #756 only the `api-db.yaml` login
may, so after #709 a signed-in call can run an action directly but cannot submit a job;
calls without the headers still take the development fallback. #756 gives the QGIS roles
the grants and row-level security of [0006](0006-jobs-in-the-api-container.md). It comes
before #714 and #766, the pull request in which the plugin signs in and `api-db.yaml`
goes.

## Logging

Nothing configured logging on Lambda; the runtime did. Under uvicorn the root logger would
stay at `WARNING`, and every `info` line of the copied code would be lost. So
`__main__.py` sets:

- the root logger to `INFO`, with `logging.basicConfig`, as the management services do;
- the `services.ryhti_client` logger to `RYHTI_CLIENT_LOG_LEVEL`, by default `INFO`.

Every module of the service logs below `services.ryhti_client`, so `DEBUG` there shows the
request payloads and the other debug lines of our code, while botocore, urllib3, SQLAlchemy
and uvicorn stay at `INFO`. On the server the level is an Ansible variable in `config.env`.
To debug a request, an operator sets it to `DEBUG`, runs the playbook, which restarts the
API without downtime, and sets it back afterwards (#718, #747). A payload can hold personal
data, so debug logging stays short and leaves a trace in arho-deploy.

The duration lines and uvicorn's access log stay as they are, `/health` included.

## Image

As the management images ([0009](0009-management-images.md), "The image"):
`python:3.13-slim-trixie` by digest, `/app` with the repository's layout, no Lambda runtime.
The API runs as UID and GID 10002, with `cap_drop: [ALL]`,
`security_opt: [no-new-privileges:true]` and `read_only: true`. It mounts `tenants.yaml`
(from #709), `api-db.yaml` (until #766), `syke-apikey` and `object-storage.yaml` (from
#706), and never `db-admin.yaml`.

The health check is a Compose healthcheck, not a `HEALTHCHECK` in the Dockerfile, so the
server can choose its own interval for docker rollout. It uses the Python of the image,
because the image has no curl:

```yaml
healthcheck:
  test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
```

## Development and tests

The service replaces the Lambda container in `docker-compose.dev.yml`,
`docker-compose.debug.yml`, the Makefile and the tests, in the same pull request. It listens
on host port 8084 (`API_PORT`), and the plugin's development URL becomes
`http://localhost:8084/v0/ryhti`. Before the Lambda container left, one comparison ran every
action, synchronous and as a job, against both on the same data. Its results are in the
pull request, not in the repository.

The in-process tests import `services.ryhti_client` instead of adding
`lambdas/ryhti_client` to `sys.path`. The end-to-end tests in `test_services.py` post to
`/v0/ryhti` and read the HTTP status and body.

The Lambda's code stays in `lambdas/ryhti_client/` for reference, like the other Lambdas
([0009](0009-management-images.md)): it is not built, run or tested, and mypy skips all of
`backend/lambdas/`. `get_user_credentials` and `get_secret` in `database/db_helper.py` stay
as long as it does, because the Lambdas import them; they go with `lambdas/` (#738).

## The plugin

The plugin sends every request in the same HTTP format, with `Accept-Encoding: gzip` as a
header, and reads the status and body of the reply. The direct-invocation format and
`is_api_gateway_url` go away. The plugin then works the same with the new service and with
AWS API Gateway, which the AWS customers use until #666. Lambda emulator work for AWS hotfixes
uses the plugin copy on the `aws` branch.

Outside development the address is `https://`: nginx terminates TLS on the server (#717).
Before the plugin sends logins with its calls (#714), it refuses an `http://` address other
than localhost (#762). Qt would ask for gzip and decompress the reply by itself if the
plugin set no `Accept-Encoding` header; #763 lets it.

## Consequences

- The behaviour stays that of the Lambda, so the plugin needs no change beyond the reply
  format, and the old and new answers can be compared action by action. One difference:
  an answer under 1000 bytes is not compressed, where the Lambda compressed every answer
  to a caller that accepted gzip.
- One container holds up to 40 requests at once, 80 during a deploy, and each holds about
  one connection to its tenant's cluster, a job about two. The memory limit of the container
  and the `max_connections` of the cluster plans must allow for that (#716, #742). If they do
  not, lower anyio's limit; the real load is far below it.
- nginx (#717) leaves `gzip` off for the API, passes `/v0/ryhti` through unchanged and has a
  fixed address for `FORWARDED_ALLOW_IPS`.
- The thread pool, the inline jobs and the per-request engines are starting points.
  #704 changes the jobs, and measurements may change the rest.
