"""Genera docs/diagramas/bases-de-datos.drawio (una página por diagrama).

    python docs/diagramas/build_drawio.py            # escribe el .drawio
    python docs/diagramas/build_drawio.py --export   # y exporta cada página a png/ (app de draw.io en macOS)

También se puede editar el .drawio a mano; el script existe para que las cajas
queden alineadas y se pueda regenerar todo.
"""

import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

HERE = Path(__file__).parent
OUT = HERE / "bases-de-datos.drawio"
DRAWIO = "/Applications/draw.io.app/Contents/MacOS/draw.io"

# Un color por familia, el mismo en todas las páginas
C = {
    "rel": ("#dae8fc", "#6c8ebf"),     # relacional
    "own": ("#ffe6cc", "#d79b00"),     # minidb, hecha a mano
    "nosql": ("#d5e8d4", "#82b366"),   # NoSQL
    "ana": ("#e1d5e7", "#9673a6"),     # analítica
    "out": ("#fff2cc", "#d6b656"),     # resultados
    "gray": ("#f5f5f5", "#666666"),
    "red": ("#f8cecc", "#b85450"),
    "white": ("#ffffff", "#999999"),
}
L = "align=left;spacingLeft=12;"


class Page:
    def __init__(self, name, w=1600, h=1000):
        self.name, self.w, self.h = name, w, h
        self.cells = []
        self.n = 2

    def _id(self):
        self.n += 1
        return f"c{self.n}"

    def box(self, x, y, w, h, label, kind="white", rounded=True, extra="", font=13, bold=False):
        fill, stroke = C[kind]
        style = (f"rounded={1 if rounded else 0};whiteSpace=wrap;html=1;fillColor={fill};"
                 f"strokeColor={stroke};fontSize={font};absoluteArcSize=1;arcSize=14;{'fontStyle=1;' if bold else ''}{extra}")
        cid = self._id()
        self.cells.append(("v", cid, label, style, (x, y, w, h)))
        return cid

    def group(self, x, y, w, h, label, kind="gray", dashed=True, font=14):
        fill, stroke = C[kind]
        style = (f"rounded=1;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};"
                 f"{'dashed=1;' if dashed else ''}verticalAlign=top;align=left;spacingLeft=10;"
                 f"spacingTop=4;fontStyle=1;fontSize={font};absoluteArcSize=1;arcSize=20;")
        cid = self._id()
        self.cells.append(("v", cid, label, style, (x, y, w, h)))
        return cid

    def text(self, x, y, w, h, label, font=12, align="left", extra=""):
        style = (f"text;html=1;whiteSpace=wrap;align={align};verticalAlign=middle;fontSize={font};"
                 f"{extra}")
        cid = self._id()
        self.cells.append(("v", cid, label, style, (x, y, w, h)))
        return cid

    def circle(self, x, y, d, label, kind="white", font=16):
        fill, stroke = C[kind]
        style = (f"ellipse;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};"
                 f"fontSize={font};fontStyle=1;")
        cid = self._id()
        self.cells.append(("v", cid, label, style, (x, y, d, d)))
        return cid

    def edge(self, a, b, label="", dashed=False, extra="", exit=None, entry=None, points=()):
        style = ("edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;endFill=1;"
                 f"strokeWidth=1.5;fontSize=11;{'dashed=1;' if dashed else ''}{extra}")
        if exit:
            style += f"exitX={exit[0]};exitY={exit[1]};exitDx=0;exitDy=0;"
        if entry:
            style += f"entryX={entry[0]};entryY={entry[1]};entryDx=0;entryDy=0;"
        cid = self._id()
        self.cells.append(("e", cid, label, style, (a, b, points)))
        return cid

    def xml(self, idx):
        rows = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']
        for kind, cid, label, style, geo in self.cells:
            if kind == "v":
                x, y, w, h = geo
                rows.append(
                    f'<mxCell id="{cid}" value={quoteattr(label)} style={quoteattr(style)} '
                    f'vertex="1" parent="1"><mxGeometry x="{x}" y="{y}" width="{w}" '
                    f'height="{h}" as="geometry"/></mxCell>')
            else:
                a, b, points = geo
                pts = ""
                if points:
                    pts = "<Array as=\"points\">" + "".join(
                        f'<mxPoint x="{px}" y="{py}"/>' for px, py in points) + "</Array>"
                rows.append(
                    f'<mxCell id="{cid}" value={quoteattr(label)} style={quoteattr(style)} '
                    f'edge="1" parent="1" source="{a}" target="{b}"><mxGeometry relative="1" '
                    f'as="geometry">{pts}</mxGeometry></mxCell>')
        body = "".join(rows)
        return (f'<diagram id="p{idx}" name={quoteattr(self.name)}><mxGraphModel dx="1400" dy="900" '
                f'grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" '
                f'page="1" pageScale="1" pageWidth="{self.w}" pageHeight="{self.h}" math="0" '
                f'shadow="0"><root>{body}</root></mxGraphModel></diagram>')


