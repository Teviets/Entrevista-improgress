"""Flujos orquestados con Prefect.

`flujo_catalogos` está IMPLEMENTADO y FUNCIONA como referencia: muestra
reintentos, paso de parámetros y encadenamiento de tareas. Los flujos de
ventas, inventario y cierre son tu entregable.

Si prefieres Airflow, Dagster u otra herramienta, mueve la implementación y
justifica la elección en docs/ORQUESTACION.md.
"""
from __future__ import annotations

import logging
from datetime import datetime

import pendulum
from prefect import flow, get_run_logger, task
from prefect.runtime import flow_run

from src.config.settings import PROJECT_ROOT, source_config
from src.pipelines import dimensiones, inventario, kpis, ventas
from src.transformers.generic import SnapshotIncompleto
from src.utils.db import connection


def _hoy_compacto() -> str:
    return datetime.now().strftime("%Y%m%d")


# ---------------------------------------------------------------------------
# IMPLEMENTADO — referencia
# ---------------------------------------------------------------------------
@task(retries=3, retry_delay_seconds=60, task_run_name="dim-articulo-{fecha_archivo}")
def cargar_dim_articulo(fecha_archivo: str) -> dict:
    return dimensiones.dim_articulo(fecha_archivo).run()


@task(retries=3, retry_delay_seconds=60, task_run_name="dim-tienda-{fecha_archivo}")
def cargar_dim_tienda(fecha_archivo: str) -> dict:
    return dimensiones.dim_tienda(fecha_archivo).run()


@flow(name="etl-catalogos", log_prints=True)
def flujo_catalogos(fecha_archivo: str | None = None) -> None:
    """Refresca las dimensiones. Debe correr ANTES de los hechos del día."""
    fecha_archivo = fecha_archivo or _hoy_compacto()
    logger = get_run_logger()
    art = cargar_dim_articulo(fecha_archivo)
    tie = cargar_dim_tienda(fecha_archivo)
    logger.info("Catálogos al día: articulos=%s tiendas=%s", art, tie)


# ---------------------------------------------------------------------------
# Ventas, inventario, cierre y backfill
# ---------------------------------------------------------------------------
# Las decisiones (concurrencia, reintentos, alertas, backfill) están
# sustentadas en docs/ORQUESTACION.md.

ZONA = "America/Guatemala"
CORTES_VENTAS = ("0800", "1400", "2000")


def _momento_programado() -> pendulum.DateTime:
    """Hora local para la que se PROGRAMÓ la ejecución (no la hora actual).

    Si una ejecución arranca tarde (por ejemplo, esperando a que termine la
    anterior), igual procesa el corte/snapshot que le tocaba. En una ejecución
    manual es la hora en que se lanzó.
    """
    return flow_run.scheduled_start_time.in_tz(ZONA)


def _fecha(momento: pendulum.DateTime) -> str:
    return momento.format("YYYY-MM-DD")


def _alertar(flow, flow_run_, state) -> None:
    """Hook de fallo de los flujos: deja una línea ALERTA en el log.

    En producción esto se conecta a una automatización de Prefect (Slack /
    correo). Aquí se deja el punto único donde se engancharía.
    """
    logging.getLogger("etl.alertas").error(
        "ALERTA flujo=%s ejecucion=%s parametros=%s estado=%s: %s",
        flow.name, flow_run_.name, flow_run_.parameters, state.name, state.message,
    )


def _reintentar_salvo_snapshot_incompleto(task_, task_run, state) -> bool:
    """Un snapshot incompleto no se reintenta: el archivo seguiría igual.

    Los demás errores (archivo que aún no llega, base caída) sí se reintentan.
    """
    try:
        state.result()
    except SnapshotIncompleto:
        return False
    except Exception:
        return True
    return True


