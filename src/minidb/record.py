"""De valores de Python a bytes, y de vuelta.

Hay dos formatos porque hay dos necesidades:

- Fila (encode_row): compacta. Un mapa de nulos (un bit por columna) y luego los valores presentes.
  Para leerla hace falta conocer los tipos, que están en el catálogo.
- Clave de índice (encode_key): comparable. Está pensada para que comparar los bytes dé el mismo orden
  que comparar los valores; así el B+ no necesita saber de tipos.
"""

import math
import struct
from datetime import date, datetime

from .errors import SQLError, StorageError

TYPES = ("INTEGER", "REAL", "TEXT", "BOOLEAN", "DATE")

INT64, FLOAT64, UINT32 = struct.Struct(">q"), struct.Struct(">d"), struct.Struct(">I")
UINT64, LENGTH = struct.Struct(">Q"), struct.Struct(">H")
SIGN = 1 << 63


def coerce(value, type_):
    """Comprueba que el valor pertenezca al dominio de la columna. NULL cabe en cualquiera."""
    if value is None:
        return None
    kind = type(value)
    if type_ == "INTEGER" and kind is int:
        if not -SIGN <= value < SIGN:
            raise SQLError(f"{value} no cabe en un INTEGER de 64 bits")
        return value
    if type_ == "REAL" and kind in (int, float):
        try:
            if math.isfinite(value):
                return float(value) + 0.0  # sumar 0.0 convierte -0.0 en 0.0: son iguales, pero no en bytes
        except OverflowError:  # un entero de Python puede ser más grande que cualquier REAL
            pass
    if type_ == "TEXT" and kind is str or type_ == "BOOLEAN" and kind is bool:
        return value
    if type_ == "DATE":
        if kind is datetime and value == datetime(value.year, value.month, value.day):
            return value.date()
        if kind is date:
            return value
        if kind is str:
            try:
                return date.fromisoformat(value)
            except ValueError:
                pass
    raise SQLError(f"{value!r} no es un valor de tipo {type_}")


def encode_row(values, types):
    nulls, body = bytearray((len(types) + 7) // 8), bytearray()
    for i, (value, type_) in enumerate(zip(values, types, strict=True)):
        if value is None:
            nulls[i // 8] |= 1 << (i % 8)  # el valor nulo no ocupa nada más que este bit
        elif type_ == "INTEGER":
            body += INT64.pack(value)
        elif type_ == "TEXT":
            text = value.encode()
            if len(text) > 0xFFFF:
                raise StorageError("un TEXT no puede pasar de 65535 bytes")
            body += LENGTH.pack(len(text)) + text
        elif type_ == "REAL":
            body += FLOAT64.pack(value)
        elif type_ == "DATE":
            body += UINT32.pack(value.toordinal())
        else:
            body.append(value)
    return bytes(nulls + body)


def decode_row(data, types):
    values, at = [], (len(types) + 7) // 8
    for i, type_ in enumerate(types):
        if data[i // 8] >> (i % 8) & 1:
            values.append(None)
        elif type_ == "INTEGER":
            values.append(INT64.unpack_from(data, at)[0])
            at += 8
        elif type_ == "TEXT":
            end = at + 2 + LENGTH.unpack_from(data, at)[0]
            values.append(data[at + 2:end].decode())
            at = end
        elif type_ == "REAL":
            values.append(FLOAT64.unpack_from(data, at)[0])
            at += 8
        elif type_ == "DATE":
            values.append(date.fromordinal(UINT32.unpack_from(data, at)[0]))
            at += 4
        else:
            values.append(bool(data[at]))
            at += 1
    return tuple(values)


def encode_key(values):
    """Clave cuyo orden en bytes es el orden de los valores. Cada parte empieza con una marca de tipo.

    NULL lleva la marca más baja y queda de primero. A los enteros se les invierte el signo para que los
    negativos vayan antes. El texto termina en 00 00 (y un 00 interno se escribe 00 FF) para que «Ana»
    quede antes que «Anabel» aunque después venga otra columna.
    """
    out = bytearray()
    for value in values:
        if value is None:
            out.append(0)
        elif isinstance(value, bool):
            out += bytes((1, value))
        elif isinstance(value, int):
            out += b"\x02" + UINT64.pack(value + SIGN)
        elif isinstance(value, float):
            bits = UINT64.unpack(FLOAT64.pack(value))[0]
            out += b"\x03" + UINT64.pack(bits | SIGN if value >= 0 else bits ^ (2 * SIGN - 1))
        elif isinstance(value, str):
            out += b"\x04" + value.encode().replace(b"\0", b"\0\xff") + b"\0\0"
        else:
            out += b"\x05" + UINT32.pack(value.toordinal())
    return bytes(out)


def decode_key(data):
    values, at = [], 0
    while at < len(data):
        tag, at = data[at], at + 1
        if tag == 0:
            values.append(None)
        elif tag == 1:
            values.append(bool(data[at]))
            at += 1
        elif tag == 2:
            values.append(UINT64.unpack_from(data, at)[0] - SIGN)
            at += 8
        elif tag == 3:
            bits = UINT64.unpack_from(data, at)[0]
            values.append(FLOAT64.unpack(UINT64.pack(bits ^ SIGN if bits & SIGN else bits ^ (2 * SIGN - 1)))[0])
            at += 8
        elif tag == 4:
            end = data.index(b"\0\0", at)
            values.append(data[at:end].replace(b"\0\xff", b"\0").decode())
            at = end + 2
        else:
            values.append(date.fromordinal(UINT32.unpack_from(data, at)[0]))
            at += 4
    return tuple(values)
