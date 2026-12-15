include ./.env

# Runs a management service once (ADR 0009). --build rebuilds the image when its
# requirements have changed.
MANAGE = docker compose -f docker-compose.dev.yml run --rm --build

# Writes the secret files from .env (ADR 0009, "Secrets"). The targets that start
# containers run it first.
dev-secrets:
	python dev_secrets.py

dev-create-db: dev-secrets
	@echo "Creating Hame database..."
	$(MANAGE) db_manager setup_db

dev-migrate-db: dev-secrets
	@echo "Migrating Hame database..."
	$(MANAGE) db_manager migrate_db $(if $(version),--version $(version))

# Runs in the database container that make up started, through its local socket.
dev-users:
	docker compose -f docker-compose.dev.yml exec db psql -U postgres -c "\
		CREATE ROLE admin LOGIN PASSWORD 'admin';\
		GRANT arho_admin TO admin;\
		CREATE ROLE rw_user LOGIN PASSWORD 'rw_user';\
		GRANT arho_read_write TO rw_user;\
		CREATE ROLE ro_user LOGIN PASSWORD 'ro_user';\
		GRANT arho_read_only TO ro_user;\
	"

# TODO: Update sample data. Currently sample data is out of date and does not work.
# dev-populate-test-data:
# 	@echo "Populating database with test data..."
# 	docker compose -f docker-compose.dev.yml run --rm db pg_restore -h db -d hame -U postgres --disable-triggers /opt/pg_backups/sample_data.dump

dev-koodistot: dev-secrets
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

up: dev-secrets
	docker compose -f docker-compose.dev.yml up -d

dev-debug-ryhti: dev-secrets
	@echo "Starting ryhti_client with debugpy on port 5679..."
	docker compose -f docker-compose.dev.yml -f docker-compose.debug.yml up -d --force-recreate ryhti_client

stop:
	docker compose -f docker-compose.dev.yml stop

down:
	docker compose -f docker-compose.dev.yml down -v

revision: dev-secrets
	SECRETS_DIR=$(SECRETS_DIR) \
	TENANT_ID=$(TENANT_ID) \
	DB_MAIN_NAME=$(DB_MAIN_NAME) \
	DB_INSTANCE_ADDRESS=$(DB_INSTANCE_ADDRESS) \
	DB_INSTANCE_PORT=$(DB_INSTANCE_PORT) \
	alembic revision --autogenerate -m "$(name)"

downgrade: dev-secrets
	SECRETS_DIR=$(SECRETS_DIR) \
	TENANT_ID=$(TENANT_ID) \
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
	pip-compile services/ryhti_client/requirements.in

pip-upgrade:
	pip-compile --upgrade requirements.in
	pip-compile --upgrade requirements-dev.in
	pip-compile --upgrade services/db_manager/requirements.in
	pip-compile --upgrade services/koodistot_loader/requirements.in
	pip-compile --upgrade services/mml_loader/requirements.in
	pip-compile --upgrade services/ryhti_client/requirements.in