@task(task_run_name="verificar-catalogos")
def verificar_catalogos() -> bool:
    """¿Corrieron hoy con éxito dim_articulo y dim_tienda?

    No bloquea: solo avisa. Un código que todavía no está en el catálogo se
    rechaza a etl.rechazo, y como los cortes son acumulados, el corte
    siguiente lo vuelve a intentar con el catálogo ya al día. Si los
    huérfanos superan max_reject_ratio, la carga falla y salta la alerta.
    """
    logger = get_run_logger()
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT count(DISTINCT flujo) FROM etl.ejecucion
                WHERE flujo IN ('dim_articulo', 'dim_tienda')
                  AND estado = 'EXITO'
                  AND (iniciado_en AT TIME ZONE %s)::date = (now() AT TIME ZONE %s)::date""",
            (ZONA, ZONA),
        )
        al_dia = cur.fetchone()[0] == 2
    if not al_dia:
        logger.warning(
            "Los catálogos no se han cargado hoy: los códigos nuevos irán a "
            "cuarentena hasta el siguiente corte"
        )
    return al_dia


@task(retries=3, retry_delay_seconds=60, task_run_name="ventas-{fecha}-{corte}")
def cargar_ventas_corte(fecha: str, corte: str) -> dict:
    return ventas.ventas_intradia(fecha, corte).run()


@task(
    retries=3,
    retry_delay_seconds=120,
    retry_condition_fn=_reintentar_salvo_snapshot_incompleto,
    task_run_name="inventario-{fecha}-{hora}",
)
def cargar_inventario_snapshot(fecha: str, hora: str) -> dict:
    return inventario.inventario_intradia(fecha, hora).run()


@task(retries=2, retry_delay_seconds=300, task_run_name="cierre-{fecha}")
def cerrar_dia(fecha: str) -> None:
    inventario.cerrar_inventario_dia(fecha)


@task(retries=2, retry_delay_seconds=60, task_run_name="refrescar-kpis")
def refrescar_capa_kpis() -> list[str]:
    return kpis.refrescar_kpis()


@flow(name="etl-ventas-intradia", timeout_seconds=15 * 60, on_failure=[_alertar])
def flujo_ventas(fecha: str | None = None, corte: str | None = None) -> dict:
    """Carga un corte de ventas y refresca los KPIs.

    Programado a las 08:15, 14:15 y 20:15: el corte sale de la hora
    programada (08 -> '0800'). Para un reproceso se pasan fecha y corte.
    """
    momento = _momento_programado()
    fecha = fecha or _fecha(momento)
    corte = corte or f"{momento.hour:02d}00"
    if corte not in CORTES_VENTAS:
        raise ValueError(f"corte {corte!r} no válido; se espera uno de {CORTES_VENTAS}")

    verificar_catalogos()
    metricas = cargar_ventas_corte(fecha, corte)
    refrescar_capa_kpis()
    return metricas


@flow(name="etl-inventario-intradia", timeout_seconds=20 * 60, on_failure=[_alertar])
def flujo_inventario(fecha: str | None = None, hora: str | None = None) -> dict:
    """Carga un snapshot de inventario.

    Programado a los :05 y :35 de cada hora: procesa el snapshot de la media
    hora programada (07:35 -> '0730'). No refresca KPIs: los de inventario
    salen del cierre diario, que no cambia hasta que corre flujo_cierre.
    """
    momento = _momento_programado()
    fecha = fecha or _fecha(momento)
    hora = hora or f"{momento.hour:02d}{0 if momento.minute < 30 else 30:02d}"
    return cargar_inventario_snapshot(fecha, hora)


@flow(name="etl-cierre-diario", timeout_seconds=30 * 60, on_failure=[_alertar])
def flujo_cierre(fecha: str | None = None) -> None:
    """Cierre de inventario del día ANTERIOR + refresco de los KPIs.

    Programado a las 00:15: el último snapshot del día (23:30) ya terminó.
    """
    fecha = fecha or _fecha(_momento_programado().subtract(days=1))
    cerrar_dia(fecha)
    refrescar_capa_kpis()


@flow(name="etl-backfill-dia", on_failure=[_alertar])
def flujo_backfill_dia(fecha: str) -> dict:
    """Reprocesa un día completo: 3 cortes de ventas, todos sus snapshots, el
    cierre y el refresco de KPIs. Es seguro repetirlo: todas las cargas son
    idempotentes (upsert / cierre idempotente).

    Un snapshot incompleto se salta (se descarta, como en la carga normal) y
    el cierre toma el último válido. Cualquier otro fallo hace fallar el
    backfill al final, después de intentar todo lo demás.
    """
    logger = get_run_logger()
    fecha_archivo = fecha.replace("-", "")
    fallos: list[str] = []
    descartados: list[str] = []

    for corte in CORTES_VENTAS:
        estado = cargar_ventas_corte(fecha, corte, return_state=True)
        if estado.is_failed():
            fallos.append(f"ventas {corte}: {estado.message}")

    patron = source_config("fct_inventario_intradia")["path_pattern"]
    archivos = sorted(PROJECT_ROOT.glob(patron.format(fecha_archivo=fecha_archivo, hora="*")))
    for ruta in archivos:
        hora = ruta.stem.rsplit("_", 1)[-1]
        estado = cargar_inventario_snapshot(fecha, hora, return_state=True)
        if estado.is_failed():
            error = estado.result(raise_on_failure=False)
            destino = descartados if isinstance(error, SnapshotIncompleto) else fallos
            destino.append(f"inventario {hora}: {estado.message}")

    cerrar_dia(fecha)
    refrescar_capa_kpis()

    resumen = {"fecha": fecha, "snapshots": len(archivos), "descartados": descartados, "fallos": fallos}
    logger.info("Backfill %s", resumen)
    if fallos:
        raise RuntimeError(f"Backfill {fecha} con fallos: {fallos}")
    return resumen
