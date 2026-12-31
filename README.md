# bases-de-datos-from-scratch

**La teoría de bases de datos paso a paso: del modelo relacional de Codd al lakehouse, con una base de datos hecha a mano en el camino.**

Son 23 notebooks en español que se leen en orden. Cada idea se explica, se hace a mano con pocas filas, se programa desde cero y después se mira en un motor real: PostgreSQL, Redis, MongoDB, Cassandra, Neo4j, DuckDB y Delta Lake. Todo corre en Docker y no hay que instalar nada más.

![Mapa del curso](docs/diagramas/png/01-mapa.png)

## Inicio rápido

Solo necesitas [Docker](https://docs.docker.com/get-docker/) y `make`.

```bash
cd bases-de-datos-from-scratch

make up         # laboratorio + PostgreSQL
make jupyter    # notebooks en http://localhost:8890
```

Los demás motores se encienden de a uno, cuando llegas a ellos. Cada comando apaga los que no hacen falta, para no cargar el computador:

| comando | qué enciende | para los notebooks |
|---|---|---|
| `make up` | laboratorio y PostgreSQL | 01 a 12, 17, 19 y 20 |
| `make up-redis` | + Redis | 13 |
| `make up-mongo` | + MongoDB | 14 |
| `make up-cassandra` | + Cassandra | 15 |
| `make up-neo4j` | + Neo4j | 16 |
| `make up-nosql` | + los cuatro anteriores juntos (unos 4 GB de RAM) | solo el 18 |
| `make up-lake` | + RustFS, almacenamiento compatible con S3 | 21 a 23 |

`make stop` pausa todo, `make down` borra los contenedores sin perder los datos y `make reset` empieza de cero. `make help` muestra el resto.

También puedes abrir la carpeta en VS Code con *Dev Containers*: usa el mismo contenedor.

## Respuestas cortas a las preguntas de fondo

**¿Qué hace que una base de datos sea relacional?** Que los datos se vean como **relaciones** (en la práctica, tablas), que tenga reglas de **integridad** (claves primarias y foráneas) y que se consulte con operaciones que reciben relaciones y devuelven relaciones. Lo propuso Edgar F. Codd en 1970.

**¿Y el «teorema de Codd»?** Con su nombre circulan tres cosas distintas, y es fácil confundirlas:

| | año | qué dice |
|---|---|---|
| El **modelo relacional** | 1970 | Qué es una base relacional: estructura, integridad y manipulación. |
| El **teorema de Codd** | 1972 | El álgebra relacional y el cálculo relacional (en su versión segura) expresan exactamente las mismas consultas. Por eso puedes decir *qué* quieres y la base decide *cómo* buscarlo. |
| Las **12 reglas de Codd** | 1985 | Una lista, que va de la 0 a la 12, para juzgar si un producto que se vende como relacional de verdad lo es. |

Lo que *define* a una base relacional es el modelo; las reglas sirven para calificarla. El notebook 02 las prueba una por una contra PostgreSQL, y el 11 contra la base hecha a mano.

**¿SQL y relacional son lo mismo?** No. Relacional es el modelo; SQL es un lenguaje que lo sigue en buena parte, pero no del todo (permite filas repetidas y NULL, por ejemplo). Y «NoSQL» tampoco quiere decir «sin SQL»: Cassandra tiene un lenguaje muy parecido.

**¿OLTP, OLAP, warehouse, lake, lakehouse?** Las dos primeras son **formas de usar** una base; las otras tres, **formas de organizar** los datos para analizarlos:

| | qué es | ejemplo en la librería |
|---|---|---|
| **OLTP** | Muchas operaciones pequeñas, con transacciones | Registrar una venta y descontar el inventario |
| **OLAP** | Pocas consultas que recorren muchísimas filas | Ventas por categoría y ciudad en dos años |
| **Data warehouse** | Datos de varias fuentes, limpios y modelados para analizar | La estrella: hechos de venta y sus dimensiones |
| **Data lake** | Archivos de cualquier tipo en almacenamiento barato | Parquet, CSV y JSON en S3 |
| **Lakehouse** | Un lake con transacciones, esquema y versiones | Las mismas carpetas, con un log que pone orden |

![Warehouse, lake y lakehouse](docs/diagramas/png/09-warehouse-lake-lakehouse.png)

## Los notebooks

### Introducción

| | notebook | qué se ve | se enciende con |
|---|---|---|---|
| 01 | [¿Qué es una base de datos?](notebooks/00-introduccion/01-que-es-una-base-de-datos.ipynb) | Cuatro fallas de guardar en archivos sueltos, provocadas a propósito, y qué hace un motor para evitarlas | `make up` |

### 1. El modelo relacional

| | notebook | qué se ve | se enciende con |
|---|---|---|---|
| 02 | [El modelo relacional y Codd](notebooks/01-modelo-relacional/02-modelo-relacional-y-codd.ipynb) | Qué define a una base relacional, qué dice de verdad el teorema de Codd y las 12 reglas probadas en PostgreSQL | `make up` |
| 03 | [Álgebra relacional desde cero](notebooks/01-modelo-relacional/03-algebra-relacional-desde-cero.ipynb) | Selección, proyección, join y división hechos en Python; álgebra y cálculo dicen lo mismo | `make up` |
| 04 | [SQL, de la teoría a la práctica](notebooks/01-modelo-relacional/04-sql-de-la-teoria-a-la-practica.ipynb) | Dónde SQL se aparta de Codd, NULL, joins, ventanas, vistas e inyección SQL | `make up` |
| 05 | [Normalización](notebooks/01-modelo-relacional/05-normalizacion.ipynb) | Dependencias funcionales, de 1FN a BCNF, y los algoritmos que diseñan las tablas | `make up` |
| 06 | [Transacciones y ACID](notebooks/01-modelo-relacional/06-transacciones-y-acid.ipynb) | Anomalías de concurrencia con dos conexiones reales, niveles de aislamiento, bloqueos y MVCC | `make up` |
| 07 | [Índices y el planificador](notebooks/01-modelo-relacional/07-indices-y-el-planificador.ipynb) | Contar páginas, leer un `EXPLAIN` y entender por qué a veces se ignora el índice | `make up` |

### 2. Tu propia base de datos

| | notebook | qué se ve | se enciende con |
|---|---|---|---|
| 08 | [Páginas y registros](notebooks/02-tu-propia-base-de-datos/08-paginas-y-registros.ipynb) | De una fila a sus bytes: página ranurada, archivo heap y caché | `make up` |
| 09 | [Índice B+](notebooks/02-tu-propia-base-de-datos/09-indice-b-mas.ipynb) | Insertar, dividir nodos y buscar por rango, dibujado paso a paso | `make up` |
| 10 | [Transacciones y recuperación](notebooks/02-tu-propia-base-de-datos/10-transacciones-y-recuperacion.ipynb) | El log que se escribe antes que los datos, probado cortando la luz en cada punto | `make up` |
| 11 | [De SQL al resultado](notebooks/02-tu-propia-base-de-datos/11-de-sql-al-resultado.ipynb) | Tokenizador, parser, optimizador e iteradores; minidb contra PostgreSQL | `make up` |

### 3. NoSQL

| | notebook | qué se ve | se enciende con |
|---|---|---|---|
| 12 | [Por qué apareció NoSQL](notebooks/03-nosql/12-por-que-nosql-cap-y-consistencia.ipynb) | Repartir datos, hashing consistente, CAP, cuórums y consistencia eventual | `make up` |
| 13 | [Clave-valor: Redis](notebooks/03-nosql/13-clave-valor-redis.ipynb) | Un almacén hecho a mano, y después carrito, ranking, caché y contadores | `make up-redis` |
| 14 | [Documentos: MongoDB](notebooks/03-nosql/14-documentos-mongodb.ipynb) | Embeber o referenciar, índices, *pipeline*, validación y JSONB | `make up-mongo` |
| 15 | [Columnas anchas: Cassandra](notebooks/03-nosql/15-columnas-anchas-cassandra.ipynb) | Un árbol LSM desde cero y tablas diseñadas a partir de las consultas | `make up-cassandra` |
| 16 | [Grafos: Neo4j](notebooks/03-nosql/16-grafos-neo4j.ipynb) | Recomendaciones y caminos cortos, comparados con los mismos en SQL | `make up-neo4j` |
| 17 | [Búsqueda, vectores y series de tiempo](notebooks/03-nosql/17-busqueda-vectores-y-series-de-tiempo.ipynb) | BM25, índices vectoriales aproximados y compresión Gorilla, hechos a mano | `make up` |
| 18 | [SQL y NoSQL frente a frente](notebooks/03-nosql/18-sql-vs-nosql.ipynb) | El mismo caso resuelto en cinco motores, y cómo decidir | `make up-nosql` |

### 4. Analítica

| | notebook | qué se ve | se enciende con |
|---|---|---|---|
| 19 | [OLTP y OLAP](notebooks/04-analitica/19-oltp-vs-olap.ipynb) | Guardar por filas o por columnas; PostgreSQL contra DuckDB; el cubo | `make up` |
| 20 | [Data warehouse](notebooks/04-analitica/20-data-warehouse.ipynb) | Esquema en estrella, historia de las dimensiones y cargas que se pueden repetir | `make up` |
| 21 | [Data lake](notebooks/04-analitica/21-data-lake.ipynb) | Parquet por dentro, particiones, bronce, plata y oro, y lo que se rompe | `make up-lake` |
| 22 | [Lakehouse](notebooks/04-analitica/22-lakehouse.ipynb) | Un formato de tabla hecho a mano y después Delta Lake | `make up-lake` |
| 23 | [De la venta al tablero](notebooks/04-analitica/23-de-la-venta-al-tablero.ipynb) | Todo junto: del log de PostgreSQL a un tablero que cuadra con la fuente | `make up-lake` |

Todos usan los mismos datos: la **Librería Macondo**, una librería en línea inventada con clientes, libros, autores, pedidos y navegación web. Son sintéticos y siempre salen iguales. Usar un solo ejemplo deja comparar: el mismo pedido se guarda en tablas, en un documento, en una partición, en un grafo y en una tabla de hechos.

## minidb: la base de datos hecha a mano

En la segunda parte se construye una base relacional que funciona de verdad y guarda en disco, solo con la biblioteca estándar de Python.

![minidb por capas](docs/diagramas/png/02-capas-minidb.png)

Tiene tablas con claves primarias y foráneas, índices B+, transacciones que sobreviven a un corte de luz, un optimizador y una consola:

```text
$ make minidb
minidb> SELECT c.city, COUNT(*) AS n FROM orders o JOIN customers c ON c.customer_id = o.customer_id
   ...> GROUP BY c.city ORDER BY n DESC LIMIT 3;
city     | n
---------+-----
Bogotá   | 1433
Medellín | 1080
Cali     | 912
(3 filas)
```

Son unas 3 300 líneas de Python pensadas para leerse, y las pruebas la cortan en cada paso de la escritura para comprobar que no pierde lo confirmado. Es para aprender, no para producción: atiende una conexión a la vez, no tiene usuarios ni permisos y ejecuta en Python puro.

## El laboratorio

![El laboratorio en Docker](docs/diagramas/png/11-laboratorio-docker.png)

Cada motor tiene su consola: `make psql`, `make redis`, `make mongo`, `make cassandra` y `make neo4j`. Con `make seed` cargas la librería completa en PostgreSQL para explorarla por tu cuenta.

Las claves de `.envs/` son de laboratorio. Los puertos solo escuchan en tu computador y no son los habituales, para no chocar con otra base que ya tengas corriendo:

| motor | desde tu computador | usuario / clave |
|---|---|---|
| PostgreSQL 18 | `localhost:5450`, base `libreria` | `lab` / `lab` |
| Redis 8 | `localhost:6390` | sin clave |
| MongoDB 9 | `localhost:27020` (con `directConnection=true`) | sin clave |
| Cassandra 5 | `localhost:9043` | sin clave |
| Neo4j 2026 | http://localhost:7475 (Bolt en `7688`) | `neo4j` / `libreria-lab` |
| RustFS (S3) | `localhost:9100`, consola en http://localhost:9101 | `lab` / `libreria-lab` |

DuckDB, Delta Lake y minidb no tienen servidor: corren dentro del contenedor `lab`.

El almacenamiento S3 es RustFS y no MinIO, que es el que aparece en casi todos los tutoriales: el repositorio de MinIO se archivó en 2026 y ya no publica imágenes.

## Estructura

```text
.docker/          Dockerfile y docker-compose.yml
.envs/            variables de cada contenedor
notebooks/        los 23 notebooks, en cinco carpetas
src/minidb/       la base de datos hecha a mano
src/lab/          conexiones, datos de la librería y formato de salida
scripts/          cargar los datos y ejecutar todos los notebooks
tests/            pruebas de minidb y de los datos
docs/diagramas/   diagramas en draw.io, el script que los genera y los PNG
```

## Comprobar que todo funciona

```bash
make test            # pruebas de minidb y de los datos
make check           # ejecuta los 23 notebooks, encendiendo un motor a la vez
make check NB=07     # ejecuta solo uno, con lo que ya esté encendido
```

Los notebooks ya vienen ejecutados, así que se pueden leer en GitHub sin levantar nada. Los tiempos que muestran son de un Mac con chip M4 Pro; en tu equipo cambian, pero las conclusiones no dependen de ellos.
