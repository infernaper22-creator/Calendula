# UmamusumePS Native — Plan maestro de reescritura

**Fecha:** 20/12/2026. **Estado:** diseño aprobado como referencia de trabajo; implementación pendiente de finalizar fidelidad y correcciones. **Repositorio:** infernaper22-creator/Dedaleras (privado).

## 1. Objetivo y restricciones
Migrar el servidor Python a Rust nativo, con monolito modular, mínima distribución, consumo y latencia, código humano legible y mantenimiento sostenible. Preservar todas las funcionalidades, progreso, personalizaciones, Global y JP, motores Rust, panel y correcciones de fidelidad. No sacrificar comportamiento para optimizar. No iniciar la migración hasta finalizar las fases de fidelidad y arreglos pendientes. La base autorizada será el commit estable que se congele entonces, no necesariamente el estado de hoy.

Presupuesto objetivo: máximo 20% de la cuota semanal total para la reescritura; Medium como esfuerzo habitual máximo. El agente no puede medir ni garantizar porcentajes reales: el usuario verifica la cuota entre unidades pequeñas. Distribución orientativa: análisis 2%, implementación 11%, pruebas 4%, documentación 2%, reserva 1%. No fijar fechas sin inventario y benchmarks.

## 2. Base existente
Rutas verificadas: server/app (Python), server/race_engine_rs y server/race_exact_rs (Rust), server/tests, server/fixtures, server/data, admin_panel, plugin/hachimi_redirect, plugin/hachimi_fps_preserve, auto_update_master.py, master.mdb. Módulos grandes que requieren separación coherente: event_engine.py (~124 KB), training_formula.py (~81 KB), custom_support.py (~70 KB), epithets.py (~61 KB), epithet_conditions.py (~57 KB). Existen pruebas de Concert Theater, Trainer Notes, eventos, perfiles, SQLite, carreras y fidelidad. No asumir cobertura completa. Conservar ambas implementaciones de carreras hasta verificar sus responsabilidades y equivalencia.

## 3. Tamaño y rendimiento
Instalación local comunicada: 1,4 GB, de los cuales 1,2 GB corresponden a server/. GitHub no refleja todos los archivos locales ignorados. R0 debe medir distribución real por carpeta y categoría, distinguir fuente, build, runtime, datos obligatorios, caché y backups.
Objetivos preliminares, no garantías: instalación base <=350 MB (75% menos), preferentemente <=200 MB (85,7% menos), ideal <=100 MB (92,9% menos), excluyendo progreso acumulado, recursos opcionales y backups. Medir por separado Lite, Complete, ejecutable y datos regionales. RAM reposo 15–50 MB, activa 30–120 MB; CPU reposo cercana a 0%; arranque 1–3 s; p95 peticiones simples 1–10 ms y complejas 10–50 ms, excluyendo simulaciones largas. Definir equipo, carga, región y metodología antes de comparar; medir también p99, picos y estabilidad.
Eliminar Python y entornos virtuales de producción, no distribuir target/, integrar panel estático, evitar duplicados, separar fixtures imprescindibles de capturas e informes de desarrollo, descargar recursos bajo demanda, limitar caché y logs, retención de backups configurable, mantener master activo por región y eliminar obsoletos tras validar. No borrar archivos por tamaño sin verificar su función (ejemplo: carreras_global_stress.json ~20,7 MB).
Evitar bloqueos del runtime: I/O asíncrona, SQLite en trabajadores acotados, transacciones breves, consultas preparadas, simulaciones CPU en pool limitado, caché acotada, datos inmutables compartidos. Actualizaciones, calibraciones y panel no deben bloquear el juego. Perfiles Ligero, Equilibrado (predeterminado) y Rendimiento: ajustar hilos, caché y concurrencia sin cambiar fidelidad.
Prioridades: Windows x64 y Linux x64; Linux ARM64 alta; Windows ARM64 y macOS Intel/Apple Silicon secundarias; Raspberry Pi ARM64 objetivo; Android/Termux experimental. Validar compilación y ejecución, no prometer compatibilidad no probada.