def title(p, text, sub):
    p.text(40, 20, p.w - 80, 40, f"<b>{text}</b>", font=24)
    p.text(40, 58, p.w - 80, 30, sub, font=14, extra="fontColor=#555555;")


pages, images = [], []


def page(image, heading, sub, w, h):
    p = Page(heading, w, h)
    title(p, heading, sub)
    pages.append(p)
    images.append(image)
    return p


def chain(p, ids, **kw):
    for a, b in zip(ids, ids[1:]):
        p.edge(a, b, **kw)


# ─────────────────────────── 01 · Mapa del curso ───────────────────────────
p = page("01-mapa", "Mapa del curso",
         "Una sola librería inventada recorre las cinco partes. Los números son los notebooks.", 1560, 800)
intro = p.box(40, 330, 210, 130, "<b>01 · Qué es una<br>base de datos</b><br><br>por qué un CSV<br>no alcanza", "gray")
blocks = [
    (330, 110, "Modelo relacional", "rel", ["02 · Relaciones, Codd y sus reglas", "03 · Álgebra relacional", "04 · SQL",
     "05 · Normalización", "06 · Transacciones y ACID", "07 · Índices y planificador"]),
    (330, 450, "Tu propia base: minidb", "own", ["08 · Páginas y registros", "09 · Índice B+",
     "10 · WAL y recuperación", "11 · Del SQL al resultado"]),
    (760, 110, "NoSQL", "nosql", ["12 · Distribuir, CAP y consistencia", "13 · Clave-valor · Redis",
     "14 · Documentos · MongoDB", "15 · Columnas anchas · Cassandra", "16 · Grafos · Neo4j",
     "17 · Búsqueda, vectores y series", "18 · SQL vs. NoSQL"]),
    (1190, 110, "Analítica", "ana", ["19 · OLTP vs. OLAP", "20 · Data warehouse", "21 · Data lake", "22 · Lakehouse",
     "23 · De la venta al tablero"]),
]
ids = []
for x, y, name, kind, lines in blocks:
    h = 60 + 40 * len(lines)
    ids.append(p.group(x, y, 340, h, name, kind, dashed=False, font=16))
    for i, line in enumerate(lines):
        p.box(x + 15, y + 40 + i * 40, 310, 32, line, "white", extra=L)
p.edge(intro, ids[0], exit=(1, .3), entry=(0, .5))
p.edge(ids[0], ids[1], exit=(.5, 1), entry=(.5, 0))
p.edge(ids[0], ids[2], exit=(1, .5), entry=(0, .441))
p.edge(ids[2], ids[3], exit=(1, .3), entry=(0, .392))
p.box(760, 510, 770, 160, "<b>Tres preguntas distintas que se suelen mezclar</b><br><br>"
      "<b>Modelo de datos</b>: ¿tablas, documentos, clave-valor, columnas anchas o grafos?<br>"
      "<b>Lenguaje</b>: ¿se consulta con SQL o con otra cosa?<br>"
      "<b>Carga de trabajo</b>: ¿muchas operaciones pequeñas (OLTP) o pocas consultas enormes (OLAP)?",
      "out", font=14, extra=L)

