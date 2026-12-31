"""El parser: descendente recursivo, una función por regla de la gramática.

La precedencia sale de quién llama a quién: OR llama a AND, AND a NOT, NOT a las comparaciones, estas a
las sumas, las sumas a los productos y los productos a los valores. Lo que se llama más adentro amarra
más fuerte.
"""

from datetime import date
from functools import lru_cache

from ..errors import SQLError, limit_depth
from . import nodes as n
from .lexer import RESERVED, tokenize

TYPE_NAMES = {"INTEGER": "INTEGER", "INT": "INTEGER", "BIGINT": "INTEGER", "REAL": "REAL", "FLOAT": "REAL",
              "TEXT": "TEXT", "VARCHAR": "TEXT", "BOOLEAN": "BOOLEAN", "DATE": "DATE"}


@lru_cache(maxsize=256)
def parse(sql):
    """Texto -> tupla de sentencias. Se recuerda el resultado porque el mismo INSERT suele repetirse."""
    parser, statements = Parser(sql), []
    with limit_depth():
        while parser.token.kind != "end":
            if not parser.accept(";"):
                statements.append(parser.statement())
                if parser.token.kind != "end":
                    parser.expect(";")
    return tuple(statements)


class Parser:
    def __init__(self, sql):
        self.sql, self.tokens, self.at, self.params = sql, tokenize(sql), 0, 0

    # ── Herramientas ─────────────────────────────────────────────────────────────────────────────

    @property
    def token(self):
        return self.tokens[self.at]

    def fail(self, expected):
        found = self.token.text or "el final"
        raise SQLError(f"esperaba {expected} y encontré {found!r} (posición {self.token.start})")

    def peek(self, *words):
        """¿Siguen exactamente estas palabras o símbolos?"""
        ahead = self.tokens[self.at:self.at + len(words)]
        return len(ahead) == len(words) and all(
            t.upper == w or t.kind == "symbol" and t.text == w for t, w in zip(ahead, words))

    def accept(self, *words):
        if self.peek(*words):
            self.at += len(words)
            return True
        return False

    def expect(self, *words):
        if not self.accept(*words):
            self.fail(" ".join(words))

    def one_of(self, *options):
        """La primera opción que aparezca, ya consumida, o None."""
        return next((option for option in options if self.accept(*option.split())), None)

    def name(self):
        token = self.token
        if token.kind != "quoted" and (token.kind != "word" or token.upper in RESERVED):
            self.fail("un nombre")
        self.at += 1
        return token.text[1:-1] if token.kind == "quoted" else token.text.lower()

    def many(self, rule):
        """Una o más veces la regla, separadas por comas."""
        found = [rule()]
        while self.accept(","):
            found.append(rule())
        return tuple(found)

    def parenthesized(self, rule):
        self.expect("(")
        found = rule()
        self.expect(")")
        return found

    def names(self):
        return self.parenthesized(lambda: self.many(self.name))

    # ── Sentencias ───────────────────────────────────────────────────────────────────────────────

    def statement(self):
        start = self.token.start
        if self.accept("CREATE", "TABLE"):
            return self.create_table(start)
        if self.accept("CREATE", "VIEW"):
            name = self.name()
            self.expect("AS")
            return n.CreateView(name, self.query(), self.source_text(start))
        if unique := self.one_of("CREATE UNIQUE INDEX", "CREATE INDEX"):
            name = self.name()
            self.expect("ON")
            return n.CreateIndex(name, self.name(), self.names(), "UNIQUE" in unique, self.source_text(start))
        if self.accept("DROP"):
            kind = self.one_of("TABLE", "INDEX", "VIEW") or self.fail("TABLE, INDEX o VIEW")
            if_exists = self.accept("IF", "EXISTS")
            return n.Drop(kind, self.name(), if_exists)
        if self.accept("INSERT", "INTO"):
            return self.insert()
        if self.accept("UPDATE"):
            table = self.name()
            self.expect("SET")
            return n.Update(table, self.many(self.assignment), self.where())
        if self.accept("DELETE", "FROM"):
            return n.Delete(self.name(), self.where())
        if action := self.one_of("BEGIN", "COMMIT", "ROLLBACK"):
            self.accept("TRANSACTION")
            return n.Transaction(action)
        if self.accept("EXPLAIN"):
            analyze = self.accept("ANALYZE")
            return n.Explain(self.query(), analyze)
        if self.peek("SELECT"):
            return self.query()
        self.fail("una sentencia SQL")

    def source_text(self, start):
        return self.sql[start:self.tokens[self.at - 1].end]

    def create_table(self, start):
        name, columns, constraints = self.name(), [], []
        self.expect("(")
        while True:
            if kind := self.one_of("PRIMARY KEY", "UNIQUE", "FOREIGN KEY", "CHECK"):
                constraints.append(self.constraint(kind, () if kind == "CHECK" else self.names()))
            else:
                self.column(columns, constraints)
            if not self.accept(","):
                break
        self.expect(")")
        return n.CreateTable(name, tuple(columns), tuple(constraints), self.source_text(start))

    def column(self, columns, constraints):
        name, not_null = self.name(), False
        type_ = TYPE_NAMES.get(self.token.upper) or self.fail(f"un tipo ({', '.join(TYPE_NAMES)})")
        self.at += 1
        while kind := self.one_of("NOT NULL", "NULL", "PRIMARY KEY", "UNIQUE", "CHECK", "REFERENCES"):
            if kind == "NOT NULL":
                not_null = True
            elif kind != "NULL":
                constraints.append(self.constraint(kind, (name,)))
        columns.append(n.ColumnDef(name, type_, not_null))

    def constraint(self, kind, columns):
        if kind == "CHECK":
            return n.Constraint("CHECK", check=self.parenthesized(self.expression))
        if kind in ("PRIMARY KEY", "UNIQUE"):
            return n.Constraint(kind, columns)
        if kind == "FOREIGN KEY":
            self.expect("REFERENCES")
        parent = self.name()
        return n.Constraint("FOREIGN KEY", columns, None, parent, self.names() if self.peek("(") else ())

    def insert(self):
        table = self.name()
        columns = self.names() if self.peek("(") else ()
        if self.peek("SELECT"):
            return n.Insert(table, columns, (), self.query())
        self.expect("VALUES")
        rows = self.many(lambda: self.parenthesized(lambda: self.many(self.expression)))
        return n.Insert(table, columns, rows, None)

    def assignment(self):
        column = self.name()
        self.expect("=")
        return column, self.expression()

    def where(self):
        return self.expression() if self.accept("WHERE") else None

    # ── Consultas ────────────────────────────────────────────────────────────────────────────────

    def query(self):
        body = self.intersection()
        while op := self.one_of("UNION ALL", "UNION", "EXCEPT"):
            body = n.SetOperation(op, body, self.intersection())
        order = self.many(self.order_item) if self.accept("ORDER", "BY") else ()
        limit = self.expression() if self.accept("LIMIT") else None
        offset = self.expression() if self.accept("OFFSET") else None
        return n.Query(body, order, limit, offset)

    def intersection(self):  # INTERSECT amarra más fuerte que UNION y EXCEPT
        body = self.select()
        while self.accept("INTERSECT"):
            body = n.SetOperation("INTERSECT", body, self.select())
        return body

    def select(self):
        self.expect("SELECT")
        distinct = self.accept("DISTINCT")
        items = self.many(self.item)
        source = self.source() if self.accept("FROM") else None
        where = self.where()
        groups = self.many(self.expression) if self.accept("GROUP", "BY") else ()
        having = self.expression() if self.accept("HAVING") else None
        return n.Select(items, distinct, source, where, groups, having)

    def item(self):
        if self.accept("*"):
            return n.Item(n.Star(), None)
        if self.token.kind in ("word", "quoted") and [t.text for t in self.tokens[self.at + 1:self.at + 3]] == [".", "*"]:
            table = self.name()
            self.at += 2
            return n.Item(n.Star(table), None)
        return n.Item(self.expression(), self.alias())

    def alias(self):
        if self.accept("AS") or self.token.kind == "quoted" or (
                self.token.kind == "word" and self.token.upper not in RESERVED):
            return self.name()
        return None

    def order_item(self):
        expression = self.expression()
        return expression, self.one_of("ASC", "DESC") == "DESC"

    def source(self):
        left = self.table()
        while kind := self.one_of(",", "CROSS JOIN", "INNER JOIN", "JOIN", "LEFT OUTER JOIN", "LEFT JOIN"):
            right, on = self.table(), None
            if kind not in (",", "CROSS JOIN"):
                self.expect("ON")
                on = self.expression()
            left = n.Join("LEFT" if kind.startswith("LEFT") else "INNER", left, right, on)
        return left

    def table(self):
        if self.peek("("):
            query = self.parenthesized(self.query)
            return n.Derived(query, self.alias() or self.fail("un alias para la subconsulta"))
        name = self.name()
        return n.TableRef(name, self.alias() or name)

    # ── Expresiones, de la que menos amarra a la que más ─────────────────────────────────────────

    def binary(self, operand, *operators):
        left = operand()
        while op := self.one_of(*operators):
            left = n.Binary(op, left, operand())
        return left

    def expression(self):
        return self.binary(self.conjunction, "OR")

    def conjunction(self):
        return self.binary(self.negation, "AND")

    def negation(self):
        return n.Unary("NOT", self.negation()) if self.accept("NOT") else self.comparison()

    def comparison(self):
        left = self.sum()
        if op := self.one_of("=", "<>", "!=", "<=", ">=", "<", ">"):
            return n.Binary("<>" if op == "!=" else op, left, self.sum())
        if self.accept("IS"):
            negated = self.accept("NOT")
            self.expect("NULL")
            found = n.IsNull(left)
        else:
            negated = self.accept("NOT")
            if self.accept("IN"):
                found = n.InList(left, self.parenthesized(lambda: self.many(self.expression)))
            elif self.accept("LIKE"):
                found = n.Binary("LIKE", left, self.sum())
            elif self.accept("BETWEEN"):  # a BETWEEN x AND y es solo otra forma de decir a >= x AND a <= y
                low = self.sum()
                self.expect("AND")
                found = n.Binary("AND", n.Binary(">=", left, low), n.Binary("<=", left, self.sum()))
            elif negated:
                self.fail("IN, LIKE o BETWEEN")
            else:
                return left
        return n.Unary("NOT", found) if negated else found

    def sum(self):
        return self.binary(self.product, "+", "-", "||")

    def product(self):
        return self.binary(self.factor, "*", "/", "%")

    def factor(self):
        if self.accept("-"):
            operand = self.factor()
            if isinstance(operand, n.Literal) and type(operand.value) in (int, float):
                return n.Literal(-operand.value)
            return n.Unary("-", operand)
        return self.value()

    def value(self):
        token = self.token
        if self.peek("("):
            return self.parenthesized(self.expression)
        if self.accept("?"):
            self.params += 1
            return n.Param(self.params - 1)
        if token.kind in ("number", "string"):
            self.at += 1
            if token.kind == "string":
                return n.Literal(token.text[1:-1].replace("''", "'"))
            number = int(token.text) if token.text.isdigit() else float(token.text)
            if number == float("inf"):  # se imprimiría como inf, y un CHECK guardado así no se podría volver a leer
                raise SQLError(f"{token.text} no cabe en un REAL")
            return n.Literal(number)
        if self.accept("NULL"):
            return n.Literal(None)
        if token.upper in ("TRUE", "FALSE"):
            self.at += 1
            return n.Literal(token.upper == "TRUE")
        if token.upper == "DATE" and self.tokens[self.at + 1].kind == "string":
            self.at += 2
            text = self.tokens[self.at - 1].text[1:-1]
            try:
                return n.Literal(date.fromisoformat(text))
            except ValueError:
                raise SQLError(f"{text!r} no es una fecha AAAA-MM-DD") from None
        name = self.name()
        if self.accept("("):
            distinct = self.accept("DISTINCT")
            args = () if self.peek(")") else (n.Star(),) if self.accept("*") else self.many(self.expression)
            self.expect(")")
            return n.Call(name.upper(), args, distinct)
        return n.Column(name, self.name()) if self.accept(".") else n.Column(None, name)