## 4. Arquitectura y stack
Un proceso principal, sin microservicios ni servicios externos obligatorios. Rust estable, Cargo Workspace, Axum/Tokio, SQLite mediante Rusqlite, Serde/RMP-Serde, JSON, Tracing, Zstandard solo si beneficia, HTML/CSS/JS nativo, Markdown/MkDocs para documentación, Cargo Test y GitHub Actions. Dependencias mínimas justificadas. MkDocs solo herramienta de construcción, no requisito de producción.
Capas: HTTP -> protocolo/sesiones/seguridad -> adaptadores Global/JP -> servicios de juego -> persistencia/master. Panel y actualizador integrados. Núcleo común con diferencias regionales explícitas; no duplicar lógica.
Workspace propuesto: crates/{server,protocol,storage,master_data,region,configuration,career,scenario_engine,race_engine,race_exact,gameplay,customization,administration,updater}; web/{css,js,components,index.html}; resources/{schemas,rules,scenarios}; tests/{unit,integration,regression,fidelity,performance}; docs/{user,developer,agent}; tools/. Ajustar límites de crates a dependencias reales, sin fragmentación artificial. Gameplay incluye inventario, gacha, Team Trials, Trainer Notes, Bond, misiones, amigos, eventos, historias y desbloqueos.
Distribución: ejecutable nativo, config/, data/, master/, custom/, cache/, logs/, backups/, docs/. Lite: una región y datos imprescindibles; Complete: ambas regiones, panel y manual; Developer: fuentes, pruebas y herramientas. Misma fidelidad por región. Comparar perfiles release de velocidad y tamaño (LTO, strip, codegen-units); no usar panic=abort por defecto sin evaluar recuperación.

## 5. Calidad y legibilidad obligatorias
Código en inglés técnico descriptivo; documentación principal en español. Nombres de variables, tipos y funciones con significado (training_gain, support_bonus, final_gain), evitar letras arbitrarias salvo convenciones claras. Funciones con una responsabilidad, módulos cohesivos; revisar archivos de ~500–800 líneas sin imponer cortes artificiales. Constantes explicadas, errores tipados y gestionados, comentarios que expliquen el porqué, evitar duplicación y unsafe salvo justificación. Rustfmt, Clippy, pruebas de comportamientos críticos. Documentar interfaces públicas, entradas/salidas, dependencias, tablas, fórmulas y evidencia. Distinguir oficial confirmado, deducido, aproximado configurable y personalizado. No presentar ejemplos o TODO como funcionalidad implementada.

## 6. Career y motor universal de escenarios
Diseñar desde R1/R2 los contratos del motor, implementar en R4. Reutilizar entrenamiento, eventos, herencia, factores, inspiración, recursos, objetivos, carreras, rivales, bonificaciones, recompensas y condiciones. Definiciones JSON versionadas y validadas; intérprete limitado de reglas tipadas y operaciones conocidas, sin ejecución arbitraria; extensiones Rust para algoritmos inéditos. Cada escenario con definición, pruebas y documentación. Global reutiliza escenarios JP adaptando IDs, datos, disponibilidad y protocolo. JP puede incorporar combinaciones de reglas conocidas; mecánicas inéditas y lógica no presente en master requieren investigación. No garantizar automatización completa ni fidelidad de reglas desconocidas.

## 7. Actualizador
Diseñar desde el comienzo, completar en R8. Detectar versiones Global/JP, obtener datos accesibles y autorizados, comparar tablas/esquemas/registros, detectar contenido y efectos desconocidos, validar compatibilidad, ejecutar regresiones, publicar de forma atómica, conservar progreso/personalizaciones, rollback y limpieza de packs obsoletos tras verificar. Integrar controles e informes en el panel existente. No activar contenido incompatible silenciosamente ni provocar bloqueo del cliente. Automatizar personajes, outfits, cartas, banners y carreras compatibles; transferencias, historias, misiones y habilidades si reglas conocidas; escenarios JP->Global altamente automatizables, escenarios inéditos JP parcialmente. Informe accionable de nuevas tablas, efectos, condiciones y módulos necesarios.

## 8. Documentación persistente
Generarla y actualizarla en cada fase; R10 revisa completitud. Tres niveles:
- Agentes: AGENTS.md en raíz; docs/agent/{PROJECT_CONTEXT,CURRENT_STATE,ARCHITECTURE_MAP,ENDPOINT_INDEX,MODULE_INDEX,DATABASE_INDEX,FIDELITY_STATUS,KNOWN_ISSUES,DECISIONS,UPDATE_GUIDE}.md y systems/. Contexto compacto, índices de rutas y símbolos, estado verificable, evidencia, aproximaciones y próximos pasos. Consultar solo secciones pertinentes.
- Usuarios sin programación: manual HTML navegable y offline, generado con MkDocs, diseño limpio, buscador, navegación lateral, diagramas, ejemplos, pasos y glosario. Ayuda contextual desde panel cuando sea viable. Secciones: introducción, instalación por plataforma, conexión, configuración (cada opción), panel (cada menú/control), Career, carreras, Team Trials, gacha, inventario, eventos/historias/transferencias, Trainer Notes, Bond, Global/JP, actualizaciones, perfiles de rendimiento, backups/restauración, diagnóstico, FAQ y glosario. Explicar qué hace cada sistema, cómo usarlo, consecuencias de ajustes y solución de errores. Cubrir también sistemas restantes que se identifiquen en R0.
- Desarrolladores: arquitectura, interfaces públicas, diagramas de flujo, modelos y tablas, fórmulas, dependencias, compilación, pruebas, ejemplos y guías para añadir endpoints, escenarios, mecánicas, actualizar master e investigar diferencias oficiales. Registrar evidencia y limitaciones.
Mantener README, ROADMAP y CHANGELOG. Evitar duplicación y divergencia documental.