# ─────────────────────────── 02 · Capas de minidb ──────────────────────────
p = page("02-capas-minidb", "minidb por capas", "Cada capa solo conoce a la de abajo", 1300, 850)
layers = [
    ("<b>Consola y API</b><br>execute(sql, parámetros)", "out", "«¿Qué libros valen menos de 40 000?»"),
    ("<b>SQL</b><br>tokenizador · parser", "own", "Convierte texto en un árbol"),
    ("<b>Plan y ejecución</b><br>álgebra relacional · optimizador · iteradores", "own", "Decide cómo responder y pide filas de a una"),
    ("<b>Tablas, índices y catálogo</b><br>archivo heap · árbol B+ · restricciones", "rel", "Una fila es una dirección: (página, ranura)"),
    ("<b>Páginas</b><br>caché de páginas de 4 KB", "rel", "Lee y escribe siempre páginas completas"),
    ("<b>Log y archivo de datos</b><br>primero el WAL, después los datos", "red", "Lo único que sobrevive a un corte de luz"),
]
ids = []
for i, (label, kind, note) in enumerate(layers):
    ids.append(p.box(40, 110 + i * 118, 440, 84, label, kind, font=15))
    p.text(510, 110 + i * 118, 330, 84, note, font=14, extra="fontColor=#555555;")
chain(p, ids)
p.group(870, 110, 390, 674, "Una página de 4 KB por dentro", "gray", dashed=False)
p.box(900, 160, 330, 60, "<b>Encabezado</b><br>cuántas ranuras, dónde empieza lo libre", "white", rounded=False)
p.box(900, 220, 330, 90, "<b>Ranuras</b> →<br>0: (desde, largo) · 1: (desde, largo) · …<br>crecen hacia abajo", "out", rounded=False)
p.box(900, 310, 330, 200, "espacio libre", "gray", rounded=False, extra="dashed=1;fontColor=#777777;")
p.box(900, 510, 330, 60, "← registros, crecen hacia arriba", "rel", rounded=False)
p.box(900, 570, 330, 60, "registro 1 · <i>La casa de papel</i>", "rel", rounded=False)
p.box(900, 630, 330, 60, "registro 0 · <i>El río del olvido</i>", "rel", rounded=False)
p.text(900, 700, 330, 70, "La ranura permite mover un registro dentro de la página sin cambiarle la dirección.", font=13)

# ─────────────────────────── 03 · WAL ──────────────────────────────────────
p = page("03-wal", "Primero el log, después los datos",
         "Qué pasa con una transacción según el momento en que se va la luz", 1500, 640)
steps = [("<b>1 · BEGIN</b><br>los cambios viven<br>solo en memoria", "gray"),
         ("<b>2 · Escribir el log</b><br>las páginas cambiadas<br>se agregan al final", "own"),
         ("<b>3 · Marca de COMMIT</b><br>+ fsync: el disco<br>confirma que la tiene", "red"),
         ("<b>4 · «Listo»</b><br>la aplicación recibe<br>la confirmación", "out"),
         ("<b>5 · Checkpoint</b><br>las páginas pasan al<br>archivo de datos", "rel")]
ids = [p.box(40 + i * 290, 120, 240, 110, label, kind, font=15) for i, (label, kind) in enumerate(steps)]
chain(p, ids)
p.box(40, 300, 675, 130, "<b>Corte antes de la marca de COMMIT</b><br><br>Al abrir, el log no tiene la marca: esos cambios se ignoran.<br>"
      "La base queda como si la transacción nunca hubiera existido.", "red", font=15)
p.box(765, 300, 675, 130, "<b>Corte después de la marca de COMMIT</b><br><br>Al abrir, se vuelven a aplicar las páginas del log.<br>"
      "No se pierde nada de lo confirmado, aunque el archivo de datos estuviera a medias.", "nosql", font=15)
p.box(40, 480, 1400, 100, "<b>La regla</b>: ninguna página llega al archivo de datos antes de que su copia esté segura en el log. "
      "Si fuera al revés, un corte a mitad de escritura dejaría<br>una página mezclada (mitad vieja, mitad nueva) sin forma de saber cuál era la correcta.",
      "white", font=15)

# ─────────────────────────── 04 · Camino de una consulta ───────────────────
p = page("04-camino-de-una-consulta", "El camino de una consulta",
         "SELECT b.title FROM books b JOIN order_items i ON i.book_id = b.book_id WHERE b.price &lt; 40000", 1580, 760)
