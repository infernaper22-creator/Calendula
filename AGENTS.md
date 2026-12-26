# Contexto para trabajar en Calendula

- Fuente de verdad: código actual de este repositorio. Antes de analizar o editar, leer `docs/agent-context/README.md` y `docs/agent-context/FUNCTION_INDEX.md`.
- Consultar únicamente el símbolo, módulo o ruta pertinente con `docs/agent-context/query_index.py`; usar el índice de llamadas y tests como orientación estática. Verificar las líneas contra el blob/HEAD y leer la implementación antes de cambiarla. No cargar todo el índice en el contexto.
- Global y JP comparten lógica y tienen transportes/datos distintos. No mezclar regiones, no modificar progreso real ni recursos del usuario. Mantener compatibilidad y controles de acceso.
- No afirmar paridad a partir de presencia de endpoints o de resultados de análisis estático. Registrar evidencia, región, versión y pruebas realmente ejecutadas; actualizar el índice al cambiar la fuente.
