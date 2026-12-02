# ADR-026: Ejecución Java con Gradle en un alcance inicial verificable

- Fecha: 2026-11-25.
- Issue: #310. Épica relacionada: EP-12 (#174), sin reabrir su alcance histórico.
- Estado: Autorizado para desarrollo por AlejoCY el 25/11/2026; implementación para revisión mediante PR. La autorización no sustituye la aprobación del equipo.
- Base revisada: develop en d531f9a; rama feat/310-java-gradle.
- Relacionados: ADR-007/008/009/017/018/019/020/021/022/023; matriz de pruebas #309.

## Contexto comprobado

El ejecutor Java exige pom.xml y comunica que Gradle no está admitido. La imagen
incluye Gradle y existe una receta de descarga, pero no un recorrido Gradle completo
de admisión, precompilación, generación, ejecución, cobertura y reutilización.
La receta recoge descriptores de la raíz; no reconstruye un proyecto multimódulo.
Su resolver usa lenientConfiguration y no demuestra que el entorno esté completo.
Precompilación y claves de entorno recientes siguen teniendo reglas específicas Maven.

Esta decisión propone ampliar el adaptador Java por gestor de construcción.
No basta con eliminar el rechazo de proyectos sin POM ni con ejecutar gradle test.
AlejoCY indicó continuar con esta propuesta el 25/11/2026, sin repetir la solicitud
de confirmación. Esta autorización permite desarrollar; no certifica pruebas,
compatibilidad ni aprobación final del PR por el equipo.

## Alcance inicial propuesto

| Aspecto | Decisión propuesta |
|---|---|
| Lenguaje de producción | Java; plugins estándar java y java-library. |
| DSL de construcción | Groovy (.gradle) y Kotlin (.gradle.kts); Kotlin DSL no implica soporte de fuentes Kotlin. |
| Estructura | Proyecto simple y un build multimódulo con dependencias project internas; raíz agregadora sin build propio admitida. |
| Fuentes y recursos | src/main/java y src/main/resources por módulo, dentro de la raíz; sin fuentes generadas o raíces personalizadas en esta etapa. |
| Identidad de módulo | Ruta Gradle y directorio obtenidos del modelo dentro de Docker, nunca deducidos solo del nombre del archivo. |
| Dependencias | Repositorios públicos, versiones fijas, catálogo local gradle/libs.versions.toml y locks/metadatos de verificación conservados. |
| Pruebas | JUnit Jupiter 5; unitarias en Humo, Estándar y repetición de aprobadas. |
| Cobertura | JaCoCo XML del módulo seleccionado, atribuido a clase y descriptor del método, incluidas sobrecargas. |
| Originales | Solo lectura del proyecto original; scripts auxiliares, tests, compilación y salidas en copias desechables. |

No se habilitan Android, Kotlin/Scala/Groovy de producción, composite builds,
includeBuild, buildSrc, plugins de convención propios, JPMS, tests de integración,
TestNG/JUnit Vintage, servicios reales, repositorios privados, credenciales,
dependencias locales externas, versiones dinámicas/changing ni SNAPSHOT.
Los plugins externos, procesadores de anotaciones y generación de fuentes quedan
fuera de la primera matriz. No se promete equivalencia con un build Gradle arbitrario.
Spring MockMvc, PIT y arquitectura Gradle requieren validación específica posterior;
la interfaz no los ofrecerá como capacidades de este gestor en esta entrega.

## Versiones, JDK y wrapper

Se propone Gradle 9.8.2, la versión fijada en Dockerfile.java, con el JDK 25 de
esa imagen. Antes de declararla verificada se comprobarán distribución, SHA-256,
gradle --version y java -version en Docker. La documentación oficial sitúa el
soporte para ejecutar Gradle sobre Java 25 a partir de Gradle 9.1.0; esto no prueba
la compatibilidad de cada proyecto ni sustituye las pruebas de la versión fijada.

Se respetará options.release dentro del rango 8–25 admitido por el JDK disponible,
con pruebas representativas en 8, 17, 21 y 25. Una toolchain que exija otro JDK se
rechazará antes de IA: no se sustituye silenciosamente ni se descarga otro JDK.
Se deshabilitará el aprovisionamiento automático de toolchains en el sandbox.

El wrapper se tratará como declaración de versión, no como ejecutable de confianza.
Se leerá gradle/wrapper/gradle-wrapper.properties sin ejecutar gradlew, gradlew.bat
ni el JAR aportado. Se admitirá únicamente la distribución oficial bin de la misma
versión fijada; si declara checksum, deberá coincidir con el verificado por QAgent.
URLs personalizadas, versiones diferentes, propiedades ambiguas o scripts wrapper
sin declaración verificable producirán un diagnóstico. No se actualizará el wrapper.
Sin wrapper se mostrará explícitamente la versión fija usada por QAgent.
Esta política es una limitación deliberada respecto del wrapper habitual de Gradle.