steps = [("<b>1 · Tokenizar</b><br>SELECT · b · . · title …", "gray"),
         ("<b>2 · Parser</b><br>árbol de la sentencia", "own"),
         ("<b>3 · Plan lógico</b><br>álgebra: π, σ, ⋈", "rel"),
         ("<b>4 · Optimizar</b><br>mismo resultado,<br>menos trabajo", "ana"),
         ("<b>5 · Ejecutar</b><br>cada operador le pide<br>filas al de abajo", "nosql")]
ids = [p.box(40 + i * 305, 115, 260, 90, label, kind, font=15) for i, (label, kind) in enumerate(steps)]
chain(p, ids)


def tree(p, x, nodes, heading, kind):
    """nodes = [(clave, texto, dx, y, padre)]"""
    p.group(x, 260, 460, 450, heading, "gray", dashed=False, font=15)
    seen = {}
    for key, label, dx, y, parent in nodes:
        seen[key] = p.box(x + dx, y, 200, 54, label, kind if key in ("s", "j") else "white", font=14)
        if parent:
            p.edge(seen[key], seen[parent])


tree(p, 40, [("p", "π title", 130, 310, None), ("s", "σ price &lt; 40000", 130, 400, "p"),
             ("j", "⋈ book_id", 130, 490, "s"), ("a", "books", 20, 600, "j"), ("b", "order_items", 240, 600, "j")],
     "Como lo escribiste: une todo y después filtra", "red")
tree(p, 560, [("p", "π title", 130, 310, None), ("j", "⋈ book_id", 130, 400, "p"),
              ("s", "σ price &lt; 40000", 20, 500, "j"), ("b", "order_items", 240, 500, "j"), ("a", "books", 20, 610, "s")],
     "Optimizado: filtra primero y une menos filas", "nosql")
p.box(1080, 260, 460, 450, "<b>Por qué se puede reordenar</b><br><br>Las dos formas son equivalentes: el álgebra relacional lo "
      "demuestra.<br><br>Por eso en SQL dices <b>qué</b> quieres y la base decide <b>cómo</b> buscarlo. Si mañana creas un índice, "
      "la consulta no cambia: cambia el plan.<br><br>Las flechas van de abajo hacia arriba: así suben las filas.",
      "out", font=15, extra=L + "spacingRight=12;")

# ─────────────────────────── 05 · Familias NoSQL ───────────────────────────
p = page("05-familias-nosql", "Las cuatro familias NoSQL",
         "El mismo pedido de la librería, guardado de cuatro formas", 1600, 720)
fam = [("Clave-valor", "Redis", "pedido:1042 → «…»<br><br>carrito:7 → { libro 12: 1,<br>&nbsp;&nbsp;libro 30: 2 }",
        "Buscar por una clave exacta", "Preguntar por el contenido", "carritos, sesiones, caché, contadores"),
       ("Documentos", "MongoDB", "{ _id: 1042,<br>&nbsp;&nbsp;cliente: { id: 7 },<br>&nbsp;&nbsp;items: [ { libro: 12 },<br>"
        "&nbsp;&nbsp;&nbsp;&nbsp;{ libro: 30 } ] }",
        "Leer un objeto completo de una vez", "Datos compartidos entre muchos documentos", "catálogos, perfiles, contenido"),
       ("Columnas anchas", "Cassandra", "partición: cliente 7<br>├ 2025-12-03 · pedido 1042<br>├ 2025-11-20 · pedido 988<br>└ 2025-10-02 · pedido 871",
        "Escribir muchísimo y leer por partición", "Consultas que no se previeron", "eventos, mensajes, telemetría"),
       ("Grafos", "Neo4j", "(Cliente 7)<br>&nbsp;&nbsp;−[COMPRÓ]→ (Libro 12)<br>(Libro 12)<br>&nbsp;&nbsp;←[ESCRIBIÓ]− (Autor 3)",
        "Seguir relaciones a varios saltos", "Agregar sobre todos los datos", "recomendación, fraude, redes")]
for i, (name, engine, sample, good, bad, use) in enumerate(fam):
    x = 40 + i * 385
    p.group(x, 110, 360, 560, f"{name} · {engine}", "nosql", dashed=False, font=17)
    p.box(x + 20, 160, 320, 170, sample, "white", font=14, extra=L + "fontFamily=Courier New;")
    p.box(x + 20, 350, 320, 80, f"<b>Se le da bien</b><br>{good}", "rel", font=14)
    p.box(x + 20, 450, 320, 80, f"<b>Le cuesta</b><br>{bad}", "red", font=14)
    p.box(x + 20, 550, 320, 90, f"<b>Típico en</b><br>{use}", "out", font=14)

