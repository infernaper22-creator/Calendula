# Calendula — mapa de contexto compacto (Python Global + JP)

> Fuente: `infernaper22-creator/Calendula`, rama `main`, commit inspeccionado `e532eee66720ab95bf6b669d0ee650c552cc268a` (2026-12-26). **Índice de arquitectura, no auditoría exhaustiva de todas las funciones.** Código siempre prevalece. Si HEAD cambia, actualizar índice antes de usarlo.

## Índice granular disponible

Consulta [FUNCTION_INDEX.md](FUNCTION_INDEX.md) y [coverage.json](index/coverage.json). Utiliza `query_index.py` para resolver un símbolo, endpoint o sus llamadas sin leer el repositorio completo. El índice automático de definiciones Python está completo para su snapshot; paridad funcional no certificada.

## Lectura mínima para cualquier agente
1. Leer este archivo y confirmar HEAD. Leer **solo** el archivo del subsistema que se va a intervenir; no consumir todo el repositorio.
2. Global: `server/app/main.py` (FastAPI, transporte `crypto.py`); JP: `server/app/jp/server.py` (FastAPI, `jp/transport.py`/sesión/forma JP). Ambos llaman `server/app/dispatch.py` para lógica compartida.
3. Enrutamiento: `dispatch.HANDLERS` > `handlers/registry.py` (autoregistro de 26 módulos) > fixture Global (`fixtures.py`) > éxito vacío; JP no usa fixtures Global. Rutas de escenarios se aliasan desde `single_mode/*` mediante `dispatch._install_scenario_routes()`; los escenarios pueden añadir `extra_endpoints()`.
4. Persistencia: `state.py` por visor, `accounts.py` para cuentas/bloqueos/SID, `session.py` para sesión. `region.py`: Global `server/data/`, JP `server/data/jp/`; nunca compartir guardados. `master_data.py` para catálogos y `config.py` para configuración.
5. Contrato: handlers reciben `payload: dict` y devuelven sobre `{response_code,data_headers,data}`. `dispatch` aplica validaciones, mantenimiento, sincronización, parches de versión y `patch_response`. El transporte cifra después.
6. JP: `jp/server.py` añade `jp/endpoints.HANDLERS` y `jp/features.HANDLERS` por encima de las rutas compartidas; `flatten_request_common` adapta peticiones y `finish()` adapta respuestas. Revisar **ambos formatos** antes de editar endpoints compartidos.
7. No interpretar registro de escenario o presencia de endpoint como prueba de paridad con servidores oficiales; distinguir comportamiento probado, capturado, inferido y fallback.

