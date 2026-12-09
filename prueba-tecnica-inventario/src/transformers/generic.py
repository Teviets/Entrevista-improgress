"""Transformer configurable por YAML. Implementado como referencia.

Lee el bloque `transform` de config.yaml y aplica las conversiones declaradas.
Sirve para las dimensiones; para los hechos probablemente necesites
transformers propios (cálculo de medidas, resolución de llaves surrogadas,
manejo de estados y devoluciones).
"""
from __future__ import annotations

from typing import Iterable, Iterator

from src.transformers.base import BaseTransformer
from src.transformers.cleaners import (
    a_booleano,
    a_decimal,
    a_fecha,
    limpiar_texto,
    normalizar_codigo,
)


class ConfigurableTransformer(BaseTransformer):
    def __init__(self, spec: dict) -> None:
        self.spec = spec or {}

    def transform(self, records: Iterable[dict]) -> Iterator[dict]:
        trim_all = self.spec.get("trim") == "*"
        numeric = self.spec.get("numeric", [])
        boolean = self.spec.get("boolean", [])
        fechas = self.spec.get("date", [])
        upper = self.spec.get("upper", [])
        rename = self.spec.get("rename", {})

        for r in records:
            out = dict(r)
            if trim_all:
                out = {k: (limpiar_texto(v) if isinstance(v, str) else v) for k, v in out.items()}
            for c in upper:
                if c in out:
                    out[c] = normalizar_codigo(out[c])
            for c in numeric:
                if c in out:
                    out[c] = a_decimal(out[c])
            for c in boolean:
                if c in out:
                    out[c] = a_booleano(out[c])
            for c in fechas:
                if c in out:
                    out[c] = a_fecha(out[c])
            for origen, destino in rename.items():
                if origen in out and origen != destino:
                    out[destino] = out.pop(origen)
            yield out


class Deduplicate(BaseTransformer):
    """Deduplica por llave natural conservando el último registro visto.

    Los archivos traen duplicados exactos y duplicados con diferencias. El
    criterio de sobrevivencia por defecto es "último gana"; si tu caso necesita
    otro (por ejemplo, el de mayor fecha_actualizacion), extiende esta clase y
    documéntalo.
    """

    def __init__(self, key: list[str]) -> None:
        self.key = key

    def transform(self, records: Iterable[dict]) -> Iterator[dict]:
        vistos: dict[tuple, dict] = {}
        for r in records:
            k = tuple(r.get(c) for c in self.key)
            vistos[k] = r
        yield from vistos.values()


class SnapshotIncompleto(RuntimeError):
    """El snapshot trae menos combinaciones de las esperadas."""


class VerificarSnapshotCompleto(BaseTransformer):
    """Detiene la carga si el snapshot llegó incompleto.

    Cuenta combinaciones DISTINTAS de `key` (no filas): así las filas
    repetidas no hacen pasar por completo un snapshot al que le faltan
    combinaciones. Se cuenta lo que mandó el origen, antes de validar: un
    rechazo de calidad no es lo mismo que una fila que nunca llegó.

    Si faltan combinaciones lanza SnapshotIncompleto: el Pipeline registra la
    ejecución como FALLO con el mensaje y no se carga nada.
    """

    def __init__(self, key: list[str], esperadas: int) -> None:
        self.key = key
        self.esperadas = esperadas

    def transform(self, records: Iterable[dict]) -> Iterator[dict]:
        filas = list(records)
        recibidas = len({tuple(r.get(c) for c in self.key) for r in filas})
        if recibidas < self.esperadas:
            raise SnapshotIncompleto(
                f"Snapshot incompleto: llegaron {recibidas} de {self.esperadas} "
                f"combinaciones {self.key}; se descarta sin cargar"
            )
        yield from filas