# ─────────────────────────── 06 · CAP ──────────────────────────────────────
p = page("06-cap", "CAP: qué hacer cuando se corta la red",
         "Queda un ejemplar. Bogotá y Medellín tienen cada una su copia de los datos y dejan de verse", 1500, 760)
a = p.box(330, 120, 260, 90, "<b>Copia en Bogotá</b><br>stock = 1", "rel", font=15)
b = p.box(910, 120, 260, 90, "<b>Copia en Medellín</b><br>stock = 1", "rel", font=15)
p.edge(a, b, label="✗ red cortada", dashed=True, extra="strokeColor=#b85450;fontColor=#b85450;fontSize=15;endArrow=none;")
p.text(450, 225, 600, 40, "Alguien intenta comprar el último en cada ciudad. ¿Qué responde cada copia?", font=15, align="center")
p.group(40, 290, 690, 250, "Elegir consistencia (CP)", "rel", dashed=False, font=17)
p.box(70, 340, 630, 80, "La copia que no puede consultar a la otra <b>rechaza</b> la compra", "white", font=15)
p.box(70, 440, 630, 80, "Nunca se vende dos veces, pero hay clientes que ven un error", "white", font=15)
p.group(770, 290, 690, 250, "Elegir disponibilidad (AP)", "nosql", dashed=False, font=17)
p.box(800, 340, 630, 80, "Las dos copias <b>aceptan</b> la compra y luego se ponen de acuerdo", "white", font=15)
p.box(800, 440, 630, 80, "Todos compran, pero se vendió dos veces: hay que resolver el conflicto", "white", font=15)
p.box(40, 580, 1420, 130, "<b>Lo que CAP sí dice</b>: mientras la red está partida, un dato replicado no puede ser a la vez consistente (linealizable) y disponible en todas las copias.<br>"
      "<b>Lo que no dice</b>: que haya que «escoger dos de tres» todo el tiempo. Sin partición se puede tener consistencia y disponibilidad;<br>"
      "ahí la tensión es entre consistencia y latencia (eso lo agrega PACELC).", "out", font=15)

# ─────────────────────────── 07 · Fila vs columna ──────────────────────────
p = page("07-fila-vs-columna", "Guardar por filas o por columnas",
         "La misma tabla de ventas en disco. Pregunta: ¿cuánto se vendió en total?", 1500, 700)
rows = [("1", "Cali", "Novela", "45"), ("2", "Cali", "Cuento", "30"), ("3", "Cali", "Novela", "52"), ("4", "Pereira", "Novela", "38")]
cols = ("id", "ciudad", "categoría", "valor")
p.group(40, 110, 690, 330, "Por filas (OLTP): PostgreSQL, MySQL", "rel", dashed=False, font=16)
p.text(60, 145, 650, 30, "Todo lo de una venta queda junto", font=14)
for r, row in enumerate(rows):
    for c, value in enumerate(row):
        p.box(60 + c * 160, 185 + r * 56, 160, 44, value, "out" if c == 3 else "white", rounded=False, font=15)
p.group(770, 110, 690, 330, "Por columnas (OLAP): DuckDB, Parquet, BigQuery", "ana", dashed=False, font=16)
p.text(790, 145, 650, 30, "Todo lo de una columna queda junto", font=14)
for c, name in enumerate(cols):
    p.box(790, 185 + c * 56, 110, 44, f"<b>{name}</b>", "gray", rounded=False, font=14)
    for r, row in enumerate(rows):
        p.box(900 + r * 135, 185 + c * 56, 135, 44, row[c], "out" if c == 3 else "white", rounded=False, font=15)
p.box(40, 470, 690, 170, "Para sumar <b>valor</b> hay que leer las 16 celdas: vienen pegadas.<br><br>"
      "A cambio, traer o cambiar la venta 3 completa<br>toca un solo lugar del disco.", "rel", font=15)
