# Who adds database users

Decided 2026-11-23. Issue #694. Related: [0003](0003-tenant-registry.md),
[0004](0004-api-sign-in.md), [0005](0005-database-credentials-per-tenant.md).

Every person who uses ARHO signs in with their own database login, in QGIS and in the API
([0004](0004-api-sign-in.md)). Each tenant has its own cluster, so somebody has to create,
change and drop the logins in every tenant. The roles for this exist since the move to personal
database users: `arho_admin` has `CREATEROLE` and `ADMIN OPTION` on `arho_read_write` and
`arho_read_only`, and [0005](0005-database-credentials-per-tenant.md) adds `arho_finalize` the
same way. This ADR decides who uses them, and how.

## Who manages the users of a tenant

It is agreed with each customer and can change at any time: the customer's own admins, or
Gispo, which suits a small tenant with one or two users. The choice is not recorded in the
code, in the tenant registry or in arho-deploy; support checks it with the customer. The
mechanism below is the same in both cases, so a change needs no work on the existing users.

## Ordinary users

Ordinary users are always created as `arho_admin`, with plain SQL from any client (QGIS DB
Manager, pgAdmin, psql):

```sql
SET ROLE arho_admin;
CREATE ROLE "matti.meikalainen" LOGIN PASSWORD '…';
GRANT arho_read_write TO "matti.meikalainen";   -- or arho_read_only; plus arho_finalize
RESET ROLE;
```

`SET ROLE arho_admin` is required, for two reasons:

- `CREATEROLE` is a role attribute, and attributes are never inherited. An admin who runs
  `CREATE ROLE` as their own login gets "permission denied to create role".
- Since PostgreSQL 16, the role that creates a login gets `ADMIN OPTION` on it, and only that
  role may change or drop it. Created as `arho_admin`, a user can be managed by every admin of
  the tenant. Created by one person's login, only that person could manage it.

A forgotten `SET ROLE` fails with a clear error and creates nothing. Passwords are reset with
`ALTER ROLE … PASSWORD` and users removed with `DROP ROLE`, both after `SET ROLE arho_admin`.
Anyone can change their own password with `ALTER ROLE CURRENT_USER PASSWORD …` or psql's
`\password`, which sends only a hash.

In a tenant where Gispo manages the users, our staff logins (below) also hold `arho_admin` and
create users the same way, so a later handover to the customer only means creating the
customer's admin logins.

We add no database functions for this, and the plugin never gets user management or any
admin permission in the database. The plugin connects with the user's own login and never
needs more.

## Admins

Customers get admin rights (`arho_admin`) in the tenants where they manage their users. They
never get DBA rights: DBA owns the schemas, and a schema changed by hand would make a
migration fail, which stops the release for every tenant ([0007](0007-deploy-process.md)).

Only we create admin logins, as DBA, on request. This is policy and also how PostgreSQL works:

- To grant `arho_admin`, a role needs `ADMIN OPTION` on it. `arho_admin` does not have that on
  itself; only DBA, which created it, does.
- A login created as `arho_admin` makes `arho_admin` a member of that login (the `ADMIN OPTION`
  above). Granting `arho_admin` to it would be a membership loop, which PostgreSQL refuses,
  even for a role that holds `ADMIN OPTION`. So an existing user cannot be promoted: we create
  a new admin login, and the old one is dropped.
- Admin logins created by DBA cannot be dropped or have their grants revoked by the customer's
  admins.

At onboarding ([0003](0003-tenant-registry.md)) we create the admin logins the customer asks
for, two if they manage their own users, so that one person leaving does not lock them out.
The first password goes with the tenant secret, through no prescribed channel: the database
can only be reached from the customer's network (#695), and the admin changes the password at
once.

## Gispo staff

Each of us who supports a tenant has a personal login in its cluster. It reads by default and
gets DBA rights only by an explicit `SET ROLE`:

```sql
-- as SU
CREATE ROLE "staff.name" LOGIN;
GRANT arho_dba TO "staff.name" WITH INHERIT FALSE, SET TRUE;
SET ROLE arho_dba;
GRANT arho_read_only TO "staff.name";
GRANT arho_admin TO "staff.name" WITH INHERIT FALSE, SET TRUE;   -- tenants Gispo manages
RESET ROLE;
```

An accidental write fails until the person runs `SET ROLE arho_dba`, and the database log
names the person (`session_user` stays theirs after `SET ROLE`). The operator creates these
logins by hand at onboarding, and each person sets their own password. A staff change is done
by hand in each cluster. The DBA password itself is used only by the automation: migrations,
code list loads and the deploy agent ([0005](0005-database-credentials-per-tenant.md)).

## When someone leaves

The tenant's admin, or we in a tenant we manage, drops the login. When a Gispo staff member
leaves, we drop their personal login in every cluster and remove their WireGuard peer and SSH
key, which reach every cluster ([0004](0004-api-sign-in.md)). The tenant secret
([0004](0004-api-sign-in.md)) does nothing without a login, so it is rotated only when an admin
leaves or a leak is suspected.

## Consequences

- A short guide for customer admins: create a user, grant roles, reset a password, drop a
  user, and why a user cannot be made an admin.
- `test/test_db.py` locks the behaviour in: `CREATE ROLE` fails for an admin without
  `SET ROLE arho_admin` and works with it; another admin can change and drop that user;
  `arho_admin` cannot be granted to a user an admin created; a staff login cannot write
  before `SET ROLE arho_dba` and can after.
- DBA logins outside the automation, which [0005](0005-database-credentials-per-tenant.md)
  alerts on, now mean misuse: people use their own logins.
- How user management moves on the existing AWS instances is decided with task 13 (#666,
  #735).
