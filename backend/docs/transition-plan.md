# Move ARHO to a shared platform on UpCloud

Date: 2026-11-04. The tasks became GitHub issues on 2026-11-12 (see Tasks).

## Goal

ARHO backend leaves AWS and runs on one shared platform per environment on UpCloud. All
customers share the application services and one X-Road security server. Each customer has its
own PostgreSQL cluster. The same container images can also run in a customer's own data center
or on another cloud.

## Decisions

1. **Cloud.** UpCloud, in a Finnish data center. Two platforms, test and production, in one
   UpCloud account.
2. **AWS is retired.** `main` drops the Lambda code. An `aws` branch takes hotfixes for the AWS
   instances until they have moved. Some AWS instances move (test data only), the rest are
   deleted. No production data moves.
3. **Application.** Plain containers, run with Docker Compose on UpCloud Cloud Servers with
   Ubuntu 26.04 LTS: an API container and management containers. The API container answers
   every request directly and runs it as a background job in its own process pool only when
   the client asks for one; there is no separate job worker ([ADR 0006](adr/0006-jobs-in-the-api-container.md)).
   The management containers run migrations and code list loads from the command line only,
   with no API ([ADR 0005](adr/0005-database-credentials-per-tenant.md)). No Kubernetes.
   Images are public in GitHub Container Registry, built and signed by GitHub Actions, and
   deployed by an agent on each server that pulls signed releases; Ansible installs and
   configures the servers ([ADR 0007](adr/0007-deploy-process.md)).
4. **Database.** One UpCloud Managed PostgreSQL cluster per customer, in test and in
   production. Roles are cluster-wide, so a shared cluster would show every customer's user
   names to every login. A cluster per customer avoids that and needs no role prefixes or
   neutral names. A single shared test database for all customers was considered and
   rejected: every customer would see and edit the others' test plans, it saves little per
   customer, and the X-Road work stays the same, because DVV requires each
   customer's own FI-TEST subsystem before FI anyway.
5. **Tenants.** A tenant registry, a sops-encrypted file in arho-deploy, holds one entry per
   customer: cluster settings and address, tenant secrets, and, only for customers that use
   X-Road, the X-Road client id, SYKE clientId and secret, and a TLS client certificate if
   X-Road needs one. Terraform creates one cluster per entry. It holds no database
   credentials; those are in a separate file that only the management containers and the
   operator use ([ADR 0003](adr/0003-tenant-registry.md)). Each request carries the `tenant_id`, the
   tenant secret and the user's own database login; the API checks the tenant secret first,
   then logs in to the tenant's cluster as the user, and runs the whole action as that user
   ([ADR 0004](adr/0004-api-sign-in.md),
   [ADR 0005](adr/0005-database-credentials-per-tenant.md)).
6. **X-Road.** One shared security server per environment. Whether it is a host install on a
   Cloud Server or a container, and on which OS, is still open. We are the intermediary; each
   customer is its own member with its own subsystem and signing certificate. FI-TEST first, FI when the first customer goes live.
7. **Access.** Chosen per customer with its IT department. We build the IP allow list and a
   WireGuard relay first. Site-to-site VPN (UpCloud VPN Gateway) is an option once a
   customer's preference is known. An SSH tunnel is a further option, at least for our own
   staff. Staff reach every tenant's cluster, through WireGuard or an SSH tunnel, for admin
   and support work ([ADR 0008](adr/0008-who-adds-database-users.md)). A customer's access
   reaches only its own cluster and the API ([ADR 0004](adr/0004-api-sign-in.md)).
8. **Secrets.** sops-encrypted files in arho-deploy, placed on the servers as Docker Compose
   secrets (files, not environment variables). A later move to OpenBao stays possible.
9. **Monitoring.** Prometheus, Alertmanager, Loki and Grafana on a separate small UpCloud
   server, so alerts still work when the platform server is down. Logs stay in Finland. It
   comes once the test platform works, before the AWS instances move and before production;
   the test platform starts without it.
10. **Backups.** UpCloud daily backups plus a nightly `pg_dump` per customer to Object
    Storage. One restore test before the first move.
11. **Monorepo.** The plugin repository (arho-qgis-plugin) is merged into this one early:
    before the API changes and before the `aws` branch is cut.
12. **Data center and other clouds.** The design stays portable (no UpCloud-only code). The
    data center kit is built only when a customer orders it.

## Tasks

