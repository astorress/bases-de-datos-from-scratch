"""El tokenizador: corta el texto SQL en palabras, números, cadenas y símbolos."""

import re
from typing import NamedTuple

from ..errors import SQLError

# Palabras que no pueden ser nombre de tabla, columna o alias (salvo entre comillas dobles).
RESERVED = frozenset("""ALL AND AS BETWEEN BY CASE CHECK CREATE CROSS DISTINCT DROP EXCEPT EXISTS FOREIGN FROM FULL
    GROUP HAVING IN INNER INTERSECT INTO IS JOIN LEFT LIKE LIMIT NOT NULL OFFSET ON OR ORDER PRIMARY
    REFERENCES RIGHT SELECT SET TABLE UNION UNIQUE USING VALUES WHERE""".split())  # noqa: SIM905

PATTERN = re.compile(r"""
    (?P<space>   \s+ | --[^\n]* | /\*.*?\*/ )
  | (?P<number>  \d+(?:\.\d+)?(?:[eE][+-]?\d+)? | \.\d+ )
  | (?P<string>  '(?:[^']|'')*' )
  | (?P<quoted>  "[^",]+" )
  | (?P<word>    [^\W\d]\w* )
  | (?P<symbol>  <> | != | <= | >= | \|\| | [-+*/%=<>(),.;?] )
""", re.VERBOSE | re.DOTALL)


class Token(NamedTuple):
    kind: str     # number, string, quoted, word, symbol o end
    text: str     # tal como se escribió
    start: int    # posición en el texto, para señalar errores
    end: int

    @property
    def upper(self):
        """La palabra en mayúsculas para compararla con las del lenguaje; vacío si iba entre comillas."""
        return self.text.upper() if self.kind == "word" else ""


def tokenize(sql):
    tokens, at = [], 0
    while at < len(sql):
        match = PATTERN.match(sql, at)
        if not match:
            what = "una cadena sin cerrar" if sql[at] == "'" else f"el carácter {sql[at]!r}"
            raise SQLError(f"no entiendo {what} en la posición {at}: {sql[at:at + 20]!r}")
        if match.lastgroup != "space":
            tokens.append(Token(match.lastgroup, match.group(), at, match.end()))
        at = match.end()
    return [*tokens, Token("end", "", at, at)]


def is_complete(sql):
    """¿Termina en `;`? La consola lo usa para saber si debe seguir leyendo líneas."""
    try:
        tokens = tokenize(sql)
    except SQLError:
        return False
    return len(tokens) == 1 or tokens[-2].text == ";"