## Detección y modelo del proyecto

Con pom.xml raíz se conserva la prioridad Maven actual. Sin POM se detectarán
build.gradle, build.gradle.kts o settings Gradle de una raíz agregadora. Dos DSL
competidores para el mismo archivo o una selección ambigua se diagnosticarán.
No se cambia la elección Maven de proyectos mixtos como efecto secundario.

El host inspeccionará rutas, tamaños y metadatos; no evaluará Groovy/Kotlin ni
pretenderá reconstruir Gradle mediante expresiones regulares. Dentro de Docker,
una herramienta propia consultará proyectos, directorios, source sets, plugins,
toolchains y dependencias. El modelo exportado será dato no confiable: se validarán
schema, rutas contenidas en la copia, tamaños, identidad y selección antes de usarlo.
Configuraciones excluidas se rechazarán; no se borrarán para forzar compatibilidad.

## Preparación y construcción antes de IA

Se tomará una copia estable sin credenciales, .git, .qagent, caches ni salidas de
construcción. No se enviarán variables del host, claves, socket Docker ni el home
del usuario. Gradle ejecuta código de configuración al leer scripts y plugins:
por ello también la preparación ocurre en un contenedor aislado y con recursos
acotados, nunca en el host ni con montajes escribibles del proyecto original.

Solo la etapa de preparación tendrá red para resolver artefactos. Usará el usuario
sin privilegios del sandbox, filesystem raíz de solo lectura, directorios de
trabajo temporales, límites efectivos Java y cancelación. El resolver será estricto:
una dependencia ausente impide publicar una cache como lista. Se resolverán las
configuraciones necesarias de los módulos elegidos y sus dependencias, además de
JUnit, launcher y JaCoCo del ejecutor, sin solicitar las tareas test/check/build.

Las dependencias internas no se buscarán como artefactos remotos. La preparación
debe distinguir project dependencies y descargar los artefactos externos que su
construcción necesita. Se validará expresamente la disponibilidad offline de Kotlin
DSL y plugins; copiar solo modules-2 no se considerará prueba suficiente.

Se guardará únicamente una cache de herramientas/dependencias identificada y
validada, nunca una imagen con credenciales o resultados del proyecto. Cada uso
tendrá un Gradle User Home escribible propio y una base de cache inmutable.
Después se comprobará la compilación de producción y recursos de la selección y
sus dependencias, con --offline y red Docker none, antes de Planner/Generator.
Esto adapta ADR-020; un fallo no consume IA ni demuestra un bug del método.

## Ejecución de las pruebas elegidas

Un script de inicio controlado por QAgent añadirá un source set y tareas reservadas
en la copia. Compilará únicamente los tests generados seleccionados contra las
clases de producción y dependencias permitidas; no incluirá clases ni fuentes de
los tests originales. Se conservarán las dependencias originales, sin sustituir
versiones para lograr éxito. JUnit/JaCoCo adicionales usarán configuraciones
propias con versiones de la receta; cualquier conflicto deberá diagnosticarse.

Una tarea Test propia usará JUnit Platform, selección exacta y salidas XML propias.
No se invocará test/check/build del proyecto. Antes de ejecutar se comprobará que
el grafo de tareas no incorpora otras tareas Test ni tareas personalizadas fuera
del alcance admitido; si las incorpora se rechazará, en lugar de omitirlas con skips.
Esto limita las tareas solicitadas; no afirma demostrar que un script arbitrario
de configuración carezca de efectos. El aislamiento sigue siendo obligatorio.

JaCoCo tendrá un archivo de ejecución nuevo por intento y un informe del módulo
seleccionado, también si una aserción falla. No se reutilizarán clases compiladas,
directorios escribibles, informes ni veredictos entre objetivos o corridas.
Suite vacía, casos omitidos, XML incoherente o cobertura ausente nunca equivalen
a prueba aprobada. Los guardrails y el contrato esperado se conservan intactos.

## Caché, límites y diagnóstico

La huella de preparación incluirá rutas/contenido de entradas de la copia estable,
scripts/settings de todos los módulos, propiedades, catálogo, locks, verificación,
metadatos wrapper, política, herramientas auxiliares e ID de imagen. Las fuentes
se incluyen conservadoramente: un script puede usarlas al configurar el build.
Se excluyen secretos y salidas; no se ignoran inputs necesarios sin diagnosticarlo.
La compilación previa se repite por módulo seleccionado en una copia nueva: no se
guarda una aprobación de compilación ni se reutilizan clases Gradle.
Las claves de specs/pruebas de ADR-023 incorporarán los inputs Gradle y la imagen;
sin un contexto completo no se reutilizan aprobaciones. No se reescriben históricos.

