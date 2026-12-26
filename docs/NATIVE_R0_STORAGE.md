# Native — R0: inicio y diagnóstico de almacenamiento

Fecha: 20/12/2026. El propietario confirma que fidelidad y correcciones han alcanzado un punto satisfactorio. Plan maestro: [NATIVE_MASTER_PLAN.md](NATIVE_MASTER_PLAN.md). Rama de trabajo: native. Base Git congelada para esta auditoría: f149645ce1573e4a4d3b6a9466ce56968d0c9cbf; main no se modifica. Confirmar que esta base contiene todos los cambios locales antes de migrar.

## Inventario comunicado por el propietario

- Instalación: ~1.400 MB, /server ~1.200 MB.
- server/data/custom_support/packs: 554,7 MB.
- server/race_extract_js/target/release: 201,3 MB (ruta comunicada; verificar si corresponde a race_exact_rs o a otra carpeta).
- server/.venv: 176,2 MB.
- Total de las tres: 932,2 MB (77,7% de /server), resto estimado 267,8 MB. Las unidades y el resto son aproximados; confirmar con tamaños lógicos en bytes. No equiparar artefactos de compilación con binarios necesarios en producción.

## Hallazgo verificado en el código de la base

server/app/custom_support.py: publish() (992–1175) genera un directorio identificado por SHA-256 de la definición, realiza un backup SQLite completo del master base a master.pending, aplica personalizaciones, verifica integridad, renombra a master.mdb y genera PNG. Cada revisión contiene una copia materializada; los cambios pequeños pueden crear otra copia completa. Existe reutilización cuando el mismo digest ya está materializado, no eliminación sistemática. definitions.sqlite3 mantiene definiciones, manifiestos de revisiones, configuración, auditoría y sesiones/capacidades. rebase_if_needed() (1178–1207) vuelve a publicar cuando cambia la base o esquema. activate() (1210–1218) permite activar revisiones existentes. use_pack()/connection() (234–276) abren por digest; pin_career() (1374–1386) persiste referencias; también existen capacidades/sesiones y tareas en curso. Por ello no es seguro borrar indiscriminadamente packs antiguos. Falta enumerar TODAS las referencias persistentes y activas y validar los recursos locales.

## Propuesta para infraestructura de almacenamiento
1. Conservar configuración/definiciones, master base por región y manifiestos como fuente recuperable; separar datos regenerables de datos irreemplazables.
2. Materializar únicamente revisiones necesarias, conservar versiones activas/referenciadas y un rollback configurable; publicar de forma atómica y verificar integridad/hash. No borrar revisiones activas, con sesiones, trabajos, referencias persistentes o lectores abiertos. Considerar conservación de bases antiguas si son necesarias para reconstrucción exacta.
3. Auditar duplicados exactos en recursos; almacenar archivos propios idénticos por hash si resulta útil. No asumir que bases con cambios pequeños tienen hash idéntico. Compresión en almacenamiento frío solo si los datos pueden restaurarse exactamente; no comprimir DB activa si perjudica latencia.
4. Implementar recolección de basura primero como simulación, con bloqueo interproceso, verificación de referencias, transacción/publicación segura, pruebas de caídas y rollback antes de permitir eliminación; no borrar datos existentes en R0.
5. Distribuir solo ejecutables release necesarios, no target/release completo. Eliminar .venv del paquete Native una vez no dependa de Python. Medir tamaños reales antes/después, incluyendo picos durante actualización.

## Acción local de medición (no destructiva)
Desde la raíz del proyecto, con servidor detenido y en la rama native (o copiar solo tools/native_storage_audit.py):
```powershell
python tools/native_storage_audit.py --root server --hash-packs
```
El script de desarrollo usa solo biblioteca estándar. Reporta bytes lógicos, categorías, directorios principales, cantidad de packs y masters por región y duplicados exactos agregados. No modifica archivos; revise etiquetas de directorios antes de compartir. Sin --hash-packs se evita leer el contenido para el cálculo SHA-256. No comparte claves ni bases de datos.
Comprobación de script realizada con árbol sintético local: tamaños, conteos, duplicados por región, exclusión de enlaces, ejecución con/sin hash. No ejecutado sobre instalación real.

## Estado y siguientes pasos
- [x] Autorización del propietario para comenzar.
- [x] Base Git identificada y rama creada.
- [x] Inventario preliminar y diagnóstico estático del almacenamiento.
- [x] Script de medición de disco preparado y probado sobre caso sintético.
- [ ] Confirmar que main incluye los últimos cambios locales.
- [ ] Obtener informe local de almacenamiento (incluido root completo si se necesita).
- [ ] Auditar todas las referencias antes de diseñar limpieza.
- [ ] Medir proceso actual: RAM reposo/carga, CPU, arranque, p95/p99 y latencia durante tareas largas; documentar equipo y carga.
- [ ] Completar inventario de infraestructura, dependencias, contratos propios, pruebas y documentación.
- [ ] Implementar infraestructura Rust genérica y migración de almacenamiento/configuración en siguientes unidades; no recrear lógica, assets ni niveles de un juego propietario.
No se ha cambiado el servidor operativo, ni borrado archivos, ni implementado aún el runtime Rust. Cuota objetivo del plan: <=20% semanal, verificada por el propietario entre unidades; consumo real no visible para el agente.