The tasks live in GitHub, in the milestone
[UpCloud shared platform](https://github.com/GispoCoding/arho/milestone/2), all with
the label `Upcloud infra`. Each task is an issue of type Epic, and each of its steps is a
sub-issue of type Task. The issues hold the steps, the "Done when" conditions and the
dependencies (GitHub "blocked by" links), so change them there, not here.

Tasks 01 to 05 can start now and run in parallel. Task 01 takes calendar time, not code,
so it starts first. Its DVV application needs the X-Road server's outbound IP address, the
NAT gateway address that task 02 creates, so do that part of 02 first. The longest chain
is 05, 06, 07, 09, 08, then 13 and 14. Task 08 starts once the API reads the sign-in
(#709), but ends only on the test platform (09). Task 07 ends with the plugin's sign-in
(#714), because the API's own login goes in the same pull request (#766). Task 14 does not
wait for 13: there is no production on AWS, and production customers start on UpCloud
directly. Its X-Road part starts early, because the DVV process for FI is slow. The AWS
instances keep running until the test platform works; task 13 moves them and destroys
every AWS deployment.

| Task | Issue | Blocked by | Starts |
|---|---|---|---|
| 01 DVV and SYKE set-up | [#654](https://github.com/GispoCoding/arho/issues/654) | 02 (the NAT gateway address only) | now |
| 02 UpCloud foundation | [#655](https://github.com/GispoCoding/arho/issues/655) | none | now |
| 03 Database spike on UpCloud | [#656](https://github.com/GispoCoding/arho/issues/656) | 02 (account only) | now |
| 04 Design records | [#657](https://github.com/GispoCoding/arho/issues/657) | none | now |
| 05 Merge the plugin repository | [#658](https://github.com/GispoCoding/arho/issues/658) | none | now |
| 06 Portable application | [#659](https://github.com/GispoCoding/arho/issues/659) | 04, 05 | after 05 |
| 07 Tenant-aware application | [#660](https://github.com/GispoCoding/arho/issues/660) | 04, 06 | after 06 |
| 08 Plugin sign-in and API address | [#661](https://github.com/GispoCoding/arho/issues/661) | 04, 05, 07 (#709 only), 09 | after #709 |
| 09 Test platform on UpCloud | [#662](https://github.com/GispoCoding/arho/issues/662) | 02, 03, 06, 07 | after 07 |
| 10 Access: WireGuard and IP allow lists | [#663](https://github.com/GispoCoding/arho/issues/663) | 02, 09 | with 09 |
| 11 Monitoring and alerts | [#664](https://github.com/GispoCoding/arho/issues/664) | 09 | after 09 works |
| 12 X-Road FI-TEST server | [#665](https://github.com/GispoCoding/arho/issues/665) | 01, 02, 10 | when DVV allows |
| 13 Move the AWS instances, retire AWS | [#666](https://github.com/GispoCoding/arho/issues/666) | 08, 09, 10, 11 | after 09 to 11 |
| 14 Production platform | [#667](https://github.com/GispoCoding/arho/issues/667) | 08, 09, 10, 11; 01 and 12 for the FI applications | gateway now, platform after 09 to 11 |
| 15 Site-to-site VPN for a customer | [#668](https://github.com/GispoCoding/arho/issues/668) | 10 | on request |
| 16 Data center and other cloud kit | [#669](https://github.com/GispoCoding/arho/issues/669) | 09 | on order |

## Open questions

| Question | Who answers |
|---|---|
| Are we already a Data Exchange Layer member? Are the customers? | Us, DVV's member list |
| How long do the intermediary steps take in FI-TEST and FI? | DVV |
| Does a subsystem on a service provider's server need anything extra in the Ryhti permit? | SYKE |
| Can a software vendor get its own Ryhti test permit and credentials? Does the test API check the permit's area? | SYKE |
| Must an intermediary's customers register in FI-TEST before FI, with no exception? | DVV |
| May FI-TEST hold real plan data, including personal data? DVV describes it as fictional data. | DVV, SYKE |
| Does UpCloud Managed PostgreSQL allow `CREATE ROLE` and the grants we need? | Task 03 |
| Does Terraform state locking work in UpCloud Object Storage? | Task 02 |
| Can many VPN gateways connect to one platform network, one per customer? | UpCloud |
| Who adds database users: us or the customer's admin? | Task 04 |
| Can a QGIS user reach another tenant's cluster directly, without the API and its tenant secret? ([ADR 0004](adr/0004-api-sign-in.md)) | Task 04 (#695), task 03 |
| Do stored QGIS projects hold the database host name? | One project check |
| What do the platforms cost per month, with a cluster per customer? | Us, from UpCloud prices |
| Does the X-Road security server run as a host install or a container, and on which OS? | Task 12 (#665) |

## Risks

| Risk | How we handle it |
|---|---|
| The DVV process is slow | Start task 01 now. Stopgap: a server for the first customer alone. |
| UpCloud Managed PostgreSQL lacks a right we need | Task 03 tests it before the code work depends on it. |
| A tenant routing mistake shows one customer's data to another | A cluster and credentials per customer; tests with two tenants in task 07. |
| The shared platform server fails | Every customer loses the API at once. Alerts, backups, and a second server behind a load balancer if needed. |
| A user's own VPN collides with our WireGuard | Access is chosen per customer; IP allow list and site-to-site need no client. |
| The AWS instances need a fix during the move | Hotfixes from the `aws` branch. |

## Sources

- UpCloud VPN Gateway prices: UpCloud pricing page, read 2026-11-04.
- UpCloud Managed PostgreSQL pricing: https://upcloud.com/docs/products/managed-postgresql/pricing/
