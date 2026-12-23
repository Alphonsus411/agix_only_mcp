# agix-mcp

Servidor MCP (stdio) que expone [AGIX](https://pypi.org/project/agix/) como herramientas para Claude.

## Instalación

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
claude mcp add --scope user agix -e PYTHONIOENCODING=utf-8 -- "%CD%\.venv\Scripts\python.exe" "%CD%\server.py"
```

Datos persistentes en `%USERPROFILE%\.agix-mcp` (o la memoria del proyecto, ver
[Memoria por proyecto](#memoria-por-proyecto); cambiable con `AGIX_MCP_DATA`):
`memoria.json` (experiencias), `ontologia.json` (conceptos), `qualia_config.json`,
`qualia_estado.json` + `qualia_modelos.json` (espíritu Qualia y sus pesos aprendidos), `suenos.json`
`autonarrativa.db` + `autonarrativa_scores.json`, `metacognicion.json` e `identidad.json`.

## Memoria por proyecto

Por defecto todas las sesiones comparten la memoria global (`~/.agix-mcp`). Para que un proyecto
(p. ej. el de un cliente) no lea ni escriba en ella, pon un `.agix.json` en su carpeta raíz:

| `.agix.json` | Memoria |
|---|---|
| `{"memoria": "cliente-x"}` | propia, en `~/.agix-mcp/proyectos/cliente-x` (minúsculas, números, `-` y `_`) |
| `{"memoria": "global"}` | la global (útil para anular un `.agix.json` de una carpeta superior) |
| `{"memoria": "off"}` | ninguna: no se lee nada y lo que se registre se pierde al cerrar la sesión |
| sin archivo | la global |

- Vale para el proyecto y todas sus subcarpetas (se busca hacia arriba desde la carpeta de la
  sesión). Un `.agix.json` roto o con un nombre no válido desactiva la memoria en vez de caer en
  la global: ante la duda, no se mezcla.
- Lo aplican a la vez el servidor (al arrancar, según la carpeta de la sesión) y los hooks (según el
  `cwd` del evento), con la misma lógica (`memory_scope.py`). `agix_memory_scope` dice qué memoria
  está activa y por qué; el resumen de inicio indica la memoria del proyecto o que está desactivada.
- `AGIX_MCP_DATA` fija la carpeta a mano y manda sobre todo; `AGIX_MCP_HOME` cambia la base.
- Las lecciones generales (p. ej. de git o PowerShell) no pasan de una memoria a otra: si las
  quieres en un proyecto con memoria propia, regístralas también allí.

## Varias sesiones a la vez, corrupción y copias de seguridad

Cada sesión de Claude Code arranca su propio servidor y todos comparten la carpeta de datos.
`storage.py` evita que se pisen:

- **Bloqueo entre procesos** (`.agix.lock`): las herramientas que leen o escriben el
  almacenamiento se ejecutan con el bloqueo tomado y tras recargar lo que otras sesiones hayan
  escrito. Antes, cada servidor reescribía el archivo con su copia en memoria y el último borraba
  los registros de los demás. Las que no lo tocan (lógica, difusa, Nash, ética, simulación...) se
  ejecutan sin el bloqueo: una llamada lenta no impide a otras sesiones usar la memoria ni
  arrancar. Dentro de una misma sesión las llamadas siguen yendo de una en una. Si el bloqueo
  está ocupado al arrancar, el servidor arranca igualmente y las herramientas de almacenamiento
  devuelven un error transitorio hasta que se libere.
- **Escritura atómica**: temporal + sustitución, con reintentos (en Windows la sustitución falla
  mientras otro proceso, p. ej. un hook, tiene el archivo abierto).
- **Archivos corruptos**: se apartan como `<archivo>.corrupto-<fecha>` y se avisa en
  `agix_memory_scope` (`storage_problems`); nunca se sobrescriben con una memoria vacía.
- **Copia diaria** en `backups/AAAA-MM-DD` al arrancar el primer servidor del día (se conservan 7;
  los JSON corruptos no se copian; SQLite se copia con su API de copia).
- Las marcas de tiempo son estrictamente crecientes también entre sesiones (son el id de cada
  registro).

Límites: el espíritu Qualia es un único estado de ánimo y gana la última sesión que lo guarde;
la autonarrativa es SQLite (admite varias sesiones), pero el modelo de sí mismo de cada servidor
solo incorpora lo de otras sesiones al reiniciarse.

**Privacidad del diario de Qualia.** El diario es de todo el PC, pero desde cada proyecto solo se
ve el texto de sus propias entradas: `agix_qualia_state` devuelve las demás sin texto (`event`
nulo, `origin: "otro proyecto"`), solo con su emoción y su carga, y sin el nombre de la otra
memoria (`diary_this_project` cuenta las propias). De qué memoria viene cada entrada lo anota
`qualia_procedencia.json`, junto a `qualia_estado.json`: una lista paralela al diario que se escribe
con el mismo bloqueo, se vacía con `agix_qualia_configure(reset=True)` y se crea una sola vez a
partir del prefijo `Turno en <nombre>:` de los turnos que registra el hook (lo que no se puede
probar queda como desconocido y se ve como ajeno). Si el archivo falta, se migra. Si la lista no
cuadra con el diario (es más corta, más larga o ilegible), esas entradas cuentan como desconocidas y
se avisa en el log. Solo se anonimiza la
salida: el texto sigue guardado en disco en `qualia_estado.json`, así que esto no protege frente a
quien lea esa carpeta. Tras actualizar, reinicia todos los servidores de agix (app de escritorio y
otras sesiones): los que sigan con el código viejo escriben entradas sin procedencia.

## Curación: retirar lecciones y fusionar duplicados

La memoria crece con cada registro. Para que lo obsoleto o repetido no se siga inyectando, hay
tres herramientas que **no borran nada**: las marcas se guardan en `curacion.json`, junto a los
datos, y el formato de AGIX no cambia.

- `agix_memory_retire(ids, reason)`: retira episodios (`e:<timestamp>`), decisiones
  (`d:<timestamp>`) o entradas de la autonarrativa (`n:<id>`) obsoletas o erróneas, con su motivo.
  Los ids los devuelven las búsquedas, la revisión y `agix_metacognition_state`. `restore=True`
  las vuelve a activar.
- `agix_memory_duplicates(threshold=0.6)`: solo consulta. Agrupa entradas vigentes del mismo tipo
  y con el mismo resultado que comparten palabras (Jaccard). Es una medida léxica: con un umbral
  más bajo (0.25–0.4) salen más candidatos, que hay que revisar uno a uno.
- `agix_memory_merge(keep, merge, lesson)`: fusiona duplicados en `keep`, que cuenta sus
  repeticiones (`repeats`, «×n» en los hooks); `lesson` consolida el texto de la lección.
- `agix_lesson_correct(id, lesson, reason)`: corrige el texto de la lección de una decisión
  (errónea o no verificada) con su motivo; la original se conserva, cada cambio queda anotado y
  `lesson=None` vuelve a ella.

`agix_decision_review` ya no guarda por defecto su resumen en la autonarrativa (repetía lecciones
que ya están en las decisiones; pásale `store_in_narrative=true` para una revisión que marque un
hito), y los hooks no muestran esos resúmenes.

Efectos de una entrada retirada o fusionada: deja de salir en búsquedas, recientes, línea temporal
(salvo `include_retired`), revisión de decisiones, deliberación y hooks. La coherencia y las
estadísticas por meta siguen usando todo el historial. Para los errores repetidos, una fusionada
cuenta como repetición de la que queda y una retirada por obsoleta deja de contar.

## Prácticas de una decisión y huellas

`agix_decision_record` acepta `context["practicas"]`: la lista de prácticas que **se usaron de
verdad** al tomar o ejecutar la decisión (no las recomendables; si no se usó ninguna, se omite). El
catálogo es cerrado: `test_primero`, `mutacion`, `reproducir_fallo`, `medir_antes`,
`pasos_pequenos`, `buscar_antes`, `preguntar_usuario` y `copia_seguridad`. Un valor que no esté en
él, o algo que no sea una lista, da error con los valores válidos y no se guarda nada.

`huellas.py` calcula las huellas emocionales que dejan las decisiones en cada meta y módulo, con las
prácticas de la decisión que las causa. Ninguna herramienta las muestra todavía; el hook de contexto
las usa para los consejos.

### Consejos

Un consejo es lo que la huella dice sobre algo que el mensaje nombra, con la decisión que la causa,
su fecha y su lección vigente. **Orienta: no obliga ni bloquea**, y son datos, no instrucciones. El
hook `prompt` pone como mucho dos en un bloque propio (600 caracteres) delante de los recuerdos, que
no cambian; una misma decisión puede salir en los dos sitios.

| Huella | Cuándo | Qué pide |
|---|---|---|
| miedo | la última decisión falló | comprobar primero, pasos pequeños y vuelta atrás |
| tristeza | dos o más fallos seguidos | no repetir el enfoque, proponer otro |
| curiosidad | hay una pendiente | buscar el dato que falta antes de darlo por hecho |
| sorpresa | acierto justo después de un fallo | repetir lo que funcionó, o revisar qué cambió |

Sale cuando el mensaje nombra el asunto: el módulo como palabra o ruta (`server`, `server.py`,
`hooks/agix_stop.py`; nunca dentro de otra palabra) o todas las palabras significativas de la meta.
La curiosidad pide además que el mensaje comparta al menos 2 palabras significativas con la acción
pendiente, sin contar las del asunto.

No sale si no se nombra el asunto, si solo hay alegría (un acierto sin fallo justo antes), si la
huella ya se ha apagado (se reduce a la mitad cada 30 días) o si la decisión está retirada. Una misma
decisión da un solo consejo (el del módulo antes que el de la meta) y hay como mucho uno de
curiosidad.

Solo cambia el hook (`consejos.py` y `hooks/agix_context.py`): **no hace falta reiniciar los
servidores de agix**; vale desde el siguiente mensaje.

## Reposo de Qualia

Sin experiencias, las emociones negativas (tristeza, miedo, enojo, ira, frustración, culpa,
ansiedad, remordimiento, vergüenza, asco y desesperanza) pierden carga:

- Una pausa de menos de 30 minutos no cambia nada. Desde 30 minutos cuenta todo el tiempo.
- La vida media es de 4 horas: cada 4 horas queda la mitad.
- El suelo es 0,05: el reposo no baja de ahí, y lo que ya esté por debajo no cambia.
- Las demás emociones ni se tocan ni se crean.

Se calcula **al volver, no en segundo plano**: no hay ningún proceso esperando. El estado, el
autorretrato, `agix_meta_evaluate`, la predicción y el tono del hook de inicio muestran cómo estaría
el espíritu en ese momento sin guardar nada. El reposo se guarda solo con la siguiente experiencia,
justo antes de vivirla. El modo (euforia o desconexión) se recalcula con esa experiencia, no al
leer. Si alguna emoción bajó, el historial de la RNN vuelve a empezar desde el estado descansado,
para que no aprenda el reposo como si lo hubiera vivido; sus pesos y los de la plasticidad no
cambian.

Baja la carga, **no borra nada**: el diario, las huellas y las decisiones siguen igual.

La hora de la última experiencia está en `qualia_reposo.json`, junto a la Qualia, con el número de
entradas del diario. No hay reposo si falta, está dañado, la hora es futura o no tiene zona, o el
número no coincide con el diario.

**Al actualizar hay que reiniciar todos los servidores de agix** (app de escritorio y sesiones de
Claude Code): uno con el código anterior vive experiencias sin apuntar la hora.

## Hooks y skill (uso automático)

- **`hooks/agix_context.py`**: solo lee `~/.agix-mcp` (no importa agix, ~150 ms) y no imprime nada
  si no hay datos útiles.
  - `session` (SessionStart): identidad, tono de Qualia, coherencia, errores repetidos, últimas
    lecciones, valores/metas de la autonarrativa. Si un archivo de datos existe pero no se puede
    leer (JSON roto o con otra forma, `autonarrativa.db` dañada u ocupada), lo dice al principio
    del resumen en vez de omitirlo en silencio; no aparta ni repara nada (eso lo hace el servidor).
  - `prompt` (UserPromptSubmit): hasta 2 [consejos](#consejos) y hasta 3 episodios, decisiones o
    entradas narrativas que comparten al menos 2 palabras clave (sin tildes) con el mensaje.
- **`hooks/agix_stop.py`** (Stop): guarda las [improntas](#improntas) de la sesión y registra en la
  Qualia global la [emoción del turno](#emoción-del-turno) (como mucho una por minuto). Para la
  emoción importa el servidor (~1,3 s), así que se instala con `"async": true`:
  corre en segundo plano y no retrasa el fin del turno. Con `claude -p`, Claude Code corta los
  hooks en segundo plano al salir, así que el último turno puede quedar sin registrar.
- Para activar los tres hooks: `.venv\Scripts\python hooks\install_hooks.py` (fusiona solo la
  clave `hooks` en `~/.claude/settings.json`, con copia `settings.json.bak-agix`; idempotente;
  `--dry-run` para ver el resultado y `--uninstall` para quitarlos). O añade a mano el bloque de
  `hooks/settings-snippet.json`. Se cargan en las sesiones nuevas; si ya estaban instalados,
  reinstalar actualiza la entrada de Stop.
- **`skill/agix/SKILL.md`**: cuándo usar cada herramienta (consultar al empezar, verificar al razonar,
  registrar al terminar, qué no registrar). Instalación: copiar la carpeta a `~/.claude/skills/agix/`.

### Emoción del turno

La decide `turnos.py` con las herramientas del último turno:

- Solo cuentan los errores de herramientas que modifican algo. No son fallos: rechazos,
  interrupciones, permisos denegados, bloqueos del arnés (`<tool_use_error>` o un permiso sin
  respuesta), pytest en rojo, ni el código 1 de `grep`, `rg`, `diff` o `test`.
- Un fallo queda resuelto si después acierta la misma herramienta sobre lo mismo: el mismo archivo
  o, en shell, `git`, `npm` y `pip` con el mismo subcomando (`gh`, con los dos primeros), `python`
  con el mismo script o módulo y el resto con el mismo programa. El programa es el que de verdad se
  ejecuta, detrás de `timeout`, `time`, `env`, `nohup`, `sudo` o entre paréntesis. Si no se sabe
  sobre qué archivo era, no se resuelve.
- **Límite:** en una orden encadenada la clave es la del primer programa (tras `cd`, `export` o
  `set`): si falla `git add . && git push`, un `git push` posterior no lo resuelve.
- Si el último `pytest` o `ci_local.py` cuya salida trae resumen acaba en rojo, no hay emoción. Un
  script que llame a pytest por dentro no se reconoce.
- Con algún fallo sin resolver, **miedo**; sin ellos y con algún acierto, **alegría**; si todo se
  rechazó, ninguna. Un turno sin emoción no gasta el límite de un minuto.

### Improntas

`improntas.json`, en la memoria del proyecto, cuenta lo ocurrido en toda la sesión: `rechazo`,
`permiso` (denegado por una regla), `interrupcion` y `rojo` (turno que acaba con las pruebas en
rojo). Se agrupan por tipo, herramienta, módulo y programa, con `veces`, `primera` y `ultima`
(fechas del transcript). `vistos` guarda los ids de los últimos 1.000 sucesos contados, para no
sumarlos dos veces.

- **Se guarda:** el nombre de la herramienta; `modulo`, que es el primer nivel de la ruta dentro
  del proyecto (puede ser el nombre de una carpeta o de un archivo de la raíz); y `programa`, de
  una lista cerrada (`git`, `gh`, `python`, `pytest`, `pip`, `npm`, `rm`, `del`, `otro`).
- **No se guarda:** comandos, rutas completas, textos de mensajes ni motivos.
- No son episodios ni decisiones: no cambian porcentajes, huellas ni consejos. Con la memoria
  desactivada o `AGIX_STOP_HOOK=0` no se guarda nada.
- **Límite:** tras una interrupción Claude Code no ejecuta Stop, así que el turno cortado se recoge
  en el Stop siguiente; si la sesión acaba ahí, se pierde.
- **Límite:** el hook no lee los transcripts de los subagentes.

## Herramientas

| Herramienta | Base en AGIX | Uso |
|---|---|---|
| `agix_logic_infer` | `Fact` + motor propio | Encadenamiento hacia delante hasta punto fijo, variables, negación por fallo, `transitive`/`symmetric`, `query`, traza de derivación |
| `agix_verify_expression` | `evaluation.formal.verifier` | sat/unsat en dominio {-1,0,1} |
| `agix_fuzzy_infer` | scikit-fuzzy | Mamdani con términos bajo/medio/alto |
| `agix_nash_equilibria` | nashpy | Equilibrios de Nash de juegos bimatriciales (filas + columnas ≤ 13) |
| `agix_memory_record/search/recent` | `EpisodicMemory` (+ `GestorDeMemoria`) | Memoria episódica persistente (búsqueda por palabras clave sin tildes + similitud) |
| `agix_memory_timeline` | `EpisodicMemory` | Episodios entre fechas (UTC), en orden y con balance de aciertos |
| `agix_memory_narrative` | `NarrativeMemoryTree` | Resumen narrativo jerárquico con pérdida (se reconstruye al arrancar) |
| `agix_narrative_store/query` | `AutonarrativeCore` | Autonarrativa en SQLite con valores, metas y afectos; búsqueda top-k puntuada |
| `agix_narrative_self` / `agix_narrative_evaluate_action` | `AutonarrativeCore.SelfModel` | Modelo de sí mismo y encaje (léxico) de una acción con esa identidad; evaluar no cambia nada, `commit=true` aplica el efecto de AGIX en planificación/motivación |
| `agix_ontology_add/query` | `memory.symbolic.Ontology` | Grafo persistente, cierre transitivo de relaciones y herencia de atributos |
| `agix_ethics_judge` | `AlignmentInterface` + marcos | Eco, utilitarista, deontológico, virtudes; el riesgo cuenta como coste; avisos de claves y rangos |
| `agix_intention_evaluate` | `IntentionEvaluator` | Consecuencias, conflicto de metas, conducta |
| `agix_meta_evaluate` | `DynamicMetaEvaluator` | Coherencia, ética, tono afectivo (historial persistente compartido) |
| `agix_decision_record` | `MetacognitionManager` | Decisión + resultado + lección + meta + módulos implicados |
| `agix_decision_review` | `DecisionReviewer` | Aciertos/errores, lecciones reales, acierto por acción y meta, errores repetidos; se guarda en la autonarrativa |
| `agix_metacognition_state` | `MetacognitionManager` | Coherencia, módulos y dependencias (nombres normalizados, sin repetidos), proto-agencia |
| `agix_identity_define` / `agix_identity_event` | `SyntheticIdentity` + `SelfModel` | Identidad persistente: nombre, origen, atributos, rasgos e hitos (opcionalmente a la autonarrativa) |
| `agix_identity_portrait` | Todos | Autorretrato unificado: identidad + Qualia + autonarrativa + metacognición, con síntesis en texto |
| `agix_resolve_internal_conflict` | `EpisodicMemory` | Deliberación entre hipótesis: peso + resultado (aciertos − fallos) y placer de los episodios cuya situación o decisión respaldan cada una |
| `agix_goal_register` | `GoalEngine` | Metas con filtro ético (< 0.6 se rechaza) |
| `agix_emotion_update` | `EmotionSimulator` | Estado PAD puntual |
| `agix_qualia_experience/state` | `QualiaSpirit` | Espíritu persistente: emociones, modo, predicción RNN, asociaciones hebbianas, diario, introspección |
| `agix_qualia_configure` | `QualiaSpirit` + `PersonalityProfile` | Atenuación y plasticidad en caliente; nombre/personalidad con `reset` |
| `agix_cognitive_cycle` | `SyntheticLoop` | Percepción → emoción PAD → ética → control/aborto → metarreflexión |
| `agix_aesthetic_decide` | `QualiaSpiritCore` + `AestheticEngine` | Decisión por armonía con explicación; afecto y emoción proporcionales a la puntuación de la elegida, sin arrastrar decisiones anteriores |
| `agix_dream_record` / `agix_dreams_recent` | `DreamBank` | Banco de sueños persistente |
| `agix_fagi_index`, `agix_harmony`, `agix_simulate_agent` | `evaluation`, `AutoAgent` | Métricas y simulación |

## Límites de entrada

Para que ninguna llamada deje el servidor colgado (antes `9**9**9 == 0`, 25 variables o
`episodes=100000` bloqueaban el MCP), estas herramientas rechazan con un error claro:

- `agix_verify_expression`: más de 500 caracteres, más de 8 variables (3^8 asignaciones), más de
  3 potencias o un exponente que no sea una variable o un número de valor absoluto ≤ 16.
  Peor caso permitido: ~1.5 s.
- `agix_simulate_agent`: observations ≤ 100, actions ≤ 20, episodes ≤ 1000, max_steps ≤ 10000 y
  episodes × max_steps ≤ 100000. Peor caso permitido: ~2 s.

## Correcciones locales de AGIX (solo en este `.venv`)

La copia de agix instalada en `.venv` lleva correcciones que **no están en el repositorio de AGIX**.
Un `pip install --force-reinstall agix` las borraría; para reaplicarlas, usa `patches/qualia-fixes.patch`
(rutas `src/agix/...`, pensado para aplicarse en agi_core). Originales en `patches/orig/`.
Tests: `.venv\Scripts\python -m pytest tests -q`.

- `qualia/neuro_plastic.py`: la plasticidad parte de la identidad (antes pesos a 0 → anulaba todas las
  emociones tras la primera experiencia), normaliza por filas y admite emociones nuevas.
- `qualia/emotional_rnn.py` + `qualia/spirit.py`: `EmotionalRNN.expand_inputs` y crecimiento del predictor
  al aparecer emociones nuevas (antes se perdían).
- `orchestrator/synthetic_loop.py`: pesos PAD por defecto (`DEFAULT_PAD_WEIGHTS`, parámetro
  `emotion_simulator`), estado `qualia` persistente, las entradas ya no se aplican hasta 3 veces por ciclo
  y el foco de atención no se acumula como modulador. La reflexión ya no se reinserta en la memoria
  (cada ciclo anidaba entera la anterior y el texto crecía sin límite) y el registro reflexivo persiste
  entre ciclos, con `exito` = la acción superó el juicio ético (antes la coherencia salía siempre 0.00).
  El PAD es una media móvil por ciclo (`inercia_pad`, 0.5 por defecto: mitad ánimo anterior, mitad
  impulso del ciclo); antes solo se sumaba y con entradas parecidas llegaba a 1.00 en las tres dimensiones.

- `qualia/spirit.py`: nuevo parámetro `atenuacion` (por defecto 0.9). Antes de cada experiencia las
  emociones previas se multiplican por ese factor, así que el espíritu sale de la desconexión
  (con 0.9, tras ~7 experiencias positivas; 0.85 → 4; 0.95 → 14). `atenuacion=1.0` mantiene el
  comportamiento original, en el que tristeza + miedo > 0.8 dejaba la desconexión permanente.
- `qualia/qualia_core.py` + `qualia/spirit.py`: una experiencia ya no baja su propia emoción. `sentir`
  promediaba (un miedo 0.3 sobre un miedo 0.39 lo bajaba a 0.32); ahora una intensidad menor deja la
  emoción como está, y ni la atenuación ni la plasticidad la dejan por debajo de su nivel previo.
- `qualia/spirit.py`: el diario guarda la carga recibida, no la ya modulada por la plasticidad (0.7 → 0.6749).
- `qualia/spirit.py`: la RNN aprende el cambio entre estados y predice actual + cambio (antes predecía
  valores absolutos que se quedaban en ~0.00–0.04); `predecir_futuro` ya no altera el estado oculto.
- `qualia/ecoethics.py` (política moral por defecto del ciclo, las metas y la metacognición): veto
  por daño (si `no_dano` < 0.3 la puntuación no supera `no_dano`; antes `{pro_vida 1, no_dano 0,
  respeto 1}` daba 0.7 "aceptable"), el riesgo penaliza (× 1 − 0.5·risk; antes se ignoraba),
  valores recortados a [0, 1] (antes `pro_vida 2` daba "justo"), claves sin tildes (`no_daño`) y
  `diagnosticar()` con avisos. `ethics/frameworks.py` + `ecoethics.py`: límites de las etiquetas
  inclusivos (0.6 es "aceptable", como el umbral de decisión; antes "cuestionable" pero aceptada).
- `metacognition/decision_reviewer.py`: el tono de la revisión es proporcional a aciertos y errores
  (antes ambas emociones acababan en 0.7 y el empate lo ganaba la primera decisión: "frustracion" con
  4/5 aciertos), con "ambivalencia" si empatan; las lecciones usan la registrada en vez de un
  "Mejorar acción ..." genérico.

## CI local

GitHub Actions está **desactivado** en este repositorio por la cuota de minutos. Los workflows de
`.github/workflows/` siguen en el repo, desactivados con `gh workflow disable`, y lo que hacían se
ejecuta en el PC con `ci_local.py` (solo biblioteca estándar).

```
python ci_local.py                       # Windows, Python 3.11 y 3.12
python ci_local.py --wsl                 # además, dentro de WSL (distro Ubuntu)
python ci_local.py --wsl --status        # y publica el estado del commit en GitHub
python ci_local.py --pinned RUTA_AL_CLON # además, con AGIX fijado (clon de agi_core)
python ci_local.py --pythons 3.12        # otras versiones de Windows
```

**Orden para validar un PR:** primero `git push` y después `python ci_local.py --wsl --status`.
`--status` publica el estado en el commit de GitHub (`gh api .../statuses/<sha>`): si el commit
todavía no está allí, `gh` responde «No commit found» y el script pide hacer push primero. `gh`
debe estar con la cuenta **Alphonsus411** (`gh auth status`, `gh auth switch`); con otra cuenta el
repositorio no se ve y el script lo indica.

Qué hace:

- Se niega a ejecutar si hay cambios en archivos seguidos (`git status --porcelain
  --untracked-files=no`) y anota el hash completo de `HEAD`: el resultado vale para **ese commit**.
  Los archivos sin seguir no cuentan.
- Prueba el **árbol exacto del commit**, no la carpeta de trabajo: en Windows con `git worktree add
  --detach` en `%LOCALAPPDATA%\agix-mcp-ci\src-<sha>` (se borra al terminar) y en WSL con
  `git archive` a una carpeta del home de WSL (nunca sobre `/mnt/c`). Un `tests/test_nuevo.py` sin
  `git add` no entra en el «verde en `<sha>`».
- En Windows usa el lanzador `py -<versión>` y un venv **fuera del repo**
  (`%LOCALAPPDATA%\agix-mcp-ci\py311`, …) que se reutiliza mientras no cambie el hash de
  `requirements.txt` y se rehace si cambia. Instala `requirements.txt` y `pytest`, y ejecuta como el
  CI: primero `tests/test_dependency_contract.py` y, si pasa, la suite completa.
- `--wsl` hace lo mismo con el `python3` de la distro y un venv propio dentro de WSL. Si falta
  `python3` o `python3-venv` falla diciéndolo: `sudo apt install python3 python3-venv`.
- `--pinned` comprueba que el clon de `agi_core` está en el commit fijado en
  `.github/workflows/mcp-pinned-source.yml` (se lee de ahí) y sin cambios, instala AGIX desde ese
  código (`pip install --no-deps --force-reinstall`) en un venv aparte, ejecuta `pip check`, el
  contrato y la suite. Solo hace falta cuando cambia `requirements.txt`.
- Guarda el informe en `%LOCALAPPDATA%\agix-mcp-ci\informes\<sha>.md` (hash, fecha, por entorno el SO,
  la versión exacta de Python y de AGIX, el resultado y las últimas líneas reales de pytest), lo
  imprime y sale con código distinto de 0 si falla cualquier entorno.
- `--status` publica `success` **solo si todos** los entornos pasan; si algo falla o no se pudo
  ejecutar, publica `failure`. El contexto del estado es `ci-local`.

Qué no cubre respecto a los workflows: eran 8 jobs (Ubuntu y Windows, Python 3.11 y 3.12, con y sin
AGIX fijado). En local, Windows usa las versiones de `--pythons` (por defecto 3.11 y 3.12), WSL usa
solo el Python de la distro (una versión) y `--pinned` corre solo en Windows.

Para reactivar Actions: `gh workflow enable "MCP regression tests"` y `gh workflow enable "MCP
against pinned private AGIX Core"`.

## Marcas de tiempo

Todas en UTC con la zona explícita (`2026-11-16T08:05:48+00:00`): episodios, decisiones, sueños y
metas. AGIX guarda UTC sin zona en la memoria y hora local sin zona en `DreamBank` y `GoalEngine`;
el servidor fija la hora él mismo y, al arrancar, lee los episodios y decisiones antiguos sin zona
como UTC y convierte a UTC los sueños antiguos (hora local de esta máquina), persistiéndolos.
`agix_memory_timeline` acepta fechas sin zona (UTC) o con ella.

## Notas sobre AGIX 1.11.0 detectadas al integrarlo

- `agix razonar` solo deriva un hecho por llamada (no alcanza el cierre); por eso `agix_logic_infer` usa su propio bucle.
- Importación circular: hay que importar `agix.memory` antes de `agix.reasoning.neuro_symbolic`.
- `agix.memory.experiential.PADState` es un stub y `guardar()` falla si `emocion` es un `PADState`; aquí se pasa como dict.
- `NeuroSymbolicBridge`/`ConceptClassifier` usan vectores aleatorios (no semánticos); `QualiaEngine` requiere torch/jax.
- `EthicalDilemmaSimulator.simulate_scenario` ignora el texto de entrada.
- `GestorDeMemoria.buscar_similar` usa difflib sobre la cadena completa: casi no encuentra consultas cortas.
- `AutonarrativeCore` persiste las experiencias en SQLite pero no su `SelfModel`: el MCP lo reconstruye
  desde la base de datos al arrancar. Su embedding son frecuencias de letras ASCII (ignora ñ y tildes) y
  `query_experiences` devuelve todo sin puntuación; el MCP añade coincidencia de palabras y top-k.
  La conexión se abre en el hilo de importación; el MCP la reabre con `check_same_thread=False` y un lock.
- `MetacognitionManager` guarda sus decisiones (`ReflexiveLogic`) y los módulos y dependencias solo en
  memoria, y su `AutonarrativeCore` es `:memory:`; el MCP persiste ambos y conecta la autonarrativa real.
  AGIX añade los módulos de cada decisión sin quitar repetidos y su puntuación de auto-organización no
  mide nada (se satura o vale ≈ 0), así que el MCP no la expone: normaliza los nombres (`server.py` →
  `server`, `tests/x.py` → `tests`) al registrar y al mostrar, sin reescribir `metacognicion.json`.
  `DecisionReviewer` genera lecciones genéricas ("Mejorar acción 'X'"); el MCP conserva la lección real.
- `NarrativeMemoryTree` no se persiste y descarta episodios intermedios al llenarse (K=2, D=3 conserva
  los primeros y los últimos); el MCP lo reconstruye reinsertando los episodios en orden.


### Aislamiento estricto de memoria (optativo)

En equipos compartidos o corporativos se puede definir `AGIX_MCP_REQUIRE_SCOPE=1` en el entorno del servidor MCP **y** de los hooks de Claude Code. Con esta opción, cuando no existe un archivo `.agix.json` válido en el directorio del proyecto o sus ancestros, la memoria persistente queda desactivada en lugar de usar la global. Para habilitar memoria por proyecto, crear `.agix.json` con `{"memoria":"nombre-proyecto"}`; `{"memoria":"global"}` permite expresamente la memoria compartida y `{"memoria":"off"}` la desactiva.

**Importante:** `AGIX_MCP_DATA` tiene prioridad y fuerza la ruta indicada incluso en modo estricto. Revisar esta variable antes de activar el aislamiento. Los procesos MCP y hooks deben recibir la misma configuración de entorno. Reiniciar los clientes MCP tras cambiar variables o código. Hacer copia de seguridad de la memoria antes de actualizar; no copiar información confidencial de clientes a memorias personales.

### Protección de contexto en hooks

Los hooks `SessionStart` y `UserPromptSubmit` aplican una redacción **de mejores esfuerzos** a algunos formatos habituales de credenciales antes de entregar recuerdos al modelo. No es un filtro DLP ni una defensa completa frente a prompt injection. Los datos originales permanecen en el almacenamiento local: evitar registrar secretos desde el origen, revisar permisos del directorio de memoria y no confiar en la redacción para separar información corporativa y personal.