Todas las etapas ejecutables heredarán CPU, memoria y tiempo efectivos de Java
(actualmente hasta 4 CPU, 4 GiB y 300 s por contenedor, sujetos a configuración y
disponibilidad). No se elevan automáticamente para aceptar un proyecto. Se respetan
los límites de disco del equipo. Exceder tiempo/memoria/disco, cancelar o perder
un informe produce un diagnóstico técnico, no un fallo funcional ni un porcentaje.
Lecturas/modelos tendrán tamaños acotados y errores explícitos; no habrá truncado
silencioso de módulos o de cobertura. Se reutilizará la propiedad y limpieza de
recursos por corrida de ADR-021, sin detener contenedores de otras corridas.

Se distinguirán gestor/versión/configuración no admitidos, resolución incompleta,
compilación de producción, compilación del test, ejecución JUnit y cobertura.
Los logs estarán acotados y saneados. Una excepción del entorno no se convertirá
en bug; una aserción incumplida seguirá las reglas actuales y su origen documentado
o inferido. Inferencia mantiene la etiqueta regresión/hallazgo a revisar.

## Integración y alternativas

La selección Maven/Gradle y los comandos vivirán en el adaptador/preparadores Java.
Se reutilizarán los puertos de construcción, ejecución, sesión, resultados y
vigencia. Si falta un puerto común, se añadirá neutral al gestor con pruebas Maven;
no se introducirán decisiones Gradle en el orquestador ni rutas de ejecución host.
La interfaz mostrará gestor, versión comprobada, capacidades y motivos de bloqueo.
No se habilitarán perfiles o tipos de prueba sin ejecutor validado.

Se descartan ejecutar gradlew en el host, traducir el proyecto a un POM artificial,
usar cualquier versión de Gradle ignorando el wrapper, depender solo de --tests
sobre la suite original o activar Gradle por la mera presencia de la herramienta.
La alternativa mínima es mantener el diagnóstico actual sin ejecución Gradle;
este ADR propone el soporte acotado anterior sin dependencias Python nuevas.

## Validación exigida antes de habilitar

| Grupo | Evidencia requerida |
|---|---|
| Admisión | Groovy/Kotlin DSL, raíz simple/agregadora, módulos, wrapper coincidente/incorrecto, toolchain incompatible y configuraciones excluidas. |
| Dependencias | Descarga estricta, artefacto ausente, catálogo/locks conservados, cambios de módulo que invalidan cache y repetición totalmente offline. |
| Ejecución | JUnit correcto y defecto intencional; test original que falla sin ser ejecutado; objetivo con sobrecargas y clase real; cero suites vacías aprobadas. |
| Multimódulo | Método de módulo consumidor con dependencia project local y externa; compilación de dependencias y atribución de cobertura solo al objetivo. |
| Integridad | Originales sin cambios, guardrails positivos/negativos, null/vacíos, expectativas preservadas y resultados inferidos diferenciados. |
| Recursos | Timeout, cancelación, limpieza propia, corridas simultáneas, cache corrupta y prohibición de reutilizar compilados/informes ajenos. |
| Regresión | Humo/Estándar/repetición Gradle, suites Maven existentes, Ruff, pruebas sin API real y fixtures Docker con proveedor grabado. |
| Aplicación | Apertura local y URL Git de fixtures reproducibles; pantallas reales de preparación/resultados y bloqueo explícito de perfiles excluidos. |

Los fixtures fijarán sus revisiones y esperados; no se deducirán resultados de
ejecutar el código. La validación registrará versiones reales, comandos, tiempos,
casos ejecutados y restricciones. La matriz reproducible está en
`tests/sandbox/test_issue310_gradle_*` y `tests/lenguajes/test_issue310_gradle_*`.
Los resultados reales se registran en el informe local de evidencia; el ADR no
sustituye la ejecución de esa matriz.

## Aprobación y referencias

Autorización para desarrollar registrada: AlejoCY, 25/11/2026, mediante indicación
de continuar tras presentar la propuesta. La revisión técnica final será mediante
PR a develop; no se atribuye una aprobación del equipo todavía inexistente.
Las comprobaciones Docker y de interfaz siguen siendo necesarias para habilitarlo.

- [Issue #310 y criterios](https://github.com/AngelOncoy/QAgent/issues/310).
- [Compatibilidad de Gradle y Java](https://docs.gradle.org/current/userguide/compatibility.html).
- [Wrapper: versión y verificación](https://docs.gradle.org/current/userguide/gradle_wrapper.html).
- [Dependencias, modo offline y cache](https://docs.gradle.org/current/userguide/dependency_caching.html).
- [Pruebas Java/JUnit y source sets](https://docs.gradle.org/current/userguide/java_testing.html).
- [Plugin JaCoCo e informes](https://docs.gradle.org/current/userguide/jacoco_plugin.html).

Referencias consultadas el 25/11/2026. Las páginas current cambian de versión;
la versión efectiva admitida se fijará y verificará en la evidencia de Docker.
