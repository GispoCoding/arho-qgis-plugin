# API sign-in: tenant secret and database login

Decided 2026-11-19. Issue #690. Related: [0003](0003-tenant-registry.md),
[0005](0005-database-credentials-per-tenant.md).

The API is reachable only from the networks where the tenant databases are reachable ([transition plan](../transition-plan.md)
decision 7), but many tenants share it, and one tenant must never reach another's data. A
caller therefore proves two things on every request: that it belongs to the tenant, with a
tenant secret, and that it may use the tenant's data, with a database login. The API holds no
database credentials of its own; it uses the login it is given. This answers the open question
of #690 ("can we hand over the database credentials from QGIS to the API?") with yes, plus the
tenant secret. It replaces the short-lived token made by a database function, proposed in the
redesign document.

## The request

Every request carries three headers:

- `X-Arho-Tenant`: the `tenant_id`.
- `X-Arho-Tenant-Secret`: the tenant secret.
- `Authorization: Basic`: the user's database user name and password.

They never go in the request body or the URL. The API holds them only for the request, or for
the job it starts ([0006](0006-jobs-in-the-api-container.md)), never writes them to disk or a
queue, and never logs them: logging and error tracking scrub these headers.

## The checks, in order

1. Look up `tenant_id` in the registry and compare the tenant secret with its stored hashes,
   in constant time ([0003](0003-tenant-registry.md)). The tenant must be enabled.
2. Connect to the tenant's cluster with the user's login.
3. Only after both succeed, use the tenant's X-Road and SYKE credentials, if the tenant has
   X-Road ([0003](0003-tenant-registry.md)).

An unknown tenant, a disabled tenant, a wrong tenant secret and a failed database login all
give the same `401`, so the answer does not tell which tenants exist. A caller who passes
both checks but lacks the role an action needs gets a `403` that names the role
([0005](0005-database-credentials-per-tenant.md)).

A failed database login is told apart from a cluster that is not available by whether the
server asked for the password: psycopg reports no SQLSTATE for a failed connection, but
libpq records whether the password was used (`pgconn.used_password`). If it was, the
cluster refused this login (a wrong password, an unknown or expired user, a role that may
not log in or connect), and the answer is the same `401`. If it was not, the connection
failed before the login was checked (unreachable, refused, too many connections, failed TLS
or channel binding, an authentication method other than SCRAM), and the answer is `503`
"The database is not available.", logged at `ERROR` with the `tenant_id` and the reason.
Two configuration mistakes land on the other side: a `pg_hba.conf` rule that rejects the
connection gives `503`, and a database name in the registry that does not exist gives
`401`, because PostgreSQL checks it only after the password. Both affect every user of the
tenant, so the logs show them at once.

The tenant secret is the first gate, in front of the database. It also covers a case the
separate clusters do not: decision 4 gives every cluster the same role names, so one person's
password could happen to work on another tenant's cluster.

## Failed sign-ins

The API does not limit failed sign-ins. It logs each one at `WARNING` with the reason
(unknown tenant, disabled tenant, wrong tenant secret, failed database login), the
`tenant_id` and the source address, never the secret or the login, and a burst of failures
per tenant or per address raises an alert in Grafana
([transition plan](../transition-plan.md) decision 9).

A limit was planned and dropped. The API is reachable only from the tenants' access paths,
not from the internet, and a limit would not stop the guessing that is possible from there.
A tenant secret is a random 256-bit token, which cannot be guessed at any rate. A database
password can be guessed only by someone who already holds their own tenant's secret, and
they can usually reach that tenant's cluster directly, where PostgreSQL has no limit either
(see "Open question: direct database connections"). A limit in the API would close one of
two doors, and could lock out a whole office behind one shared address. The alert sees a
guessing attempt through the API; failed logins in the clusters' own logs would cover the
other door. If the API ever becomes reachable from wider networks than the tenants' access
paths, a limit comes back first.

## Transport

