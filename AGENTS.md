# ARHO

Monorepo of ARHO, a land use planning system for the Finnish Ryhti data model.

- `plugin/`: the QGIS plugin `arho_feature_template`. Read `plugin/AGENTS.md` before work there.
- `backend/`: the PostGIS database, the management services, the API and the Terraform.
  Read `backend/AGENTS.md` before work there.
- `web/`: the website with the user manual of the plugin, built with Zensical. Read
  `web/AGENTS.md` before work there.
- `docs/`: documents about all parts. `docs/development.md` has the setup for
  Windows, macOS and Ubuntu.

Each part is its own project with its own `pyproject.toml` and virtual environment.
Run the commands of a part from its folder.

## Contracts between the parts

- Tables: the plugin edits the database through QGIS layers. `backend/database/models.py`
  and `backend/database/codes.py` define the tables that the plugin layers and
  `plugin/qgisprojekti.qgz` read and write.
- API: the plugin calls the API (`POST /v0/ryhti`), or the `ryhti_client` Lambda through
  AWS API Gateway on AWS. `backend/services/ryhti_client/app.py` is the server side,
  `plugin/arho_feature_template/core/lambda_client.py` and `lambda_service.py` the client
  side, and `backend/docs/ryhti-client-jobs.md` the API.
- User manual: `USER_MANUAL_URL` in `plugin/arho_feature_template/plugin.py` opens the
  `manual/` section of the website in `web/`.

Change both sides of a contract in the same pull request.

## Code

- Before writing a feature, look up how its libraries and frameworks document doing it
  (their guides, API references and examples) and use that pattern. Write custom code only
  when the library has no documented way or its way doesn't fit, and then say why in a
  comment and in the pull request.
- Treat lint rules as conventions too: fix the code a rule points at. Silence a rule only
  when it truly doesn't fit, with the real reason in the `noqa` comment.

## Checks

- `pre-commit run --all-files` from the repository root. One config serves all parts;
  each ruff and mypy hook filters on `^plugin/`, `^backend/` or `^web/`.
- A CI workflow in `.github/workflows/` that serves one part has a `plugin-`, `backend-`
  or `web-` prefix and a `paths:` filter. Add a path there when a workflow starts to
  depend on it.
- Text files use LF line endings on every platform (`.gitattributes`).

## Git

- Keep commit messages brief: a subject line, and body lines only for what the diff
  does not show.
- Start the subject with the part the commit changes: `plugin: `, `backend: `, `web: `,
  or `repo: ` for the shared root files (`AGENTS.md`, `.github/`, `docs/`). A workflow
  that serves one part takes that part's prefix. Split a change to several parts into one
  commit per part.
- A commit that changes only documentation, meaning Markdown files such as ADRs, READMEs,
  `AGENTS.md` and `docs/`, adds `Docs: ` after the part prefix:
  `backend: Docs: The API service, ADR 0010`.
- End every commit message and pull request description with the line
  `Assisted-by: Claude Code`. It replaces the `Co-Authored-By` trailer and the session
  link: those stay out.
- Name the branch `feature/<name>`, `fix/<name>` or `chore/<name>`. The prefix gives the
  pull request its required changelog label (README, "Pull request labels"); a branch
  without one needs the label by hand.
- `main` requires a linear history, so a pull request merges by rebase or squash, never
  with a merge commit. Rebase when the history of the commits matters.
