# Decisiones y supuestos

> Plantilla a completar por el candidato. Con 4 horas de presupuesto, esta bitácora pesa tanto como el código.

## 1. Supuestos

| # | Supuesto | Motivo |
|---|---|---|
| 1 | | |

## 2. Decisiones técnicas

Las tres que el evaluador va a buscar sí o sí:

| # | Decisión | Alternativas | Motivo |
|---|---|---|---|
| 1 | Ventas que llegan tarde: a qué `sk_fecha` se asignan. **Decisión:** al día en que ocurrió la venta (`sk_fecha` sale de `fecha_hora`), no al día del archivo. Una venta del lunes 23:50 que llega en el corte del martes 08:00 queda en el lunes. | a) Asignarla al día del archivo (el martes). b) Descartar las ventas que llegan tarde. c) Guardarlas en una tabla aparte y conciliarlas después. | Lo importante es que la venta de cada día sea real: con a) el lunes queda corto y el martes inflado, y con b) se pierde dinero que sí se vendió. **Impacto en KPIs:** el total del día anterior puede cambiar cuando llegan los primeros cortes del día siguiente, así que el día se da por cerrado recién después del corte de las 08:00 o se recalculan sus KPIs. La carga es por upsert sobre `(id_transaccion, linea)`, así que esto no genera duplicados. |
| 2 | Snapshot de inventario incompleto: qué hago con él | | |
| 3 | Unidades disponibles negativas: rechazo o trunco a cero | | |

## 3. Fuera de alcance

| # | Pendiente | Cómo lo abordaría |
|---|---|---|
| 1 | | |