## 9. Fases y entregables
| Fase | Trabajo | Entrega |
|---|---|---|
| R0 | Congelar base estable tras fidelidad; inventario endpoints, datos, dependencias, tamaño, rendimiento, pruebas y cobertura | Commit de referencia, benchmarks, matriz de equivalencia y plan detallado |
| R1 | Workspace, HTTP, protocolo, seguridad, sesiones, configuración, errores y contratos del motor | Infraestructura Rust compatible |
| R2 | SQLite, migraciones, master, cachés, Global/JP | Persistencia funcional y conservación del progreso |
| R3 | Home, inventario, gacha, perfiles, amigos, misiones, recompensas | Menús generales operativos |
| R4 | Motor universal Career, escenarios, entrenamiento, eventos, herencia, factores, inspiración, veteranos | Career extensible y equivalente |
| R5 | Integrar y validar ambos motores Rust, Team Trials y calibración | Carreras equivalentes y estables |
| R6 | Trainer Notes, Bond, Concert Theater, historias, transferencias, desbloqueos y demás sistemas | Paridad funcional completa |
| R7 | Backend del panel, conservar UI y personalizaciones | Panel integrado |
| R8 | Actualizador y validación de contenido regional | Actualizaciones automatizadas compatibles |
| R9 | Tamaño, RAM, CPU, latencias, perfiles, compilación multiplataforma | Distribución optimizada |
| R10 | Validación integral, manual visual, referencia técnica y contexto IA | Native 1.0 |
Cada fase incluye pruebas, documentación, optimización básica, registro de cambios y checkpoint. No retirar Python hasta superar aceptación. No asumir que una fase parcial es una versión apta para sustituir producción.

## 10. Criterios de aceptación
- Inventario completo de funcionalidades y endpoints de la base; equivalencia verificada, incluyendo regresiones previas.
- Progreso, cuentas y personalizaciones preservados; migración ensayada sobre copias, backup y recuperación.
- Global y JP operativos; ambos motores de carreras y Team Trials validados; panel completo.
- Actualizador funcional y escenarios extensibles; fallos de compatibilidad explícitos.
- Reducción de tamaño, RAM y CPU demostrada con benchmarks reproducibles; latencias y estabilidad verificadas, no solo medias.
- Código legible, formato y análisis estático; pruebas unitarias, integración, regresión, fidelidad y rendimiento superadas.
- Documentación completa para usuarios, desarrolladores y agentes; procedimiento de recuperación.
- Pruebas reales de cliente cuando sean necesarias; no confundir compilación con fidelidad.
Objetivos numéricos sujetos a R0; si no se alcanzan, documentar causa, alternativas y aprobación antes de modificar el objetivo.

## 11. Git y metodología
Repositorio privado Dedaleras como fuente de verdad. main estable Python, rama native para migración, feature/* y fix/* temporales, PRs y revisión antes de integrar. Conservar referencia congelada y sincronizar correcciones relevantes durante la transición. No sobrescribir progreso ni archivos locales. Mantener fuera de Git credenciales, claves, capturas sin anonimizar, datos privados, cachés y builds; revisar también archivos ya versionados. Usar CI dentro de límites disponibles, pruebas reproducibles y fixtures anonimizados. Entregas pequeñas con commit, archivos, pruebas, decisiones y pendientes; no repetir investigaciones documentadas. No modificar sistemas ajenos sin evidencia. No prometer ejecución en segundo plano ni control automático de cuota.
## 12. Próxima acción
Finalizar fidelidad y arreglos pendientes; después iniciar R0 sobre el commit estable confirmado. Solicitar inventario local de tamaños y benchmarks si no se pueden obtener desde GitHub. Este documento es planificación, no certificación de implementación ni de rendimiento.