p.box(770, 470, 690, 170, "Para sumar <b>valor</b> se leen 4 celdas y el resto ni se toca.<br><br>"
      "Los valores parecidos quedan juntos y se comprimen:<br>«Cali, Cali, Cali, Pereira» → Cali×3, Pereira×1.<br>"
      "A cambio, cambiar una venta toca cuatro lugares.", "ana", font=15)

# ─────────────────────────── 08 · Estrella ─────────────────────────────────
p = page("08-esquema-estrella", "Esquema en estrella",
         "En el centro, lo que pasó y se mide. Alrededor, el contexto para filtrar y agrupar", 1400, 800)
fact = p.box(520, 300, 360, 230, "<b>fact_sales</b><br><i>grano: un libro en un pedido</i><hr>date_key → fecha<br>customer_key → cliente<br>book_key → libro<br>"
             "order_id<hr><b>quantity · unit_price · revenue</b>", "out", font=15)
dims = [(60, 130, "<b>dim_date</b><hr>date_key<br>fecha · mes · trimestre · año<br>día de la semana · es_diciembre", (1, .8), (0, .2)),
        (1000, 130, "<b>dim_customer</b> (SCD tipo 2)<hr>customer_key (subrogada)<br>customer_id (natural)<br>nombre · ciudad<br>valid_from · valid_to · is_current", (0, .8), (1, .2)),
        (60, 540, "<b>dim_book</b><hr>book_key (subrogada)<br>book_id (natural)<br>título · categoría · autor", (1, .2), (0, .8))]
for x, y, label, ex, en in dims:
    d = p.box(x, y, 340, 170, label, "ana", font=15)
    p.edge(d, fact, exit=ex, entry=en)
p.box(1000, 540, 340, 170, "<b>Cómo se lee</b><br><br>«Ventas por categoría y ciudad en diciembre»: filtra y agrupa en las dimensiones, suma en los hechos.",
      "white", font=15)

# ─────────────────────────── 09 · Warehouse, lake, lakehouse ───────────────
p = page("09-warehouse-lake-lakehouse", "Warehouse, lake y lakehouse", "Dónde viven los datos y quién pone el orden", 1560, 800)
data = [("Data warehouse", "rel", ["Tableros · SQL", "Motor propio: transacciones,<br>permisos, optimización", "Tablas modeladas<br>(estrella)",
                                  "Almacenamiento del motor"],
         "Orden al <b>escribir</b>: lo que no cabe en el esquema no entra.<br>Rápido y confiable; todo pasa por ese motor."),
        ("Data lake", "nosql", ["SQL · Python · ML", "(nadie pone reglas)", "Archivos sueltos:<br>Parquet, CSV, JSON, imágenes",
                               "Almacenamiento de objetos (S3)"],
         "Orden al <b>leer</b>: cabe cualquier cosa y sale barato.<br>Sin transacciones: es fácil terminar en un pantano."),
        ("Lakehouse", "ana", ["Tableros · SQL · Python · ML", "<b>Log de transacciones</b><br>Delta Lake · Iceberg · Hudi", "Archivos Parquet",
                             "Almacenamiento de objetos (S3)"],
         "Los archivos del lake con las garantías del warehouse:<br>transacciones, versiones, esquema y varios motores.")]
for i, (name, kind, levels, note) in enumerate(data):
    x = 40 + i * 505
    p.group(x, 110, 470, 620, name, kind, dashed=False, font=18)
    ids = []
    for j, level in enumerate(levels):
        weak = level.startswith("(")
        special = "Log" in level or level.startswith("Motor")
        ids.append(p.box(x + 60, 160 + j * 105, 350, 75, level, "out" if special else "white", font=15,
                         extra="dashed=1;fontColor=#777777;" if weak else ""))
    chain(p, ids[::-1])
    p.box(x + 20, 610, 430, 95, note, "gray", font=14)

# ─────────────────────────── 10 · De la venta al tablero ───────────────────
p = page("10-de-la-venta-al-tablero", "De la venta al tablero",
         "Lo que recorre el último notebook: cada etapa usa la base que mejor hace ese trabajo", 1660, 640)
steps = [("<b>PostgreSQL</b><br>OLTP: una venta,<br>una transacción", "rel"), ("<b>Captura de cambios</b><br>lee el WAL, no molesta<br>a las tablas", "gray"),
         ("<b>Bronce</b><br>todo lo que llegó,<br>tal como llegó", "own"), ("<b>Plata</b><br>limpio, sin repetidos,<br>estado actual", "nosql"),
         ("<b>Oro</b><br>hechos y dimensiones<br>para el negocio", "out"), ("<b>Tablero</b><br>consultas OLAP<br>con DuckDB", "ana")]
