# claudecode-repo-limiter

Control de lo que [Claude Code](https://code.claude.com) puede hacer y de cómo está configurado en
cada repositorio de la organización, según lo sensible que sea ese repositorio. Lo decide el
equipo de seguridad / IT, se instala en los equipos con el MDM (Intune, Group Policy, Jamf...) y
los desarrolladores no pueden desactivarlo.

## Filosofía: por qué hacemos esto

Claude Code es un agente que trabaja en el ordenador del desarrollador **con sus mismos permisos**:
lee ficheros, los modifica, ejecuta comandos y se conecta a otras herramientas (servidores MCP).
Para la mayoría del código eso es justo lo que queremos. Pero no todo el código es igual: hay
repositorios (pagos, claves, datos de clientes, infraestructura) que no deberían pasar por un
agente de IA, o solo para leerlos, nunca para cambiarlos.

De ahí salen las ideas que guían todo el proyecto:

- **La decisión es de la organización, no de cada desarrollador.** La configuración normal de
  Claude Code (`~/.claude/settings.json`, `.claude/settings.json` del proyecto) la puede cambiar
  cualquiera. Por eso todo se entrega como *managed settings*: ficheros y claves de registro en
  ubicaciones que solo un administrador puede modificar, y que Claude Code pone por encima de
  cualquier otra configuración.
- **Mínimo privilegio por repositorio.** No tiene sentido aplicar a la documentación interna las
  mismas restricciones que al sistema de pagos, ni dar al sistema de pagos la libertad de la
  documentación. Cada repositorio recibe lo que necesita y nada más.
- **Se identifica el repositorio, no la carpeta.** Un repositorio se reconoce por su "huella": su
  URL remota y su primer commit. Renombrar la carpeta, copiarla, cambiar o quitar el remoto o
  clonarlo de nuevo no sirve para saltarse la regla.
- **Ante la duda, se bloquea (fail-closed).** Si algo falla (la política no carga, el script no
  arranca, una carpeta es demasiado grande para revisarla, no se sabe dónde se ha abierto la
  sesión), la acción se bloquea o se aplica el perfil más estricto. Nunca se deja pasar "por si
  acaso".
- **Defensa en profundidad.** Ninguna pieza es suficiente por sí sola: la configuración gestionada,
  el hook y el policyHelper se apilan, y cada uno cubre huecos del anterior.
- **La lista no revela nada.** La política que llega a los equipos solo contiene *hashes* (scrypt
  con sal) de las URLs y los commits: quien la abra no puede leer qué repositorios son sensibles.
- **La política es de datos, no de código.** Qué repositorios hay en cada nivel, qué permite cada
  nivel y qué configuración recibe cada repositorio está en ficheros que edita el administrador
  (`admin/policy/`). Añadir un repositorio, un nivel o un perfil no requiere tocar ningún script.
- **Mensajes claros para el desarrollador.** Cuando algo se bloquea, el mensaje dice por qué, qué
  nivel tiene el repositorio y a quién preguntar. El objetivo es que se use bien, no que se
  sufra.

## Las tres opciones

Hay tres niveles de control. Cada uno se construye sobre el anterior:

| | Opción | Qué se consigue | Pieza clave |
|---|---|---|---|
| 1 | **Baseline corporativo de HIPRA con managed settings** | Las mismas reglas de seguridad en todas las sesiones de HIPRA, sin que el desarrollador pueda relajarlas | Un fichero de *managed settings* |
| 2 | **Baseline + granularidad por criticidad** | Además, cada repositorio tiene un nivel (alto, medio, bajo u otros que defina el administrador) que limita lo que Claude puede hacer en él | El hook `block_critical_repos.py` |
| 3 | **Granularidad máxima por repositorio** | Además, cada repositorio recibe su propia configuración de Claude Code (modelo, servidores MCP, permisos, instrucciones...) | El `policyHelper` |

### Opción 1: baseline corporativo de HIPRA con managed settings

**El baseline es la política corporativa de HIPRA.** Se aplica a **todas** las sesiones de Claude
Code de la empresa, en cualquier repositorio, esté clasificado o no, y es la base sobre la que se
construyen los perfiles de cada nivel: un perfil puede añadir restricciones o ajustes, pero parte
siempre del baseline. Lo define el equipo de seguridad de HIPRA en
[`admin/policy/profiles/baseline.json`](admin/policy/profiles/baseline.json) y llega a los equipos
como *managed settings*, así que ningún desarrollador puede desactivarlo ni relajarlo. Un
repositorio que no está en ningún nivel recibe exactamente el baseline.


**En qué consiste.** Un único fichero de configuración gestionada, igual para todas las sesiones
del equipo, que el MDM coloca en una ubicación de administrador (en Windows, la clave de registro
`HKLM\SOFTWARE\Policies\ClaudeCode` o `C:\Program Files\ClaudeCode\managed-settings.json`).
Claude Code lo aplica por encima de la configuración del usuario y del proyecto, así que el
desarrollador no puede deshacerlo.

Es lo que define [`admin/policy/profiles/baseline.json`](admin/policy/profiles/baseline.json), sin el hook:

- no hay modo `bypassPermissions` ni modo `auto`: nada se aprueba solo;
- Claude no lee fuera de la carpeta de trabajo sin que el desarrollador la añada;
- borrar o mover ficheros (`rm`, `mv`, `git rm`, `Remove-Item`...) siempre pide confirmación;
- solo cuentan las reglas de permisos y los hooks gestionados: el desarrollador no puede aprobar
  nada por adelantado ni añadir sus propios hooks;
- se exige una versión mínima de Claude Code.

**Por qué no basta.** Es la misma configuración para todo: no distingue el repositorio de pagos de
la documentación. Además, las reglas de permisos se basan en rutas y en el texto de los comandos,
no saben qué repositorio hay detrás de una ruta, y muchas solo *preguntan*: si el desarrollador
dice que sí, la acción se hace. Y una sesión abierta en una carpeta que contiene varios
repositorios (por ejemplo `~/proyectos`) tiene todos al alcance.

En este repositorio la opción 1 se describe solo a nivel conceptual: el `baseline.json` ya incluye
el hook de la opción 2, y lo que se despliega es la opción 3.

### Opción 2: baseline + granularidad por criticidad (hook)

**En qué consiste.** Al baseline se le añade un *hook*: un script, [`guard/block_critical_repos.py`](guard/block_critical_repos.py),
que Claude Code ejecuta antes de cada acción y que puede dejarla pasar, bloquearla o pedir
confirmación. El equipo de seguridad clasifica los repositorios en
[`admin/policy/critical-repos.txt`](admin/policy/critical-repos.txt) y decide qué permite cada
nivel en [`admin/policy/guard-tiers.json`](admin/policy/guard-tiers.json). De serie son estos:

| Nivel | Qué puede hacer Claude ahí | Ejemplo |
|---|---|---|
| 🟠 **Alto** | Leer y explicar el código, pero no cambiar nada | Pagos, claves, infraestructura |
| 🟡 **Medio** | Leer libremente; antes de cualquier cambio, pregunta al desarrollador | Herramientas internas, documentación |
| 🟢 **Bajo** | Leer y editar ficheros libremente; los comandos que escriben y las demás herramientas (MCP, subagentes con worktree...) piden confirmación | Prototipos, proyectos de bajo riesgo |
| ⚪ Sin clasificar | Funciona con normalidad, solo con el baseline corporativo de HIPRA | Todo lo demás |

Los niveles no están fijados en el código. En `guard-tiers.json` cada nivel tiene un mensaje, dice
si deja pasar los prompts y tiene una lista ordenada de reglas `{match, action}`: la primera que
encaja con la acción decide si se permite (`allow`), se pregunta (`ask`) o se bloquea (`deny`).
Una regla encaja con `"*"` (cualquier cosa), con el nombre o un patrón de una herramienta
(`"WebFetch"`, `"mcp__jira__*"`) o con un grupo de herramientas definido en el mismo fichero
(`"@read"`). El administrador puede cambiar qué cuenta como lectura, qué hace cada nivel o crear
niveles nuevos (por ejemplo uno `absolute`, más estricto que alto, que lo bloquee todo) sin tocar el script.

**Cuándo se ejecuta.** El baseline lo registra en dos eventos de Claude Code:

- `UserPromptSubmit`: antes de que cada prompt del desarrollador llegue al modelo. Un nivel con
  `"prompt": "deny"` bloquea ahí el trabajo antes de empezar; ninguno de los niveles de serie lo
  usa.
- `PreToolUse` con `matcher: "*"`: antes de **cada** llamada a una herramienta, sea cual sea
  (leer, editar, Bash, PowerShell, Grep, servidores MCP, subagentes...).

Se ejecuta directamente con Python (`python -I`, sin shell de por medio), con un límite de 30
segundos y `onFailure: block`: si el script falla, no arranca o tarda demasiado, la acción se
bloquea.

**De qué se encarga.** De responder, para cada acción, a tres preguntas: *¿qué rutas toca?*,
*¿a qué repositorio pertenece cada una y en qué nivel está?* y *¿qué dice la regla de ese nivel
para esta acción?* Con eso decide: sale con código 2 para bloquear (en cualquier modo de
permisos, también en `bypassPermissions`), devuelve `permissionDecision: "ask"` para pedir
confirmación, o sale con 0 para dejar pasar. El script no tiene política propia: todo lo que
decide sale de la política.

**Cómo está construido el script.** `block_critical_repos.py` tiene cinco bloques de lógica:

1. **Cargar la política** (`load_config`), siempre desde `critical-repos.json` junto al script:
   - comprueba los parámetros del hash y la estructura de las reglas (`check_rules`): una acción
     que no existe, un grupo que no existe o un nivel sin reglas hacen que **todas** las acciones
     se bloqueen hasta que IT lo arregle;
   - si el fichero no trae reglas, usa los tres niveles integrados (`default_rules`: alto, medio
     y bajo). El formato anterior a los niveles (`blocked_remotes`, que equivalía al antiguo nivel
     crítico) se rechaza y bloquea todo hasta regenerar la política, para que esos repositorios no
     queden sin protección.
2. **Encontrar las rutas** que toca la acción:
   - la carpeta de trabajo de la sesión (el `cwd` que envía Claude Code) se comprueba siempre;
   - de los argumentos de la herramienta (`collect_paths`), los que por su nombre son rutas
     (`file_path`, `path`, `dir`...) y cualquier otro valor que *parezca* una ruta, para cubrir los
     servidores MCP, que llaman a sus argumentos como quieren (`target`, `to`, `uri`...); las URIs
     `file://` se decodifican; los campos de texto libre (el contenido de un `Write`, el patrón de
     un `Grep`) no se tratan como rutas;
   - de los comandos de Bash y PowerShell (`paths_from_command`), las palabras que son rutas;
   - cada ruta se normaliza (`resolve`): se expanden `~` y las variables de entorno, se resuelve
     respecto al `cwd`, se convierten las rutas de Git Bash (`/c/...`, `/cygdrive/c/...`) y se
     siguen los enlaces simbólicos hasta la carpeta real; si el fichero aún no existe (un `Write`
     nuevo), se usa la carpeta que lo contendrá.
3. **Elegir qué repositorio es** cada ruta y en qué nivel está:
   - sube desde la ruta hasta encontrar un `.git` (`find_git_marker`) y le pregunta a git cuál es la
     raíz del repositorio, sin dejar que variables `GIT_*` del usuario lo engañen;
   - saca su huella (`repo_identity`): las URLs remotas, normalizadas para que https y ssh coincidan
     (`normalize_remote`), y los commits raíz, que sobreviven a renombrados y cambios de remoto;
   - la compara con la política (`classify_repo`), calculando el mismo hash con la misma sal
     (`hash_identity`); si el repositorio aparece en varios niveles, gana el primero del orden de
     `guard-tiers.json`;
   - si es un submódulo, revisa también el repositorio que lo contiene (`check_repo_chain`);
   - si la ruta es una carpeta **fuera** de cualquier repositorio (por ejemplo `~/proyectos`), busca
     hacia abajo los repositorios que contiene (`find_repos_below`) y los revisa todos. Si la
     carpeta es demasiado grande para revisarla (más de 5000 carpetas, 40 repositorios, 12 niveles o
     3 segundos, como la carpeta personal), se bloquea.
4. **Aplicar las reglas del nivel** (`tier_decision`):
   - para un prompt, mira el `prompt` del nivel (`allow` o `deny`);
   - para una herramienta, recorre las reglas en orden y se queda con la primera que encaja; si
     ninguna encaja, se bloquea;
   - para saber si una llamada está en un grupo (`in_tool_set`), mira el nombre de la herramienta
     contra los `tools` del grupo (con patrones). Para Bash y PowerShell, el comando se trocea en sus
     partes (`split_simple_commands`) y está en el grupo solo si **cada parte** está en sus
     `commands` (`shell_command_is_read_only`);
   - algunos comandos tienen además comprobaciones propias de las opciones que los convierten en
     escritura, que se aplican siempre que estén en la lista: `git` (solo subcomandos de lectura,
     sin `-c`), `sed` (solo `sed -n 'N,Mp'`), `find` (sin `-delete` ni `-exec`), `sort -o`... y los
     comandos que ejecutan otro comando (`xargs`, `timeout`, `env`...), cuyo comando interior tiene
     que estar en la lista también;
   - nunca cuentan como parte de un grupo: las redirecciones `>`, la sustitución de comandos
     `$(...)`, ejecutar un programa por ruta (`./cat`), variables que pueden lanzar otro programa
     (`GIT_PAGER=...`), las llamadas a .NET en PowerShell ni un `Agent` con `isolation`. Lo que no
     se puede demostrar que encaja, no encaja.
5. **Decidir**: cada repositorio que toca la acción da su resultado y gana el más estricto
   (`deny` > `ask` > `allow`); los repositorios sin nivel usan las reglas `unlisted`. Si el
   bloqueo viene de un nivel que lo bloquea todo (por ejemplo un `absolute` creado por el
   administrador), el mensaje lo dice así y no busca más.

La política la lee de `critical-repos.json`, junto al script en la carpeta de administrador, y
nunca de variables de entorno ni argumentos (eso permitiría saltársela). Para diagnosticar un
equipo: `python block_critical_repos.py --explain <carpeta>` dice qué política se está usando, en
qué nivel está esa carpeta y qué reglas tiene ese nivel.

**Su límite.** Decide *qué se puede hacer* en cada repositorio, pero la configuración de Claude
Code (modelo, servidores MCP, instrucciones...) sigue siendo la misma en todos. Más detalle y
limitaciones conocidas en [`guard/README.md`](guard/README.md).

### Opción 3: granularidad máxima por repositorio (policyHelper)

**En qué consiste.** Cada repositorio, o cada nivel, recibe su **propia configuración gestionada**
de Claude Code: por ejemplo, solo el modelo más capaz y modo plan en los repositorios de nivel alto,
otro conjunto de servidores MCP en un proyecto concreto, instrucciones distintas, una versión mínima
diferente. Se usa el ajuste nativo de Claude Code
[`policyHelper`](https://code.claude.com/docs/en/settings-reference#policyhelper): en lugar de un
fichero fijo, la configuración gestionada solo dice *qué programa ejecutar*, y lo que ese programa
devuelve es la configuración gestionada de la sesión.

**Cómo funciona.** El MDM deja en la configuración gestionada (por ejemplo la clave
`HKLM\SOFTWARE\Policies\ClaudeCode\Settings`) solo la entrada `policyHelper`, con la ruta de
`crg-policy-helper.exe`. A partir de ahí:

1. **Claude Code ejecuta el helper** antes del primer prompt de cada sesión (y de nuevo cada
   `refreshIntervalMs`, para que los cambios de política lleguen a las sesiones abiertas). Lo
   ejecuta sin argumentos y espera su salida.
2. **El `.exe` es solo un lanzador** ([`helper/crg-policy-helper.cs`](helper/crg-policy-helper.cs)).
   En Windows, `policyHelper.path` tiene que ser un ejecutable, así que este pequeño programa lee
   `launcher.cfg`, que tiene a su lado (dónde está el Python incluido y dónde está el script),
   ejecuta `python.exe -I helper\helper.py` con la salida en UTF-8 y devuelve tal cual su salida,
   sus errores y su código de salida. Si algo falla, termina con error y Claude Code se niega a
   arrancar.
3. **El script elige la configuración** ([`helper/helper.py`](helper/helper.py)):
   - carga y valida `repo-settings.json` (`load_policy`) y la política del hook, que comparten la
     lista de niveles; si algo no es válido, termina con error;
   - averigua la carpeta en la que se abrió Claude Code (siguiente apartado);
   - identifica el repositorio de esa carpeta **con el mismo código que el hook** (huella por URL
     remota y commit raíz, submódulos incluidos) en `classify_folder`;
   - escoge el perfil (`profile_of_repo`): el suyo propio si está en
     [`admin/policy/repo-profiles.txt`](admin/policy/repo-profiles.txt), que siempre sustituye al
     de su nivel aunque tenga menos `rank`; si no, el de su nivel (`high` → `profiles/high.json`, o
     el que diga `tier_profiles`). Así un repositorio puede tener las reglas del hook de un nivel y
     la configuración de otro perfil. Si el repositorio no tiene perfil, o no hay repositorio, se usa el
     `default_profile` (el baseline); si no se pudo averiguar la carpeta o git falló al
     identificar su repositorio, el `unknown_profile` (el más estricto);
   - construye la configuración (`resolve_profile`): cada perfil puede heredar de otro
     (`"extends": "baseline"`), así que se parte del baseline y se aplica encima lo que cambia el
     perfil; los objetos se mezclan clave a clave, los valores se sustituyen y las claves con `+`
     añaden a la lista heredada;
   - en `build_settings` sustituye `${CRG_PYTHON}`, `${CRG_GUARD}` y `${CRG_HOME}` por las rutas de
     la instalación, añade unas variables `CRG_SESSION_*` con la decisión y el hook
     `session_guard.py`, y lo imprime como `{"managedSettings": {...}}`;
   - si `log_decisions` está activado, apunta la decisión en
     `%LOCALAPPDATA%\ClaudeCode\repo-settings\decisions.jsonl`.
4. **Claude Code aplica esa salida** como la única configuración gestionada de la sesión. Ni
   `--settings`, ni `--model`, ni variables de entorno, ni los ficheros del usuario o del proyecto
   pueden cambiarla.

**Cómo encuentra la carpeta en la que se está ejecutando Claude Code.** Es el problema central:
Claude Code ejecuta el helper sin argumentos y no en la carpeta de la sesión, así que el helper no
puede preguntarse "¿dónde estoy?". La respuesta la tiene el propio proceso de Claude Code, y eso es
lo que hace [`helper/session_cwd.py`](helper/session_cwd.py):

1. **Sube por la cadena de procesos padre** desde el proceso del helper (`find_claude`). En Windows
   la cadena es `python.exe` ← `crg-policy-helper.exe` ← `claude.exe`, así que mira como mucho dos
   niveles; en macOS, Claude Code lanza el script directamente y basta con uno. No sigue subiendo a
   propósito: más arriba podría encontrar otra sesión de Claude que no es la que se está
   configurando.
2. **Reconoce a Claude Code por el nombre de su ejecutable**: `claude` o `claude.exe`, incluido el
   nombre que recibe tras una actualización automática (`claude.exe.old.<...>`).
3. **Lee la carpeta de trabajo de ese proceso directamente del sistema operativo**:
   - en Windows, abre el proceso (`OpenProcess`), obtiene la dirección de su PEB
     (`NtQueryInformationProcess`), el bloque donde Windows guarda los datos de arranque del
     proceso, y lee de su memoria (`ReadProcessMemory`) el campo `CurrentDirectory`;
   - en macOS (y Linux), con `ps` para la cadena de procesos y `lsof -p <pid> -d cwd` para la
     carpeta.
4. **No se fía de variables de entorno** como `PWD` o `CLAUDE_PID`: las controla el usuario y
   podrían apuntar a un repositorio menos restringido.

Si no lo consigue (por ejemplo, Claude Code instalado con npm, donde el proceso se llama `node`, o
el ejecutable renombrado), la sesión recibe el perfil más estricto.

**Durante la sesión: `session_guard.py`.** La configuración se fija al abrir la sesión, así que
el helper añade a todos los perfiles un hook más, [`helper/session_guard.py`](helper/session_guard.py),
que en cada prompt y cada acción comprueba que la sesión no se salga de su perfil:

- **lee el perfil de la sesión** de las variables `CRG_SESSION_*`. Como vienen del `env`
  gestionado, el usuario no puede falsearlas; si faltan, el helper no se ejecutó y se bloquea;
- **modos de permisos**: si el perfil tiene `allowed_permission_modes` y la sesión está en otro
  modo (por ejemplo `--permission-mode acceptEdits` en un repositorio de nivel alto), bloquea;
- **repositorios más estrictos**: para cada ruta que toca la acción, mira qué perfil le
  correspondería a ese repositorio; si tiene más `rank` que el de la sesión, bloquea ("abre una
  sesión nueva dentro de ese repositorio"). También mira los repositorios metidos dentro de otro
  (submódulos o clones en carpetas no versionadas, `repos_inside_repo`) cuando la acción puede
  recorrer toda la carpeta (Bash, o Grep/Glob sin ruta);
- **`confine_to_repo`**: si el perfil lo pide, nada fuera del repositorio de la sesión; si no se
  supo en qué repositorio empezó, la confina al repositorio de su carpeta actual y fuera de un
  repositorio no deja hacer nada.

**El hook de la opción 2 como seguridad adicional.** En la configuración actual el baseline sigue
registrando `block_critical_repos.py`, así que todos los perfiles lo heredan: las reglas de cada
nivel se siguen cumpliendo aunque un perfil esté mal escrito. Se podría quitar del baseline y dejar
que los perfiles hagan todo el trabajo, pero recomendamos mantenerlo como capa extra de seguridad.

**Las dos piezas comparten la lista.** El hook y el helper leen el mismo `critical-repos.json`: un
nivel nuevo tiene reglas para el hook (en `guard-tiers.json`) y un perfil para el helper (en
`profiles/<nivel>.json`). Las dos partes son opcionales: sin reglas, el hook le aplica las de
`unlisted`; sin perfil, el helper le da el baseline. Paso a paso, en
[`admin/README.md`](admin/README.md#adding-a-tier-step-by-step).

Lo que se instala en un equipo y lo que recibe una sesión en cada nivel, en
[`developer/`](developer/README.md). Más detalle (reglas de herencia de perfiles, qué ajustes se
pueden poner por repositorio, qué se ha verificado) en [`helper/README.md`](helper/README.md); cómo
se editan los perfiles, en [`admin/README.md`](admin/README.md).

## Qué opción elegir

| Si necesitas... | Opción |
|---|---|
| Unas reglas mínimas comunes y que nadie pueda relajarlas | 1 (conceptual; en la práctica, la 2) |
| Que ciertos repositorios sean intocables o de solo lectura para Claude | 2 (incluida en la 3) |
| Además, otra configuración de Claude Code según el repositorio (modelo, MCP, modo...) | 3 |

Lo que se despliega es la opción 3: el baseline registra el hook, así que también cumple la 2.
Todo sale de la carpeta [`admin/policy/`](admin/policy), que es la única que edita el equipo de
seguridad.

## Uso

### Si eres desarrollador

No tienes que hacer nada: ya está instalado en tu equipo. Solo **abre Claude Code dentro del
proyecto en el que vas a trabajar**.

- **"too large to check for protected repositories"**: lo abriste en una carpeta muy grande (por
  ejemplo tu carpeta personal). Ábrelo dentro de un proyecto.
- **"This repository is classified as High"**: puedes pedirle que lea, explique o revise el
  código, pero los cambios los haces tú.
- **Una petición de permiso que menciona "Medium"**: lee qué quiere cambiar y apruébalo solo si
  estás seguro.
- **Una petición de permiso que menciona "Low"**: Claude puede editar ficheros, pero pide permiso
  para ejecutar comandos que escriben o usar otras herramientas. Revisa el comando antes de
  aprobarlo.
- **"[repo-settings] ... requires the 'X' settings profile"**: la sesión se abrió en otro
  proyecto. Abre una sesión nueva dentro del proyecto en el que quieres trabajar.
- **"[repo-settings] ... allows only these permission modes"**: este proyecto no permite el modo en
  el que está la sesión. Cámbialo con Shift+Tab o arranca sin `--permission-mode`.
- **¿Crees que un proyecto tiene el nivel equivocado?** Habla con el equipo de seguridad (el
  mensaje dice con quién). No intentes saltártelo.

### Si eres del equipo de seguridad / IT

La carpeta [`admin/`](admin) es el repositorio del administrador: la lista de repositorios por
nivel, lo que permite cada nivel, un fichero de configuración por perfil (`baseline.json`,
`high.json`, `medium.json`), las herramientas que los validan y generan los ficheros de los
equipos, y el workflow de CI que lo hace en cada cambio. Las tareas habituales (añadir un
repositorio a un nivel, crear un nivel o un perfil, dar a un repositorio su propia configuración)
están paso a paso, con ejemplos, en **[admin/README.md](admin/README.md#how-to-common-tasks)**. Lo
que el MDM instala en cada equipo, en [`developer/README.md`](developer/README.md).

### Si quieres probarlo

- **En un equipo Windows, como lo instalaría el MDM** (necesita permisos de administrador, no un
  MDM): [`tests/local-install/README.md`](tests/local-install/README.md): instalarlo
  ([apartados 0 a 2](tests/local-install/README.md#0-on-a-new-machine)), probar el hook
  ([apartado 3](tests/local-install/README.md#3-tier-and-boundary-tests)) y el policyHelper
  ([apartado 4](tests/local-install/README.md#4-policyhelper-tests)), y desinstalarlo
  ([apartado 7](tests/local-install/README.md#7-uninstall-elevated)).
- **Con otra política** (niveles, perfiles o reglas de prueba) sin tocar `admin/policy/`:
  [Testing with another policy](tests/local-install/README.md#testing-with-another-policy).
- **Niveles y perfiles nuevos**: [`tests/tiers-e2e`](tests/tiers-e2e/README.md) crea una política
  de prueba con niveles y perfiles nuevos y comprueba qué recibe cada repositorio, sin
  administrador y en sesiones reales.
- **Solo el hook, sin permisos de administrador**: la instalación a nivel de usuario de
  [`guard/README.md`](guard/README.md#quicker-without-admin-user-level-setup). El usuario puede
  quitarla, así que sirve para probar los niveles, no para proteger.
- **Solo el código**: los tests de [Comandos rápidos](#comandos-rápidos) funcionan en cualquier
  sistema con Python y git, sin Claude Code.

## Requisitos y plataformas

- **Claude Code 2.1.295 o posterior**, instalado con el instalador nativo. Con la opción 3, el
  helper reconoce la sesión por el proceso `claude` / `claude.exe`: una instalación con npm o un
  ejecutable renombrado recibe el perfil más estricto.
- **Python 3.8+ y git** en cada equipo. En Windows, la instalación incluye el Python embebido.
- **Windows**: probado de principio a fin con los scripts de
  [`tests/local-install/`](tests/local-install/README.md), incluidos niveles y perfiles nuevos.
- **macOS**: el código está escrito, pero la opción 3 no está probada en macOS.
- **Linux**: el código y sus tests funcionan, y la detección de la carpeta de la opción 3 se ha
  verificado con sesiones reales.
- **Opción 3 sin *server-managed settings*** (consola de administración de claude.ai): tienen
  prioridad y el helper no llega a ejecutarse.

## Estructura del repositorio

| Ruta | Contenido |
|---|---|
| `guard/` | La lógica del hook (opción 2). Detalle en [`guard/README.md`](guard/README.md) |
| `helper/` | La lógica del policyHelper y su session guard (opción 3). Detalle en [`helper/README.md`](helper/README.md) |
| `admin/` | **Lo que va en el repositorio del administrador.** Empieza aquí si eres de seguridad / IT: [`admin/README.md`](admin/README.md) |
| `admin/policy/critical-repos.txt` | Repositorios por nivel |
| `admin/policy/guard-tiers.json` | Qué permite cada nivel (reglas sobre herramientas), sus mensajes y los grupos de herramientas |
| `admin/policy/profiles/*.json` | Configuración de cada perfil (`baseline.json`, `high.json`, `medium.json`), un `settings.json` cada uno |
| `admin/policy/repo-profiles.txt` | Repositorios con un perfil propio |
| `admin/policy/policy.json` | Perfil por defecto, perfil si no se sabe la carpeta, y qué perfil usa cada nivel |
| `admin/tools/` | Las herramientas del administrador: validar la política, explicar qué recibe un repositorio y generar los ficheros de los equipos |
| `admin/workflows/policy.yml` | El CI del repositorio del administrador: valida cada PR y publica los ficheros de los equipos |
| `developer/` | **Ejemplo de lo que queda en el equipo del desarrollador** (generado): carpeta de instalación, la managed setting y lo que recibe una sesión por nivel |
| `tests/` | Tests, e2e y los scripts para probar el policyHelper en un equipo ([`tests/README.md`](tests/README.md)) |
| `docs/` | Qué ajustes de Claude Code se pueden poner por repositorio ([`settings-coverage.md`](docs/settings-coverage.md)) |

### Ficheros de cada opción

Qué ficheros pertenecen a cada una de las [tres opciones](#las-tres-opciones) y de qué se encargan.
Las opciones 2 y 3 comparten la lista de repositorios y la herramienta que genera los ficheros de
los equipos.

| Opción | Fichero | De qué se encarga |
|---|---|---|
| **1. Baseline** | [`admin/policy/profiles/baseline.json`](admin/policy/profiles/baseline.json) | La configuración común a todas las sesiones. No tiene fichero de despliegue propio: hoy se entrega a través del policyHelper, como perfil base del que heredan los demás |
| **2. Hook** | [`guard/block_critical_repos.py`](guard/block_critical_repos.py) | El hook: evalúa cada prompt y cada llamada a una herramienta según el nivel del repositorio |
| | [`admin/policy/critical-repos.txt`](admin/policy/critical-repos.txt) | Qué repositorios hay en cada nivel (compartido con la opción 3) |
| | [`admin/policy/guard-tiers.json`](admin/policy/guard-tiers.json) | Qué permite cada nivel, sus mensajes y los grupos de herramientas |
| | [`admin/tools/build_policy.py`](admin/tools/build_policy.py) | Convierte la lista y las reglas en `critical-repos.json`, el fichero con hashes que se instala en los equipos |
| **3. policyHelper** | [`helper/crg-policy-helper.cs`](helper/crg-policy-helper.cs) y `launcher.cfg` | El lanzador `.exe` que exige Windows y la configuración que le dice dónde están Python y el script |
| | [`helper/helper.py`](helper/helper.py) | Elige el perfil de la sesión según el repositorio y construye su configuración gestionada |
| | [`helper/session_cwd.py`](helper/session_cwd.py) | Averigua en qué carpeta se abrió Claude Code, leyéndola del propio proceso |
| | [`helper/session_guard.py`](helper/session_guard.py) | Mantiene la sesión dentro de su perfil mientras dura |
| | [`admin/policy/profiles/*.json`](admin/policy/profiles) | La configuración de cada perfil (`high.json`, `medium.json`...), que hereda del baseline |
| | [`admin/policy/repo-profiles.txt`](admin/policy/repo-profiles.txt) | Repositorios con un perfil propio |
| | [`admin/policy/policy.json`](admin/policy/policy.json) | Perfil por defecto, perfil si no se sabe la carpeta y qué perfil usa cada nivel |
| | [`admin/tools/build.py`](admin/tools/build.py) | Valida toda la política y genera `repo-settings.json` y `critical-repos.json` (este último, con `build_policy.py`, también para la opción 2) |
| | [`developer/managed-settings.json`](developer/managed-settings.json) | Lo único que instala el MDM como managed setting: la entrada `policyHelper` |
| **Comunes** | [`admin/workflows/policy.yml`](admin/workflows/policy.yml) | El CI del administrador: valida cada cambio y publica los ficheros de los equipos |
| | [`admin/tools/make_examples.py`](admin/tools/make_examples.py) | Regenera los ejemplos de [`developer/`](developer/README.md) a partir de la política |

Las pruebas se reparten igual: [`test_block_critical_repos.py`](tests/test_block_critical_repos.py)
y [`test_claude_e2e.py`](tests/test_claude_e2e.py) son de la opción 2;
[`test_session_guard.py`](tests/test_session_guard.py), [`tests/e2e/`](tests/e2e/README.md) y
[`tests/local-install/`](tests/local-install/README.md) son de la opción 3; y
[`test_build.py`](tests/test_build.py) (la validación de la política) y
[`tests/tiers-e2e/`](tests/tiers-e2e/README.md) (niveles y perfiles nuevos, con el hook y el helper
reales) prueban las dos.

### Qué hace cada script

**Lo que se ejecuta en el equipo del desarrollador.** El MDM lo instala en
`C:\Program Files\ClaudeCode\repo-settings\`:

| Script | Lo ejecuta | Qué hace |
|---|---|---|
| [`guard/block_critical_repos.py`](guard/block_critical_repos.py) | Claude Code, antes de cada prompt y cada herramienta (hook del baseline) | Encuentra las rutas que toca la acción, identifica el repositorio de cada una por su huella, busca su nivel en `critical-repos.json` y aplica las reglas de ese nivel: permite, pregunta o bloquea (detalle en la [opción 2](#opción-2-baseline--granularidad-por-criticidad-hook)). Con `--explain <carpeta>` dice qué política hay instalada y en qué nivel está esa carpeta, sin cambiar nada |
| [`helper/crg-policy-helper.cs`](helper/crg-policy-helper.cs) | Claude Code, al abrir cada sesión y cada `refreshIntervalMs` (el `policyHelper`) | Lanzador en C# (Windows exige un `.exe`). Lee `launcher.cfg`, ejecuta `python.exe -I helper\helper.py` y devuelve su salida, sus errores y su código de salida tal cual, en UTF-8. Si no puede, termina con error y Claude Code no arranca |
| [`helper/helper.py`](helper/helper.py) | El lanzador | El policyHelper: averigua dónde se abrió la sesión, elige el perfil del repositorio, lo combina con los perfiles de los que hereda y devuelve `{"managedSettings": ...}` (detalle en la [opción 3](#opción-3-granularidad-máxima-por-repositorio-policyhelper)) |
| [`helper/session_cwd.py`](helper/session_cwd.py) | `helper.py` | Encuentra el proceso `claude` que lanzó el helper y lee su carpeta de trabajo del sistema operativo (PEB en Windows, `lsof` en macOS/Linux), sin fiarse de variables de entorno |
| [`helper/session_guard.py`](helper/session_guard.py) | Claude Code, antes de cada prompt y cada herramienta (hook que añade el helper a todos los perfiles) | Mantiene la sesión dentro de su perfil: modos de permisos permitidos, ningún repositorio con un perfil más estricto y, con `confine_to_repo`, nada fuera del repositorio |

**Lo que usa el administrador.** Se ejecuta en el repositorio del administrador y en su CI, nunca
en los equipos:

| Script | Qué hace |
|---|---|
| [`admin/tools/build.py`](admin/tools/build.py) | La herramienta principal. `--check [--strict]` valida toda la política: JSON correcto, claves de los perfiles contra la referencia oficial de Claude Code (con sugerencias para las erratas), `extends` y `rank`, modos de permisos, `policy.json`, reglas de `guard-tiers.json`, y nombres de nivel o perfil que parecen erratas. Distingue errores, avisos (que con `--strict` también hacen fallar el CI) y notas (informativas). `--explain <url o carpeta>` dice en qué nivel está un repositorio, qué perfil gana y por qué, y la configuración exacta que recibirá una sesión allí. `--out <carpeta>` genera `critical-repos.json` y `repo-settings.json`, los ficheros que se instalan en los equipos |
| [`admin/tools/build_policy.py`](admin/tools/build_policy.py) | Lo usa `build.py` para la parte del hook. Lee `critical-repos.txt` y `guard-tiers.json`, clona el historial de cada repositorio listado (sin el contenido de los ficheros) para obtener su primer commit, calcula los hashes con una sal nueva y escribe `critical-repos.json` con los repositorios de cada nivel, las reglas y los grupos de herramientas. Si un repositorio no se puede clonar, falla en vez de publicar una lista incompleta. Los niveles usados en la lista pero no definidos reciben las reglas de `unlisted` |
| [`admin/tools/make_examples.py`](admin/tools/make_examples.py) | Regenera `developer/` a partir de la política: la managed setting, `launcher.cfg`, los dos ficheros de política y lo que recibe una sesión en cada nivel |
| [`admin/tools/settings-reference.md`](admin/tools/settings-reference.md) | No es un script: es una copia de la referencia oficial de ajustes de Claude Code, que `build.py` usa para validar las claves. Hay que actualizarla cuando Claude Code añade ajustes |
| [`admin/workflows/policy.yml`](admin/workflows/policy.yml) | El CI del repositorio del administrador. En cada PR ejecuta `build.py --check --strict`; al hacer merge en `main`, `build.py --out` y publica los ficheros con su `SHA256SUMS` en la release `policy-latest`, de donde los coge el MDM. Descarga este repositorio (`LOGIC_REPO`) para validar con el mismo código que se ejecuta en los equipos |

**Las pruebas.** Nada de esto se instala en producción:

| Script | Qué hace |
|---|---|
| [`tests/test_block_critical_repos.py`](tests/test_block_critical_repos.py) | Tests del hook con repositorios git reales creados en una carpeta temporal: niveles de serie, niveles y reglas definidos por la política, rutas de Git Bash, submódulos, carpetas que contienen repositorios, política con hashes, fallos que deben bloquear y el clasificador de comandos de lectura |
| [`tests/test_build.py`](tests/test_build.py) | Rompe la política de una en una de las formas habituales (erratas, `extends` a perfiles que no existen, reglas inválidas, niveles sin definir...) y comprueba que `build.py --check` lo detecta con el mensaje correcto |
| [`tests/test_session_guard.py`](tests/test_session_guard.py) | Tests del session guard con eventos simulados sobre repositorios de prueba: subir de perfil, `confine_to_repo`, modos de permisos, repositorios anidados |
| [`tests/test_claude_e2e.py`](tests/test_claude_e2e.py) | Sesiones reales de `claude -p` en un repositorio de cada nivel, contra la instalación que tenga el equipo: comprueba en disco qué se ha leído y escrito |
| [`tests/tiers-e2e/tiers_kit.py`](tests/tiers-e2e/tiers_kit.py) | Crea una política de prueba con niveles y perfiles nuevos (y niveles a los que les falta una parte) y comprueba qué recibe cada repositorio: `check`, sin administrador, con el hook y el helper reales; `live`, con sesiones reales |
| [`tests/e2e/`](tests/e2e/README.md) | Kit de cobertura de ajustes por repositorio: `setup_fixtures.py` crea repositorios y una política de prueba, `run_coverage.py` abre sesiones reales y comprueba ajuste por ajuste (modelo, MCP, `claudeMd`, idioma, permisos...) que cada repositorio recibe su perfil y que los intentos de saltárselo no funcionan. `dummy_mcp.py` y `session_probe_hook.py` son un servidor MCP y un hook de prueba |
| [`tests/local-install/`](tests/local-install/README.md) | Hace de MDM en un equipo Windows: `make_package.py` monta la carpeta de instalación (compila el `.exe`, copia Python y los scripts, genera la política), `install-test.ps1` la instala en Program Files y escribe la managed setting, `uninstall-test.ps1` lo quita todo |
| [`tests/hierarchy/`](tests/hierarchy/README.md) | `swap-in.ps1` sustituye tus ajustes de usuario por unos que intentan desactivarlo todo, para comprobar a mano que las managed settings ganan; `restore.ps1` los devuelve |
| [`docs/make_coverage.py`](docs/make_coverage.py) | Genera `docs/settings-coverage.md`: cada ajuste de la referencia, si se puede poner por repositorio y si los e2e lo han verificado |

## Documentación

Cada carpeta tiene su README, en inglés. Qué hay en cada uno:

**[`admin/README.md`](admin/README.md): la guía del administrador.** Todo lo que hace falta para
editar la política: qué es cada fichero de `admin/policy/`, las tareas habituales paso a paso
(añadir un repositorio a un nivel, darle un perfil propio, crear un nivel o un perfil), qué
recibe un repositorio según dónde esté listado, cómo se escriben las reglas de cada nivel, cómo
heredan los perfiles unos de otros (`extends`, `+`), cómo validar, publicar y cuándo llegan los
cambios a los equipos.
[Tareas habituales](admin/README.md#how-to-common-tasks) ·
[Qué recibe un repositorio](admin/README.md#what-a-repository-gets-depending-on-where-it-is-listed) ·
[Flujo de cada cambio](admin/README.md#day-to-day-workflow) ·
[Cómo se escriben y reconocen los repositorios](admin/README.md#how-repositories-are-written-and-recognised) ·
[Añadir un repositorio a un nivel](admin/README.md#add-a-repo-to-an-existing-tier) ·
[Darle un perfil propio](admin/README.md#give-one-repo-a-profile-of-its-own) ·
[Crear un perfil](admin/README.md#create-a-profile) ·
[Añadir un nivel paso a paso](admin/README.md#adding-a-tier-step-by-step) ·
[Qué permite cada nivel](admin/README.md#what-each-tier-allows-guard-tiersjson) ·
[Perfiles](admin/README.md#settings-per-repository-profiles) ·
[El bloque `$profile`](admin/README.md#the-profile-block) ·
[Cómo se heredan los perfiles](admin/README.md#how-inheritance-merges) ·
[Ver qué recibe un repositorio](admin/README.md#check-what-a-repo-gets) ·
[Cuándo se aplican los cambios](admin/README.md#when-changes-take-effect) ·
[Validar](admin/README.md#before-publishing-check) ·
[Publicar (CI)](admin/README.md#publish)

**[`guard/README.md`](guard/README.md): el hook (opción 2).** Qué comprueba en cada prompt y cada
herramienta, con qué managed settings se registra, cómo probarlo (también sin administrador, como
hook de usuario) y sus limitaciones conocidas.
[Qué hace](guard/README.md#what-it-does) ·
[Con qué managed settings se ejecuta](guard/README.md#the-managed-settings-it-runs-with) ·
[Probarlo](guard/README.md#testing) ·
[Solo el hook, sin administrador](guard/README.md#quicker-without-admin-user-level-setup) ·
[Limitaciones](guard/README.md#known-limits)

**[`helper/README.md`](helper/README.md): el policyHelper y el session guard (opción 3).** Cómo
elige el helper la configuración de cada sesión, qué se ha verificado en sesiones reales, lo que
se descubrió por el camino (comportamientos de Claude Code no documentados) y sus limitaciones.
[Cómo funciona](helper/README.md#how-it-works) ·
[Qué se ha verificado](helper/README.md#what-was-verified-windows-11-claude-code-21301) ·
[Hallazgos y limitaciones](helper/README.md#findings-and-limitations) ·
[Estructura](helper/README.md#layout) ·
[Inicio rápido](helper/README.md#quick-start)

**[`developer/README.md`](developer/README.md): lo que queda en el equipo del desarrollador.** La
carpeta que instala el MDM, la única managed setting (`policyHelper`), de dónde sale cada fichero
en producción y la configuración que recibe una sesión en cada nivel. Es un ejemplo generado a
partir de la política.
[Carpeta de instalación](developer/README.md#the-install-folder-admin-only) ·
[De dónde sale cada fichero](developer/README.md#where-each-file-comes-from-in-production) ·
[Qué recibe una sesión](developer/README.md#what-a-session-receives) ·
[macOS](developer/README.md#macos)

**[`tests/README.md`](tests/README.md): el índice de los tests.** Qué prueba cada uno y qué
necesita (solo Python y git, Claude Code, permisos de administrador...).

**[`tests/local-install/README.md`](tests/local-install/README.md): probarlo en un equipo Windows
como lo instalaría el MDM.** Cómo usar `install-test.ps1`, `uninstall-test.ps1` y
`make_package.py`, y las pruebas a mano y automáticas del hook y del policyHelper, la jerarquía de
ajustes y el fail-closed. También cómo probar con otra política sin tocar `admin/policy/`.
[Preparar el equipo](tests/local-install/README.md#0-on-a-new-machine) ·
[Instalar](tests/local-install/README.md#1-install-elevated-powershell) ·
[Comprobar que está activo](tests/local-install/README.md#2-check-that-the-policy-is-in-force) ·
[Probar el hook](tests/local-install/README.md#3-tier-and-boundary-tests) ·
[Probar el policyHelper](tests/local-install/README.md#4-policyhelper-tests) ·
[Jerarquía de ajustes](tests/local-install/README.md#5-settings-hierarchy-test) ·
[Fail-closed](tests/local-install/README.md#6-fail-closed-test-elevated) ·
[Desinstalar](tests/local-install/README.md#7-uninstall-elevated) ·
[Con otra política](tests/local-install/README.md#testing-with-another-policy)

**[`tests/tiers-e2e/README.md`](tests/tiers-e2e/README.md): niveles y perfiles nuevos.** Crea una
política de prueba con niveles y perfiles nuevos (y niveles a los que les falta la parte del hook
o la del perfil) y comprueba qué recibe cada repositorio, primero sin administrador y luego en
sesiones reales.

**[`tests/e2e/README.md`](tests/e2e/README.md): cobertura ajuste por ajuste.** Abre sesiones
reales contra el policyHelper instalado y comprueba que cada repositorio recibe cada ajuste de su
perfil (modelo, MCP, `claudeMd`, permisos...) y que los intentos de saltárselo no funcionan.

**[`tests/hierarchy/README.md`](tests/hierarchy/README.md): ajustes hostiles.** Cómo usar
`swap-in.ps1` y `restore.ps1` para poner unos ajustes de usuario que intentan desactivarlo todo y
comprobar a mano que las managed settings ganan.
[Pasos](tests/hierarchy/README.md#steps) ·
[Comprobaciones](tests/hierarchy/README.md#checks-in-any-repo)

**[`docs/settings-coverage.md`](docs/settings-coverage.md): qué se puede configurar por
repositorio.** Cada ajuste de la referencia de Claude Code, si el policyHelper puede ponerlo por
repositorio y si los e2e lo han verificado. Lo genera `docs/make_coverage.py`.

## Comandos rápidos

```powershell
python tests\test_block_critical_repos.py          # tests del hook
python admin\tools\build.py --check --strict       # validar la política (lo que ejecuta el CI)
python admin\tools\build.py --explain <url|dir>    # en qué nivel está un repositorio y qué configuración recibe
python tests\test_build.py                         # tests del validador de la política
python tests\test_session_guard.py                 # tests del session guard
python -I admin\tools\make_examples.py             # regenerar developer/ tras cambiar la política
python tests\tiers-e2e\tiers_kit.py setup <dir>    # política de prueba con niveles y perfiles nuevos
python tests\tiers-e2e\tiers_kit.py check <dir>    #   ...y comprobarla sin administrador
# como administrador, para probarlo en un equipo:
powershell -ExecutionPolicy Bypass -File tests\local-install\install-test.ps1
powershell -ExecutionPolicy Bypass -File tests\local-install\uninstall-test.ps1
```

## Limitaciones conocidas

Las principales, con el detalle en [`guard/README.md`](guard/README.md#known-limits) y
[`helper/README.md`](helper/README.md#findings-and-limitations):

- El hook ve las rutas que aparecen escritas en una acción, no las que un comando construye
  mientras se ejecuta (`$(...)`, un script que elige la carpeta).
- Un repositorio sin `.git` (descargado como ZIP) no tiene huella que comparar.
- El hook busca repositorios dentro de las carpetas que están fuera de un repositorio, pero no
  dentro de un repositorio: si hay un repositorio protegido clonado dentro de otro (no como
  submódulo), un Grep o un `grep -r` sobre el exterior lo alcanza. Con la opción 3 lo cubre
  `session_guard.py`; con el hook solo, no.
- Clonar un repositorio protegido no se bloquea; sí todo lo que se haga con él después.
- Un administrador local puede cambiar cualquier cosa en su equipo; el MDM lo restaura, pero no
  al instante.
- Las reglas de los niveles son sobre herramientas y grupos de comandos; todavía no hay reglas
  sobre comandos concretos (por ejemplo, bloquear solo `git push`).
- La opción 3 se basa en un comportamiento no documentado de Claude Code (cómo lanza el helper):
  conviene repetir las pruebas de [`tests/e2e`](tests/e2e/README.md)
  con cada versión nueva antes de desplegarla.