## Mapa de módulos — buscar por problema
| Dominio | Fuente principal | Función |
|---|---|---|
| Entrada Global | `app/main.py`, `crypto.py`, `custom_support_http.py` | HTTP, cifrado, contexto de versión, respuesta |
| Entrada JP | `app/jp/server.py`, `transport.py`, `arming.py`, `keys.py`, `schema.py`, `endpoints.py` | Sellado JP, credenciales, normalización, campos de respuesta |
| Router compartido | `app/dispatch.py`, `handlers/registry.py` | Resolución de rutas, mantenimiento, fallback y parches |
| Cuenta y datos | `accounts.py`, `state.py`, `session.py`, `region.py`, `profile_sessions.py`, `player_profiles.py` | Identidad, persistencia, aislamiento, SID, perfiles |
| Inicio/hogar | `handlers/load.py`, `tool.py`, `user_profile.py`, `client_infra.py`, `login_bonus.py` | Semillas, login, preferencias, avisos |
| Carrera | `handlers/single_mode_team.py`, `single_mode_events.py`, `career_producers.py`, `career_events.py`, `event_engine.py`, `training_formula.py` | Inicio, turnos, decisiones, entrenamientos, eventos, finalización |
| Escenarios | `scenarios/base.py`, `scenarios/registry.py`, `scenarios/<nombre>/` | Hooks, estado, endpoints y cálculos especializados |
| Carreras/simulador | `handlers/practice_race.py`, `race_mobs.py`, `daily_races.py`, `legend_race.py`, `simulation/race_simulator.py`, `simulation/race_engine/`, `simulation/race_exact/` | Equipos, pistas, resultados y modelos de carrera |
| Team Trials | `handlers/team_stadium.py`, `trials_population.py`, `trials_calibration.py`, `rating_formula.py` | Composición, partidos, puntuaciones y calibración |
| Colecciones | `handlers/collection.py`, `cards.py`, `trained_chara.py`, `shop.py` | Tarjetas, mejoras, veteranas, monedas y objetos |
| Gacha | `handlers/gacha.py`, `limited_shop.py`, `payment.py` | Banners, probabilidades, tiradas, cambios, compras |
| Historias y progreso | `handlers/stories.py`, `story_event.py`, `missions.py`, `honors.py`, `note_archive.py`, `archive_directory.py`, `bond.py` | Desbloqueos, recompensas, notas y afinidad |
| Música | `handlers/live_theater.py`, `jukebox.py`, `jukebox_requests.py`, `concerts.py`, `event_gallery.py` | Concert Theater, canciones, galería |
| Sociales | `handlers/friends.py`, `circles.py`, `room_match.py`, `practice_race_lobby.py`, `social.py` | Amigos, círculos, salas y salas de espera |
| Eventos y economía | `handlers/presents.py`, `campaign_walking.py`, `transfer.py`, `stamina.py`, `secret_events.py` | Correos, salidas, transferencias, energía |
| JP adicional | `jp/features/` | Jobs, stepup, succession, auto_play, exhibition, plushie, trainer_skill, profile_slots, skill_set/filter, support_cards, schedule_book y más |
| Panel | `admin_panel/server.py`, `worker.py`, `ops/`, `admin.py` | API y operaciones administrativas |
| Actualización | `auto_update_master.py`, `master_data.py`, `server/launcher.py` | Recursos, bases y arranque: comprobar lógica concreta |

## Escenarios registrados
`ura`, `unity_cup`, `grand_live`, `trackblazer`, `venus`, `arc`, `sport`, `cook`, `mecha`, `legend`, `pioneer`, `onsen`, `breeders`, `ramen`. Registro no implica que todos estén activos para toda versión del cliente; la lista anunciada cruza configuración, catálogo y registro.

## Riesgos antes de modificar
- Nunca servir éxito vacío para iniciar un escenario sin implementación: puede dejar al cliente en estado inconsistente.
- No mezclar `server/data/` Global y `server/data/jp/` JP, ni sobrescribir bases/guardados.
- No inventar campos o tipos MessagePack; comparar con cliente/capturas donde exista evidencia.
- No confundir `love_point` permanente con bond de cartas de apoyo durante la carrera.
- `load/index` es persistente, no un replay estático del estado de un usuario.
- `note_archive.py` documenta puntuaciones parcialmente aproximadas; `transfer.py` reconoce mecánica inferida, y `client_infra.py` reconoce formatos reconstruidos sin captura.
- Un fallback sin error no demuestra funcionalidad. Las pruebas locales/cliente real siguen siendo necesarias para afirmaciones de paridad.

## Protocolo para futuras conversaciones
**Solicitud a un agente**: «Usa Calendula/main como autoridad. Primero lee `docs/agent-context/README.md`, verifica commit y busca la ruta/módulo concreto. Inspecciona solo dependencias y tests pertinentes; documenta incertidumbre y diferencia Global/JP. No cambies archivos ajenos ni datos del usuario.»

**Estado de auditoría**: inspeccionados directamente entrada, router, registro de handlers, registro de escenarios, enrutador JP y fragmentos de módulos críticos. Pendiente el índice **función por función**, que requiere leer sistemáticamente los ~233 módulos Python de `server/app/` (~5,6 MB), más panel/infraestructura. No afirmar lo contrario.