p.group(555, 110, 800, 230, "Lakehouse: tablas Delta sobre almacenamiento S3", "gray")
ids = [p.box(40 + i * 270 - (20 if i < 2 else 0) + (10 if i == 5 else 0), 170, 210, 120, label, kind, font=15) for i, (label, kind) in enumerate(steps)]
chain(p, ids)
notes = ["¿Quedó registrada<br>la venta?", "¿Qué cambió desde<br>la última vez?", "¿Qué llegó y<br>cuándo?", "¿Cómo está cada<br>pedido hoy?",
         "¿Cuánto vendimos por<br>categoría y ciudad?", "¿Qué decidimos<br>con esto?"]
for i, note in enumerate(notes):
    p.box(40 + i * 270 - (20 if i < 2 else 0) + (10 if i == 5 else 0), 380, 210, 80, note, "white", font=14)
p.box(20, 500, 1590, 90, "<b>La prueba final</b>: el total de ventas del tablero tiene que ser exactamente el mismo que el de PostgreSQL. Si no cuadra, algo se perdió o se contó dos veces en el camino.",
      "white", font=15)

# ─────────────────────────── 11 · El laboratorio ───────────────────────────
p = page("11-laboratorio-docker", "El laboratorio en Docker",
         "Siete contenedores; cada notebook usa solo los que necesita", 1500, 760)
nb = p.box(40, 330, 220, 110, "<b>Tu navegador o VS Code</b><br>localhost:8890", "gray", font=14)
p.group(320, 100, 1140, 610, "Docker Compose · proyecto bases-de-datos", "gray")
lab = p.box(360, 290, 280, 190, "<b>lab</b><br>JupyterLab · Python 3.13<br><br>minidb (hecha a mano)<br>DuckDB · Delta Lake<br><i>corren dentro, sin servidor</i>", "own", font=14)
p.edge(nb, lab)
pg = p.group(760, 145, 660, 110, "make up", "rel", dashed=False)
p.box(960, 170, 260, 65, "<b>PostgreSQL 18</b> · localhost:5450", "white", font=14)
nosql = p.group(760, 285, 660, 220, "make up-redis · up-mongo · up-cassandra · up-neo4j (uno a la vez)", "nosql", dashed=False)
p.box(790, 325, 280, 65, "<b>Redis 8</b> · localhost:6390", "white", font=14)
p.box(1110, 325, 280, 65, "<b>MongoDB 9</b> · localhost:27020", "white", font=14)
p.box(790, 415, 280, 65, "<b>Cassandra 5</b> · localhost:9043", "white", font=14)
p.box(1110, 415, 280, 65, "<b>Neo4j 2026</b> · localhost:7475", "white", font=14)
s3 = p.group(760, 535, 660, 130, "make up-lake", "ana", dashed=False)
p.box(910, 575, 360, 65, "<b>RustFS</b> (S3) · localhost:9100<br>consola: localhost:9101", "white", font=14)
p.edge(lab, pg, exit=(1, .25), entry=(0, .5), points=((700, 337), (700, 200)))
p.edge(lab, nosql, exit=(1, .5), entry=(0, .455))
p.edge(lab, s3, exit=(1, .75), entry=(0, .5), points=((700, 432), (700, 600)))


doc = ('<mxfile host="app.diagrams.net" type="device">'
       + "".join(pg.xml(i) for i, pg in enumerate(pages)) + "</mxfile>")
OUT.write_text(doc, encoding="utf-8")
print("ok", OUT.name, len(pages), "páginas")

if "--export" in sys.argv:  # requiere la app de escritorio de draw.io
    import subprocess

    (HERE / "png").mkdir(exist_ok=True)
    for i, name in enumerate(images, start=1):
        png = HERE / "png" / f"{name}.png"
        subprocess.run([DRAWIO, "-x", "-f", "png", "-s", "1.3", "-b", "20", "-p", str(i), "-o", str(png), str(OUT)],
                       check=True, capture_output=True)
        print("  →", png.relative_to(HERE.parent))
