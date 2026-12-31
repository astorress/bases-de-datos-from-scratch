# ──────────────────────────────────────────────────────────────────
# bases-de-datos-from-scratch — atajos. Solo necesitas Docker y make.
#
#   make up          # laboratorio + PostgreSQL
#   make jupyter     # notebooks en http://localhost:8890
#   make up-redis    # + un solo motor; apaga los otros (up-mongo, up-cassandra, up-neo4j, up-lake)
#   make up-nosql    # los cuatro motores NoSQL juntos: solo para el notebook 18
#   make stop        # apaga todo
# ──────────────────────────────────────────────────────────────────
COMPOSE = docker compose -f .docker/docker-compose.yml
LAB     = $(COMPOSE) exec lab

# Motores que se encienden solo cuando hacen falta
OPTIONAL = redis mongo cassandra neo4j rustfs

.PHONY: help up up-redis up-mongo up-cassandra up-neo4j up-lake up-nosql stop down reset ps jupyter shell seed psql redis mongo cassandra neo4j minidb check test

help: ## Muestra esta ayuda
	@grep -E '^[a-z0-9 -]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-42s %s\n", $$1, $$2}'

up: ## Laboratorio + PostgreSQL (apaga los demás motores)
	@$(COMPOSE) stop $(OPTIONAL)
	$(COMPOSE) up -d --build --wait lab postgres

up-redis up-mongo up-cassandra up-neo4j: up-%: ## Laboratorio + PostgreSQL + ese motor (apaga los demás)
	@$(COMPOSE) stop $(filter-out $*,$(OPTIONAL))
	$(COMPOSE) up -d --build --wait lab postgres $*

up-lake: ## Laboratorio + PostgreSQL + almacenamiento S3 (apaga los demás)
	@$(COMPOSE) stop $(filter-out rustfs,$(OPTIONAL))
	$(COMPOSE) up -d --build --wait lab postgres rustfs

up-nosql: ## Los cuatro motores NoSQL a la vez (unos 4 GB de RAM; solo el notebook 18)
	@$(COMPOSE) stop rustfs
	$(COMPOSE) --profile nosql up -d --build --wait

stop: ## Pausa los contenedores sin borrar nada
	$(COMPOSE) --profile nosql --profile lake stop

down: ## Borra los contenedores; los datos quedan en los volúmenes
	$(COMPOSE) --profile nosql --profile lake down

reset: ## Borra contenedores Y datos: vuelve a empezar de cero
	$(COMPOSE) --profile nosql --profile lake down -v

ps: ## Qué está corriendo
	$(COMPOSE) --profile nosql --profile lake ps

jupyter: ## JupyterLab en http://localhost:8890
	$(LAB) jupyter lab --ip 0.0.0.0 --port 8890 --no-browser --notebook-dir /app --IdentityProvider.token=''

shell: ## Terminal dentro del laboratorio
	$(LAB) bash

seed: ## Carga la librería en PostgreSQL (esquema public) para explorarla con psql
	$(LAB) python scripts/seed.py

psql: ## Consola SQL de PostgreSQL
	$(LAB) psql

redis: ## Consola de Redis
	$(COMPOSE) exec redis redis-cli

mongo: ## Consola de MongoDB
	$(COMPOSE) exec mongo mongosh

cassandra: ## Consola CQL de Cassandra
	$(COMPOSE) exec cassandra cqlsh

neo4j: ## Consola Cypher de Neo4j
	$(COMPOSE) exec neo4j cypher-shell -u neo4j -p libreria-lab

minidb: ## La consola SQL de la base de datos hecha a mano, con la librería cargada
	@$(LAB) python scripts/seed_minidb.py data/minidb/libreria
	$(LAB) python -m minidb data/minidb/libreria

check: ## Ejecuta los 23 notebooks, encendiendo un motor a la vez: make check [NB=07]
ifdef NB
	$(LAB) python scripts/run_notebooks.py $(NB)
else
	$(MAKE) up           && $(LAB) python scripts/run_notebooks.py 0 10 11 12 17 19 20
	$(MAKE) up-redis     && $(LAB) python scripts/run_notebooks.py 13
	$(MAKE) up-mongo     && $(LAB) python scripts/run_notebooks.py 14
	$(MAKE) up-cassandra && $(LAB) python scripts/run_notebooks.py 15
	$(MAKE) up-neo4j     && $(LAB) python scripts/run_notebooks.py 16
	$(MAKE) up-nosql     && $(LAB) python scripts/run_notebooks.py 18
	$(MAKE) up-lake      && $(LAB) python scripts/run_notebooks.py 21 22 23
	$(MAKE) stop
endif

test: ## Pruebas de minidb y de los datos
	$(LAB) python -m pytest -q
