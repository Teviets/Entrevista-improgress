"""Refresco de la capa de consumo de KPIs (schema analytics).

Refresca todas las vistas materializadas del schema `analytics`, así no hay
que tocar este código cada vez que se agrega un objeto a la capa de KPIs.

  · Si la vista tiene un índice único se usa REFRESH ... CONCURRENTLY: el
    dashboard puede seguir leyéndola mientras se recalcula.
  · Si no lo tiene, se hace un REFRESH normal (bloquea lecturas un momento).
  · Se refrescan en orden de nombre. Si una vista depende de otra, nómbralas
    para que la base quede primero (por ejemplo, prefijo 01_, 02_).
"""
from __future__ import annotations

from src.utils.db import connection
from src.utils.logger import get_logger

logger = get_logger(__name__)

SCHEMA_KPIS = "analytics"

_SQL_VISTAS = """
    SELECT m.matviewname,
           EXISTS (
               SELECT 1
                 FROM pg_index i
                 JOIN pg_class c ON c.oid = i.indrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = m.schemaname
                  AND c.relname = m.matviewname
                  AND i.indisunique
           ) AS tiene_indice_unico
      FROM pg_matviews m
     WHERE m.schemaname = %s
     ORDER BY m.matviewname
"""


def refrescar_kpis() -> list[str]:
    """Refresca las vistas materializadas de analytics. Devuelve sus nombres."""
    refrescadas: list[str] = []
    with connection() as conn:
        conn.autocommit = True  # CONCURRENTLY no puede ir dentro de una transacción
        with conn.cursor() as cur:
            cur.execute(_SQL_VISTAS, (SCHEMA_KPIS,))
            vistas = cur.fetchall()
            for nombre, concurrente in vistas:
                modo = "CONCURRENTLY " if concurrente else ""
                cur.execute(f'REFRESH MATERIALIZED VIEW {modo}{SCHEMA_KPIS}."{nombre}"')  # noqa: S608
                refrescadas.append(nombre)
                logger.info("Refrescada %s.%s%s", SCHEMA_KPIS, nombre, " (concurrente)" if modo else "")

    if not refrescadas:
        logger.warning("No hay vistas materializadas en %s; nada que refrescar", SCHEMA_KPIS)
    return refrescadas
