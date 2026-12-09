include ./.env

# Runs a management service once (ADR 0009). --build rebuilds the image when its
# requirements have changed.
MANAGE = docker compose -f docker-compose.dev.yml run --rm --build

dev-create-db:
	@echo "Creating Hame database..."
	$(MANAGE) db_manager setup_db

dev-migrate-db:
	@echo "Migrating Hame database..."
	$(MANAGE) db_manager migrate_db $(if $(version),--version $(version))

dev-users:
	docker compose -f docker-compose.dev.yml run --rm -e PGPASSWORD=postgres db psql -U postgres -h db -c "\
		CREATE ROLE admin LOGIN PASSWORD 'admin';\
		GRANT arho_admin TO admin;\
		CREATE ROLE rw_user LOGIN PASSWORD 'rw_user';\
		GRANT arho_read_write TO rw_user;\
		CREATE ROLE ro_user LOGIN PASSWORD 'ro_user';\
		GRANT arho_read_only TO ro_user;\
	"

dev-populate-test-data:
	@echo "Populating database with test data..."
	docker compose -f docker-compose.dev.yml run --rm db pg_restore -h db -d hame -U postgres --disable-triggers /opt/pg_backups/sample_data.dump

dev-koodistot:
	@echo "Loading Koodistot data..."
	$(MANAGE) koodistot_loader
	$(MANAGE) mml_loader

dev-setup-db: up dev-create-db dev-migrate-db dev-users dev-koodistot
	@echo "Development database is set up"

dev-ryhti-validate:
	@echo "Validating plan $(uuid) with Ryhti API..."
	curl -XPOST "http://localhost:8083/2015-03-31/functions/function/invocations" -d '{"action": "validate_plan", "plan_uuid": "$(uuid)"}'

dev-ryhti-finalize:
	@echo "Making plan $(uuid) final..."
	curl -XPOST "http://localhost:8083/2015-03-31/functions/function/invocations" -d '{"action": "finalize_plan", "plan_uuid": "$(uuid)"}'

dev-ryhti-export:
	@echo "Exporting plan $(uuid) to S3..."
	curl -XPOST "http://localhost:8083/2015-03-31/functions/function/invocations" -d '{"action": "get_plan", "plan_uuid": "$(uuid)"}'

dev-ryhti-import-wfs:
	@echo "Importing WFS plans for municipality $(mun)..."
	curl -XPOST "http://localhost:8083/2015-03-31/functions/function/invocations" -d '{"action": "import_wfs_plans", "data": {"municipality_code": "$(mun)"}}'

dev-ryhti-import-wfs-region:
	@echo "Importing WFS plans for region $(region)..."
	curl -XPOST "http://localhost:8083/2015-03-31/functions/function/invocations" -d '{"action": "import_wfs_plans", "data": {"region_code": "$(region)"}}'

pytest-fail:
	pytest --maxfail=1

up:
	docker compose -f docker-compose.dev.yml up -d

dev-debug-ryhti:
	@echo "Starting ryhti_client with debugpy on port 5679..."
	docker compose -f docker-compose.dev.yml -f docker-compose.debug.yml up -d --force-recreate ryhti_client

stop:
	docker compose -f docker-compose.dev.yml stop

down:
	docker compose -f docker-compose.dev.yml down -v

revision:
	DBA_USER=$(DBA_USER) \
	DBA_USER_PW=$(DBA_USER_PW) \
	DB_MAIN_NAME=$(DB_MAIN_NAME) \
	DB_INSTANCE_ADDRESS=$(DB_INSTANCE_ADDRESS) \
	DB_INSTANCE_PORT=$(DB_INSTANCE_PORT) \
	alembic revision --autogenerate -m "$(name)"

downgrade:
	DBA_USER=$(DBA_USER) \
	DBA_USER_PW=$(DBA_USER_PW) \
	DB_MAIN_NAME=$(DB_MAIN_NAME) \
	DB_INSTANCE_ADDRESS=$(DB_INSTANCE_ADDRESS) \
	DB_INSTANCE_PORT=$(DB_INSTANCE_PORT) \
	alembic downgrade -1

pip-compile:
	pip-compile requirements.in
	pip-compile requirements-dev.in
	pip-compile services/db_manager/requirements.in
	pip-compile services/koodistot_loader/requirements.in
	pip-compile services/mml_loader/requirements.in
	pip-compile lambdas/ryhti_client/requirements.in

pip-upgrade:
	pip-compile --upgrade requirements.in
	pip-compile --upgrade requirements-dev.in
	pip-compile --upgrade services/db_manager/requirements.in
	pip-compile --upgrade services/koodistot_loader/requirements.in
	pip-compile --upgrade services/mml_loader/requirements.in
	pip-compile --upgrade lambdas/ryhti_client/requirements.in
