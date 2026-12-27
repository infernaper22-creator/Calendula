# Índice granular de Calendula (lectura bajo demanda)

**Fuente congelada:** `68d7aa50d2a7b07d9e2b32af3c0d6fd459dbd761`, rama main. Es un análisis estático del código, no una certificación de paridad con un cliente ni con otro servidor. El funcionamiento Global y JP es confirmado por el propietario; no se han ejecutado los clientes en esta auditoría.

**Actualización incremental JP (base `da1448f`):** se actualizaron las fichas y referencias afectadas de `trainer_notes_experiment.py` y su prueba. La referencia congelada sigue siendo la del índice completo; no se ha regenerado el resto del árbol. El ajuste automático de `load/index` JP se documenta en [CONFIG_GUIDE_JP.md](../../server/CONFIG_GUIDE_JP.md#login-resource-metadata). Validación focalizada: 9 pruebas con SQLite temporal y módulos no pertinentes sustituidos; no se ejecutó el login integral con cuentas reales ni el cliente JP.

**Diagnóstico JP de retratos (base `7b515b9`):** se incorporan fichas y referencias de `jp/card_diagnostics.py`, su prueba y el punto de observación de `jp/server.py`. El índice completo conserva su referencia congelada. El diagnóstico es optativo, de sólo lectura y no constituye una corrección visual. Cinco pruebas focalizadas con SQLite temporal y el esquema de login JP versionado superadas; no se ejecutó el cliente. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#diagnose-blank-portraits-opt-in).

**Corrección de metadatos de cartas JP (base `4cfa1d7`):** se actualizan fichas de `card_metadata.py`, `handlers/load.py`, `handlers/gacha.py`, `handlers/shop.py`, `admin_panel/ops/umas.py` y la prueba focalizada; se remapean referencias inversas y rutas afectadas. El índice completo conserva su referencia congelada y no se regeneran fichas de funciones ajenas. Reparación idempotente sobre cartas ya poseídas, sin alterar su rareza, talento o progreso, y solo JP. Validación: 14 pruebas focalizadas (incluidas las 5 de diagnóstico); sin cliente real. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#jp-owned-card-metadata-repair-2026-12-26).

**Panel JP (base `16e46bd`):** se actualizan fichas del potencial regional, normalización de login, panel/catálogos/etiquetas, gacha, adaptador JP, importador de imágenes y launcher, con referencias inversas y rutas afectadas. El índice completo conserva su referencia congelada; no se regeneran fichas ajenas. 18 pruebas focalizadas superadas (4 nuevas y 14 anteriores); sin cliente real ni descarga real de artwork. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#jp-panel-per-card-potential-english-labels-and-banner-selection).

**Regresiones panel JP (base `92335bd`):** fichas de límites regionales y diagnóstico, panel de cartas/banners, importador local, selector Scout y límite de respuesta final, launcher y pruebas actualizadas; referencias inversas y rutas remapeadas. 24 pruebas focalizadas sobre SQLite sintético y pruebas JP anteriores. No se verificó el master local real, el cliente ni una fuente remota JP de imágenes. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#jp-panel-per-card-potential-english-labels-and-banner-selection).

**Banners JP y diagnóstico de conexión (base `42569ae`):** se actualizan fichas del importador regional, launcher y pruebas, con remapeo de llamadas y referencias afectadas. Master JP versionado verificado en modo de solo lectura (276 límites válidos y 579 asociaciones de imagen); URL de GameTora confirmada con PNG de ejemplo. 32 pruebas focalizadas superadas, incluido HTTPS local con certificado temporal y aislamiento Global. La causa de la dependencia de Fiddler en el cliente sigue sin confirmarse; el diagnóstico es de solo lectura. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#jp-direct-https-diagnosis-fiddler-classic).

**Transporte JP (base `769e7e5`):** se actualizan fichas del lector de configuración, resumen redaccionado del log, observación HTTP JP (ASGI y side channel) y sus pruebas. 40 pruebas focalizadas superadas; el cliente Windows y Fiddler no se ejecutaron. No se modifican hooks, TLS ni transporte de juego. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#client-side-transport-follow-up-2026-12-27-base-769e7e5).

**Confianza TLS JP (base `ac1e0b7`):** se actualizan fichas del diagnóstico TLS explícito/predeterminado, prueba nativa de Windows, resumen de fallos del hook y pruebas. 43 pruebas focalizadas superadas; negociación nativa probada mediante mocks, no Windows real. El hook y los mecanismos de seguridad del cliente no se modifican. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#tls-trust-follow-up-2026-12-27-base-ac1e0b7).

**PKI local JP (base `63974ee`):** se incorporan fichas de `server/jp_local_tls.py`, selección y diagnóstico del launcher y pruebas. 47 pruebas focalizadas superadas, incluido HTTPS real con CA/hoja locales y aislamiento; operaciones de Windows simuladas. El alta/reversión de la CA es explícita, no se modifica la DLL ni el protocolo. Ver [guía JP](../../server/CONFIG_GUIDE_JP.md#explicit-jp-windows-local-tls-setup-2026-12-27-base-63974ee).

## Uso mínimo (agentes y desarrolladores)

1. Leer [README.md](README.md) y [coverage.json](index/coverage.json); comprobar si los blobs fuente cambiaron desde el commit base. Un commit solo documental no invalida el índice.
2. Buscar el módulo, endpoint o símbolo con el consultor local (`query_index.py`). En GitHub sin checkout, consultar los fragmentos `index/modules*.jsonl` o `index/routes*.jsonl`, después únicamente el JSONL del módulo indicado. Cada línea representa una función/método (incluye privados, estáticos, async y funciones anidadas con nombre). Usar el número de línea para abrir el código fuente, no cargar un archivo enorme entero.
3. Antes de editar, revisar función afectada, llamadas resueltas, callers directos, claves de estado/configuración/tablas candidatas y pruebas referenciadas. Seguir las dependencias necesarias, no toda la jerarquía. Verificar cualquier llamada dinámica y adaptadores Global/JP en código.
4. Después de editar, ejecutar las pruebas pertinentes sobre copia aislada; actualizar el índice si cambia una fuente. No modificar datos reales, credenciales, recursos del cliente ni guardados.

```powershell
python docs/agent-context/query_index.py --route single_mode/finish --exact --impact
python docs/agent-context/query_index.py --path server/app/state.py --symbol save_state --exact --impact
python docs/agent-context/query_index.py --path note_archive --modules
python docs/agent-context/query_index.py --symbol handle_index --path team_stadium --impact
```

## Esquema de cada ficha (JSONL)

- `symbol`, `line`, `end`, `sig`, `kind`: nombre cualificado y límites, parámetros/anotaciones (valores por defecto omitidos deliberadamente), sync/async. Duplicados se distinguen por línea.
- `purpose`, `purpose_source`: primer párrafo del docstring (si existe), o indicio generado a partir de llamadas/retornos directos. No es una descripción semántica revisada manualmente de cada algoritmo. Docstrings pueden quedar desactualizados; manda el cuerpo.
- `body_sha256`: huella del AST de la definición. El índice de módulos contiene el blob Git exacto para verificar que las líneas corresponden a la fuente.
- `returns`, `raises`, `decorators`: expresiones de retorno y excepciones explícitas observadas; no son contratos completos ni garantías de tipos efectivos.
- `calls`, `resolved_calls`: llamadas sintácticas directas; las resueltas apuntan a `ruta:línea`. Las llamadas por despacho dinámico, variables, callbacks, herencia, alias locales y efectos indirectos pueden no resolverse o generar candidatos ambiguos. `callers*.jsonl` es la relación inversa de las resueltas.
- `reads`, `writes`, `effects`, `config`, `tables`: accesos y mutaciones candidatas, consultas SQL literales y efectos observables por patrón. No son un análisis de flujo de datos exhaustivo; ausencia no prueba pureza. Puede haber falsos positivos (p. ej. mutación de contenedor local vs persistencia real).
- `routes`: decoradores explícitos. `routes*.jsonl` añade mapas literales y alias de escenarios deducidos del registro; no sustituye la resolución en runtime ni prueba que una ruta esté habilitada en una región. Rutas sin target resuelto requieren abrir fuente.
- `test_refs`: referencias directas detectadas en funciones de prueba, no cobertura real ni resultado. `parity: not-verified` es deliberado para todas las fichas; ausencia de referencia directa no significa ausencia de pruebas indirectas.

## Alcance y límites

- Inventario exhaustivo de **definiciones Python con nombre** (AST) de las fuentes versionadas de runtime, panel, herramientas y pruebas. Lambdas anónimas, símbolos creados dinámicamente y código fuera de Git no forman parte del recuento.
- `auxiliary*.jsonl`: índice auxiliar **léxico** de candidatos Rust/JavaScript (motores y panel/plugin); no es un inventario AST exhaustivo ni contiene fichas semánticas equivalentes. Revisar archivos fuente cuando se trabaje en esas capas.
- No se importó ni ejecutó código de la aplicación para construir el índice. No se descargaron datos, fixtures, imágenes, música ni partidas. Los hashes verifican identidad del código recibido, no la corrección del comportamiento.

## Verificación de paridad funcional (100% como criterio, no como estado actual)

Para cada funcionalidad, por separado en Global y JP: registrar versión cliente/master, ruta y símbolo, contrato de entrada/salida, estado previo/posterior, efectos y dependencias, casos válidos, rechazo, límites, reintento, persistencia/reinicio, concurrencia, migración y pruebas de regresión. Comparar con la referencia autorizada (servidor Python estable o requisitos propios); usar evidencia real del cliente solo cuando esté disponible y autorizada. Identificar fallback, aproximaciones y stubs; nunca equivaler un éxito vacío con comportamiento implementado. Marcar `verified` exclusivamente con resultado reproducible, commit, región y condiciones. Una ruta registrada y un test existente no demuestran paridad. Cualquier diferencia pendiente deja el sistema como parcial/no comprobado.

## Regeneración

Desde raíz de un checkout limpio, Python 3.12+ (solo biblioteca estándar):

```powershell
python docs/agent-context/build_index.py --root . --out .context-index-new --ref (git rev-parse HEAD)
```

El generador se niega a sobreescribir un directorio no vacío. Comprobar `coverage.json` sin errores, comparar número de archivos/definiciones, revisar fichas y reemplazar exclusivamente `docs/agent-context/index/` por la salida nueva. Actualizar la referencia de este documento. No incluir datos/recursos; el programa usa exclusivamente fuentes rastreadas por Git. En un checkout modificado, consignar la revisión de trabajo: las huellas individuales describen el contenido real leído.
