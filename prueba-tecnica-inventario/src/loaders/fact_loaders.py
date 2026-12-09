"""Loaders de hechos.

`FullOnceLoader` está IMPLEMENTADO como referencia: es el patrón de carga única
idempotente (control por archivo + hash, e `ON CONFLICT DO NOTHING` sobre la
llave natural).

`SnapshotLoader` está IMPLEMENTADO: resuelve la carga del snapshot de
inventario (reemplazo idempotente del alcance del snapshot).

`UpsertLoader` es tu entregable. Es el que sostiene el flujo de ventas
intradía y es donde está la dificultad real del caso:

  VENTAS — 3 cortes por día (08:00, 14:00, 20:00)
    · Cada corte es ACUMULADO del día, no un delta: el segundo reenvía lo que
      ya trajo el primero.
    · El origen corrige: una venta puede llegar CONFIRMADA en un corte y
      ANULADA en el siguiente, o cambiar de unidades. Gana la versión con
      fecha_actualizacion más reciente, sin importar el orden en que lleguen
      los archivos.
    · Hay ventas que llegan tarde: registros con fecha_hora de un día anterior
      aparecen en el corte de hoy.

"""
from __future__ import annotations

from typing import Iterable, Sequence

from src.loaders.base import BaseLoader
from src.utils.db import connection
from src.utils.logger import get_logger

logger = get_logger(__name__)


class FullOnceLoader(BaseLoader):
    """Carga única, idempotente. IMPLEMENTADO COMO REFERENCIA.

    La idempotencia es doble:
      1. el pipeline no vuelve a leer un archivo ya registrado en
         etl.archivo_procesado (ver src/pipelines/ventas.py);
      2. la inserción usa ON CONFLICT DO NOTHING sobre la llave natural, así
         que un reproceso parcial tampoco duplica.
    """

    def __init__(self, target: str, natural_key: list[str], columns: Sequence[str]) -> None:
        super().__init__(target, natural_key)
        self.columns = list(columns)

    def load(self, records: Iterable[dict]) -> int:
        filas = [tuple(r.get(c) for c in self.columns) for r in records]
        if not filas:
            return 0

        cols = ", ".join(self.columns)
        placeholders = ", ".join(["%s"] * len(self.columns))
        conflicto = ", ".join(self.natural_key)
        sql = (
            f"INSERT INTO {self.target} ({cols}) VALUES ({placeholders}) "  # noqa: S608
            f"ON CONFLICT ({conflicto}) DO NOTHING"
        )

        with connection() as conn:
            with conn.cursor() as cur:
                for i in range(0, len(filas), 5000):
                    cur.executemany(sql, filas[i : i + 5000])
            conn.commit()

        logger.info("%s: %s filas enviadas", self.target, len(filas))
        return len(filas)


class SnapshotLoader(BaseLoader):
    """Carga de un snapshot completo. IMPLEMENTADO COMO REFERENCIA.

    El snapshot de inventario es una fotografía de un instante: reemplazar su
    alcance (fecha + hora) es la operación natural y hace la carga idempotente
    sin necesidad de resolver conflictos fila por fila. Todo ocurre en una
    transacción.

    Compáralo con el caso de ventas: ahí los cortes son ACUMULADOS y el origen
    corrige registros individuales, así que reemplazar el alcance perdería la
    información de qué versión es la más reciente. Por eso ventas necesita
    upsert y esto no.
    """

    def __init__(
        self,
        target: str,
        natural_key: list[str],
        columns: Sequence[str],
        scope_columns: Sequence[str],
    ) -> None:
        super().__init__(target, natural_key)
        self.columns = list(columns)
        self.scope_columns = list(scope_columns)

    def load(self, records: Iterable[dict]) -> int:
        filas = [tuple(r.get(c) for c in self.columns) for r in records]
        if not filas:
            logger.warning("%s: el snapshot llegó vacío; no se carga nada", self.target)
            return 0

        primero = records[0] if isinstance(records, list) else None
        alcance = {c: (primero or {}).get(c) for c in self.scope_columns}
        if any(v is None for v in alcance.values()):
            raise ValueError(f"No se pudo determinar el alcance del snapshot: {alcance}")

        where = " AND ".join(f"{c} = %s" for c in self.scope_columns)
        cols = ", ".join(self.columns)
        placeholders = ", ".join(["%s"] * len(self.columns))

        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"DELETE FROM {self.target} WHERE {where}",  # noqa: S608
                    tuple(alcance[c] for c in self.scope_columns),
                )
                borradas = cur.rowcount
                for i in range(0, len(filas), 5000):
                    cur.executemany(
                        f"INSERT INTO {self.target} ({cols}) VALUES ({placeholders})",  # noqa: S608
                        filas[i : i + 5000],
                    )
            conn.commit()

        logger.info(
            "%s alcance %s: %s borradas, %s insertadas",
            self.target, alcance, borradas, len(filas),
        )
        return len(filas)


