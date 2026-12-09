# Decisiones y supuestos

> Plantilla a completar por el candidato. Con 4 horas de presupuesto, esta bitácora pesa tanto como el código.

## 1. Supuestos

| # | Supuesto | Motivo |
|---|---|---|
| 1 | Un snapshot completo trae 1080 combinaciones tienda-artículo. | Es el volumen que indica el enunciado (§2.1) y el que traen todos los snapshots sanos de la data entregada. No sale del catálogo: 18 tiendas × 120 artículos = 2160, pero cada tienda maneja 60 artículos. Queda en `config.yaml` (`combinaciones_esperadas`) para cambiarlo sin tocar código. |
| 2 | Si una llave se repite dentro de un archivo, la fila válida es la de `fecha_actualizacion` mayor. | Es el único campo que indica qué versión es más nueva. En el snapshot de 08:30 las 200 repetidas son idénticas, así que el criterio no cambia el resultado, pero sí cubre el caso de duplicados con diferencias. |
| 3 | Los cortes de ventas son acumulados: cada uno trae todo el día hasta esa hora, con posibles correcciones. | Lo dice el enunciado (§2.2). Por eso la carga es upsert y no inserción simple. |

## 2. Decisiones técnicas

Las tres que el evaluador va a buscar sí o sí:

| # | Decisión | Alternativas | Motivo |
|---|---|---|---|
| 1 | Ventas que llegan tarde: a qué `sk_fecha` se asignan. **Decisión:** al día en que ocurrió la venta (`sk_fecha` sale de `fecha_hora`), no al día del archivo. Una venta del lunes 23:50 que llega en el corte del martes 08:00 queda en el lunes. | a) Asignarla al día del archivo (el martes). b) Descartar las ventas que llegan tarde. c) Guardarlas en una tabla aparte y conciliarlas después. | Lo importante es que la venta de cada día sea real: con a) el lunes queda corto y el martes inflado, y con b) se pierde dinero que sí se vendió. **Impacto en KPIs:** el total del día anterior puede cambiar cuando llegan los primeros cortes del día siguiente, así que el día se da por cerrado recién después del corte de las 08:00 o se recalculan sus KPIs. La carga es por upsert sobre `(id_transaccion, linea)`, así que esto no genera duplicados. |
| 2 | Snapshot de inventario incompleto: qué hago con él. **Decisión:** se descarta completo. `VerificarSnapshotCompleto` cuenta las combinaciones tienda-artículo *distintas* (no filas, para que los duplicados no lo disfracen de completo) y, si son menos de las esperadas, lanza error: no se carga nada y la ejecución queda en `FALLO` en `etl.ejecucion` con el motivo ("llegaron 648 de 1080"). Verificado con el snapshot de 07:30. | a) Cargarlo parcial. b) Cargarlo y marcar la ejecución como degradada. | Un snapshot a medias es peor que no tenerlo: las tiendas que faltan parecerían sin inventario, y el cierre del día toma el último snapshot, así que un parcial podría terminar como inventario oficial del día y disparar transferencias falsas. Descartarlo no pierde información: el siguiente snapshot llega en 30 minutos y el cierre usa el último válido. b) además exigiría cambiar el `CHECK` de `etl.ejecucion`, que solo admite `EN_CURSO`, `EXITO` y `FALLO`. |
| 3 | Unidades disponibles negativas: rechazo o trunco a cero. **Decisión:** se rechaza la fila con la regla `unidades_disponibles_no_negativa`; queda en `etl.rechazo` con ese motivo. | a) Truncar a cero. b) Cargarla tal cual. | No se pueden tener unidades negativas en una tienda: es un error del origen. Truncar a cero lo esconde y además inventa un dato (no sabemos si son 0). Rechazar lo deja registrado para investigarlo. **Costo:** esa combinación falta en ese snapshot. Si hay muchas, `max_reject_ratio` (5%) hace fallar la ejecución completa. |

## 3. Fuera de alcance

| # | Pendiente | Cómo lo abordaría |
|---|---|---|
| 1 | Estado "degradado" para ejecuciones que cargan con problemas menores. | Agregar `DEGRADADO` al `CHECK` de `etl.ejecucion` y una alerta en el orquestador. |
| 2 | El número esperado de combinaciones es fijo (1080). | Derivarlo del último snapshot válido o de una tabla de surtido tienda-artículo, para que se ajuste solo si cambia el surtido. |
| 3 | Recalcular los KPIs del día anterior cuando llegan ventas tardías. | Refrescar las vistas de KPIs del día anterior después del corte de 08:00 (se conecta con la orquestación del punto 3.3). |
| 4 | Pruebas automáticas de los flujos (hoy solo existen las de `cleaners`). | Pruebas de integración contra la base de Docker: cargar los cortes, repetir uno y comparar la huella md5 de la tabla, como en la verificación manual. |