HTTPS only, also inside the VPN, because the IP allow list and site-to-site access modes
carry the traffic outside our own tunnel. The API has a public DNS name that resolves to its
private address, and a Let's Encrypt certificate obtained with the DNS-01 challenge, so QGIS
trusts it without a custom CA. The DNS provider must support DNS-01 through an API; task 02
(#655) picks it.

## The connection to the cluster

The API passes each user's login on to the tenant's cluster, so that connection is
encrypted too, but it does not check the cluster's certificate against a CA. It connects
with:

- `sslmode=require`, the registry's default ([0003](0003-tenant-registry.md));
- `channel_binding=require`, which ties the SCRAM login to the TLS connection in use;
- `require_auth=scram-sha-256`, so that a password never goes out in plain text or as an
  `md5` hash.

The management commands connect the same way. In a `local` registry with `sslmode=disable`
there is no TLS to bind to, so only `require_auth` applies.

`verify-full` was the first choice and was dropped. The API and the clusters share
UpCloud's private network, and no cluster has a public address. Someone who could pose as a
cluster there would already control one of our machines on that network, or UpCloud itself,
and a CA check stops neither. `verify-full` would cost a CA file to deploy and watch, and a
complete outage of every tenant, the API and the management commands at once whenever
UpCloud rotates its CA before the new one is deployed. It also needs the name the API
connects to in the cluster's certificate, which a private address may not be. It would not
catch the likely mistake either: a registry entry that points at another tenant's cluster,
whose certificate is just as valid.

Channel binding covers what is left. Someone who poses as the cluster cannot relay the
user's login to the real cluster, and cannot finish the login, because they do not know the
cluster's stored SCRAM keys, so they never see a working session. They do see one login
attempt, and could try to guess a weak password from it offline. A tenant whose cluster is
reached over another network would need `verify-full` with a CA of its own; the registry
gets those fields then, and accepts only `require` and, locally, `disable` until then.

## The plugin

- The plugin settings hold the API address and the `tenant_id`, which are not secret.
- The tenant secret is kept in the QGIS authentication database, encrypted with the user's
  master password, as an auth configuration that the plugin refers to by id.
- The database login comes from the user's existing QGIS PostgreSQL connection, so the user
  does not enter it twice.

A customer's admin can hand these out as one settings file or through the QGIS auth
configuration export.

## Open question: direct database connections

The tenant secret guards only the API. QGIS connects to the tenant's cluster directly,
through the customer's access mode (#695), with the database login alone. Every cluster uses
the same role names, user names are easy to guess (`firstname.lastname`), and PostgreSQL has
no lockout after failed logins. Someone who reaches another tenant's cluster address could
therefore try logins there, and a reused or weak password would let them in.

The proposed answer, to be decided in the access modes ADR (#695): every tenant's access
path reaches only its own cluster and the API. The access mode is chosen per tenant, so the
separation is set up per tenant too:

- IP allow list: the cluster's IP filter lists only that tenant's addresses.
- WireGuard: a WireGuard interface of its own per tenant, with forwarding rules that allow
  only that tenant's cluster.
- SSH tunnel: an account per tenant, with `PermitOpen` limited to its own cluster and the API.
- Site-to-site: the tenant's VPN gateway forwards only to its own cluster.

Gispo staff are the one exception: their own WireGuard peers and SSH accounts reach every
cluster, for admin and support work, and they sign in with their personal logins
([0008](0008-who-adds-database-users.md)). These peers and accounts belong to named staff
members only, and are removed when someone leaves.

The platform server is allowed in every cluster, or shares one private network with all of
them; UpCloud always allows the whole range of an attached SDN network. That is safe only
because the server forwards each tenant's traffic to that tenant's cluster alone, and its own
API traffic is guarded by the tenant secret. Onboarding ([0003](0003-tenant-registry.md))
checks from the tenant's access path that the API answers and that another tenant's cluster
cannot be reached.

## Consequences

- The tenant secret is shared by all users of a tenant. Anyone who leaves the customer keeps
  it until it is rotated, but still needs a working database login.
- Every request opens a database connection with the user's login, so connection pooling is
  per user and tenant, not one shared pool.
- Task 08 (#661) changes the plugin to send the three headers.
