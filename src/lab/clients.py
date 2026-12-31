"""Una función por motor. Todas esperan a que el motor responda y, si no está
encendido, dicen con qué comando se levanta."""

import os
import time


def _wait(connect, engine, command, timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return connect()
        except Exception as error:  # cada driver lanza sus propias excepciones
            if time.monotonic() > deadline or "resolve" in str(error) or "not known" in str(error):
                raise RuntimeError(f"{engine} no responde. ¿Está encendido? Corre `{command}`.") from error
            time.sleep(1)


def postgres(schema=None, **kwargs):
    """Conexión a PostgreSQL. Con `schema`, crea ese esquema vacío y lo deja como activo:
    así cada notebook trabaja en su propio espacio y se puede volver a correr."""
    import psycopg

    kwargs.setdefault("autocommit", True)
    conn = _wait(lambda: psycopg.connect(**kwargs), "PostgreSQL", "make up")
    if schema:
        # Con autocommit apagado hace falta el commit: si no, un rollback se llevaría el esquema
        conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        conn.execute(f'CREATE SCHEMA "{schema}"')
        conn.execute(f'SET search_path TO "{schema}"')
        if not conn.autocommit:
            conn.commit()
    return conn


def redis(**kwargs):
    import redis as driver

    def connect():
        client = driver.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True, **kwargs)
        client.ping()
        return client

    return _wait(connect, "Redis", "make up-redis")


def mongo(database=None):
    """Cliente de MongoDB o, con `database`, esa base recién vaciada."""
    from pymongo import MongoClient

    def connect():
        client = MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=2000)
        client.admin.command("ping")
        return client

    client = _wait(connect, "MongoDB", "make up-mongo")
    if database is None:
        return client
    client.drop_database(database)
    return client[database]


def cassandra(keyspace=None):
    """Sesión de Cassandra. Con `keyspace`, lo crea vacío y lo deja como activo."""
    import logging

    from cassandra.cluster import Cluster

    logging.getLogger("cassandra").setLevel(logging.ERROR)
    session = _wait(lambda: Cluster([os.environ["CASSANDRA_HOST"]]).connect(), "Cassandra", "make up-cassandra", 120)
    session.default_timeout = 60
    if keyspace:
        session.execute(f"DROP KEYSPACE IF EXISTS {keyspace}")
        session.execute(f"CREATE KEYSPACE {keyspace} WITH replication = "
                        "{'class': 'SimpleStrategy', 'replication_factor': 1}")
        session.set_keyspace(keyspace)
    return session


def neo4j():
    from neo4j import GraphDatabase

    def connect():
        driver = GraphDatabase.driver(
            os.environ["NEO4J_URL"], auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))
        driver.verify_connectivity()
        return driver

    return _wait(connect, "Neo4j", "make up-neo4j")


def s3(bucket=None):
    """Cliente S3 (RustFS). Con `bucket`, lo crea si no existe y lo vacía."""
    import boto3
    from botocore.config import Config

    def connect():
        client = boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT"],
                              region_name=os.environ["AWS_REGION"],
                              config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 1}))
        client.list_buckets()
        return client

    client = _wait(connect, "El almacenamiento S3", "make up-lake")
    if bucket:
        if bucket not in [b["Name"] for b in client.list_buckets()["Buckets"]]:
            client.create_bucket(Bucket=bucket)
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            for item in page.get("Contents", []):
                client.delete_object(Bucket=bucket, Key=item["Key"])
    return client


def delta_options():
    """Opciones para que deltalake lea y escriba en el S3 del laboratorio."""
    return {
        "AWS_ENDPOINT_URL": os.environ["S3_ENDPOINT"],
        "AWS_ACCESS_KEY_ID": os.environ["AWS_ACCESS_KEY_ID"],
        "AWS_SECRET_ACCESS_KEY": os.environ["AWS_SECRET_ACCESS_KEY"],
        "AWS_REGION": os.environ["AWS_REGION"],
        "AWS_ALLOW_HTTP": "true",
        "aws_conditional_put": "etag",
    }


def duckdb_s3():
    """Conexión de DuckDB en memoria que puede leer s3://… del laboratorio."""
    import duckdb

    conn = duckdb.connect()
    conn.execute("INSTALL httpfs; LOAD httpfs;")
    endpoint = os.environ["S3_ENDPOINT"].split("://")[1]
    conn.execute(f"""
        CREATE SECRET lab (TYPE s3, KEY_ID '{os.environ["AWS_ACCESS_KEY_ID"]}',
            SECRET '{os.environ["AWS_SECRET_ACCESS_KEY"]}', REGION '{os.environ["AWS_REGION"]}',
            ENDPOINT '{endpoint}', URL_STYLE 'path', USE_SSL false)
    """)
    return conn
