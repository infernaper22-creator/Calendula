UmamusumePS - Validador de consistencia de eventos

Archivo añadido:
  tools/validate_event_runtime.py

Uso en Windows (desde la carpeta raíz del servidor):
  python tools\validate_event_runtime.py --master "RUTA\A\master.mdb" --config server\client_config.json

El programa es de solo lectura. No modifica master.mdb, client_config.json ni el progreso de las cuentas.

Comprueba para los IDs configurados:
- Story Event: fila principal, misiones, recompensas por puntos y episodios.
- Transfer Event: fila principal, detalles y recompensas asociadas.
- Limited Shop: todos los grupos de premios requeridos por item_lineup_value y referencias a item_exchange.
- Advierte cuando un evento se fuerza fuera de su ventana temporal.

Código de salida:
  0 = consistencia estructural correcta (puede haber advertencias temporales).
  1 = faltan datos o hay referencias rotas.

Importante: una validación correcta no demuestra que el cliente pueda abrir y completar
el evento. Esa comprobación requiere una prueba real en Global 1.36.0.