def deduplicar_por_llave(
    records: Iterable[dict],
    natural_key: Sequence[str],
    update_column: str,
) -> list[dict]:
    """Deja una sola fila por llave natural: la de `update_column` más reciente.

    Es necesario porque un mismo INSERT ... ON CONFLICT DO UPDATE no puede tocar
    dos veces la misma fila ("cannot affect row a second time"). En empate gana
    la última ocurrencia del lote (orden del archivo). Un valor nulo en
    `update_column` pierde frente a cualquier fecha.
    """
    elegidos: dict[tuple, dict] = {}
    for r in records:
        llave = tuple(r.get(c) for c in natural_key)
        actual = elegidos.get(llave)
        if actual is None:
            elegidos[llave] = r
            continue
        nuevo_ts, viejo_ts = r.get(update_column), actual.get(update_column)
        if viejo_ts is None or (nuevo_ts is not None and nuevo_ts >= viejo_ts):
            elegidos[llave] = r
    return list(elegidos.values())


class UpsertLoader(BaseLoader):
    """Carga incremental con resolución de conflictos.

    Estrategia (todo en una transacción):
      1. Deduplica el lote por llave natural en memoria (gana la
         `update_column` más reciente), porque el origen puede repetir llaves
         dentro de un mismo archivo.
      2. COPY del lote a una tabla temporal con los tipos de la tabla destino.
      3. Un único INSERT ... SELECT ... ON CONFLICT (llave natural) DO UPDATE,
         con la condición:
           · la `update_column` entrante es >= que la almacenada: una versión
             más vieja nunca pisa a una más nueva, sin importar el orden en que
             lleguen los archivos;
           · y algún valor cambió de verdad: reprocesar un corte no reescribe
             filas idénticas (evita tuplas muertas y hace que el conteo refleje
             cambios reales).
      4. Devuelve `rowcount` de esa sentencia = filas insertadas + filas
         actualizadas de verdad. Reprocesar el mismo archivo devuelve 0.
    """

    def __init__(
        self,
        target: str,
        natural_key: list[str],
        columns: Sequence[str],
        update_column: str = "fecha_actualizacion",
    ) -> None:
        super().__init__(target, natural_key)
        self.columns = list(columns)
        self.update_column = update_column

        faltantes = [c for c in [*natural_key, update_column] if c not in self.columns]
        if faltantes:
            raise ValueError(f"{target}: columnas requeridas fuera de `columns`: {faltantes}")
        self.update_columns = [c for c in self.columns if c not in natural_key]
        if not self.update_columns:
            raise ValueError(f"{target}: no hay columnas para actualizar fuera de la llave")

    def build_sql(self, staging: str) -> str:
        cols = ", ".join(self.columns)
        conflicto = ", ".join(self.natural_key)
        set_ = ", ".join(f"{c} = EXCLUDED.{c}" for c in self.update_columns)
        actuales = ", ".join(f"t.{c}" for c in self.update_columns)
        entrantes = ", ".join(f"EXCLUDED.{c}" for c in self.update_columns)
        return (
            f"INSERT INTO {self.target} AS t ({cols}) "  # noqa: S608
            f"SELECT {cols} FROM {staging} "
            f"ON CONFLICT ({conflicto}) DO UPDATE SET {set_} "
            f"WHERE EXCLUDED.{self.update_column} >= t.{self.update_column} "
            f"AND ROW({actuales}) IS DISTINCT FROM ROW({entrantes})"
        )

    def load(self, records: Iterable[dict]) -> int:
        recibidas = list(records)
        unicas = deduplicar_por_llave(recibidas, self.natural_key, self.update_column)
        if not unicas:
            return 0
        if len(unicas) < len(recibidas):
            logger.warning(
                "%s: %s filas con llave repetida en el lote; se conserva la más reciente",
                self.target, len(recibidas) - len(unicas),
            )

        staging = "_stg_upsert"
        cols = ", ".join(self.columns)

        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"CREATE TEMP TABLE {staging} ON COMMIT DROP AS "  # noqa: S608
                    f"SELECT {cols} FROM {self.target} WITH NO DATA"
                )
                with cur.copy(f"COPY {staging} ({cols}) FROM STDIN") as copy:
                    for r in unicas:
                        copy.write_row(tuple(r.get(c) for c in self.columns))
                cur.execute(self.build_sql(staging))
                afectadas = cur.rowcount
            conn.commit()

        logger.info(
            "%s: %s filas recibidas, %s únicas, %s insertadas/actualizadas",
            self.target, len(recibidas), len(unicas), afectadas,
        )
        return afectadas
