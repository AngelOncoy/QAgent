# Java con Gradle (#310)

El adaptador Java distingue Maven y Gradle. Un `pom.xml` raíz conserva la prioridad
Maven. La ausencia de POM no impide las unitarias de un proyecto Gradle admitido.
El análisis inicial es estático; reconocer descriptores no garantiza compilación.

## Alcance inicial

| Aspecto | Admitido |
|---|---|
| Construcción | Gradle 9.8.2 con JDK 25 de la imagen Java; DSL Groovy y Kotlin. |
| Estructura | Simple o un build con varios módulos Java y dependencias `project`. Raíz agregadora sin build admitida. |
| Fuentes | Java en `src/main/java` y recursos en `src/main/resources` por módulo. |
| Compilación | `options.release` entre 8 y 25; toolchain ausente o JDK 25. |
| Pruebas | JUnit Jupiter 5: Humo, Estándar y repetición de aprobadas sin IA. |
| Dependencias | Maven HTTPS público, versiones fijas, catálogos, locks y metadatos conservados. |
| Medición | JUnit XML y JaCoCo del módulo seleccionado; atribución por clase/método/descriptor. |

No se admiten Android, fuentes Kotlin/Scala/Groovy, plugins externos/convenios,
`buildSrc`, builds compuestos, JPMS, procesadores de anotaciones, fuentes generadas,
source sets adicionales, archivos externos, repositorios privados ni versiones
dinámicas/changing/SNAPSHOT. Una configuración excluida se diagnostica; no se omite
para hacer pasar la construcción. Spring, PIT y arquitectura con Gradle requieren
una ampliación posterior: no se ofrecen como capacidades implementadas.

## Flujo y aislamiento

1. El host lee descriptores y metadatos wrapper; nunca ejecuta `gradle`, `gradlew`,
   un JAR del usuario ni Java del proyecto.
2. Docker obtiene el modelo efectivo sobre una copia, sin red. Se validan rutas,
   módulos, plugins, fuentes y toolchain antes de utilizarlo.
3. Un contenedor no privilegiado resuelve estrictamente las dependencias con red,
   sin ejecutar tareas de prueba. Se comprueba de nuevo la resolución offline.
4. Una imagen guarda la caché preparada. Su Dockerfile solo copia la caché; no
   evalúa scripts del proyecto durante `docker build`.
5. Se compila producción seleccionada y sus dependencias dentro de Docker offline
   **antes de llamar al Planner o Generator**. Un fallo técnico bloquea la IA.
6. Un source set y una tarea propios compilan y ejecutan exclusivamente el test
   generado seleccionado. Las fuentes y los tests originales se conservan.
7. Cada intento usa copia, caché escribible privada, compilados e informes nuevos.
   No se ejecutan `test`, `check` o `build` del proyecto ni su suite original.

Solo la preparación de dependencias tiene red. Los límites configurados de Java
se aplican a los contenedores; por defecto, 4 CPU, 4 GiB y 300 segundos, recortando
CPU a la disponibilidad de Docker. La preparación puede necesitar varias etapas,
cada una con su límite. Cancelación, OOM y timeout se informan como fallos técnicos.

## Wrapper y reutilización

Se utiliza la distribución fijada por QAgent. Si hay wrapper, su URL debe declarar
la distribución oficial `bin` de esa misma versión; un SHA declarado debe coincidir
con el de la receta. No se ejecutan ni actualizan los scripts o el JAR wrapper.
Otra versión o URL produce un diagnóstico, sin sustitución silenciosa.

La imagen se identifica por el snapshot saneado completo, herramientas, política,
ID inmutable de imagen base y límites. Cambiar un módulo, fuente, recurso, catálogo,
lock, wrapper o input adicional invalida la preparación. Secretos y salidas no se
publican. La compilación previa se repite: no se reutilizan clases ni informes.

Las claves de specs y pruebas incluyen el contexto Gradle completo. Si ese contexto
no puede verificarse, se deshabilita la reutilización. La imagen efectiva se verifica
separadamente al repetir pruebas guardadas. No se reescriben resultados históricos.

## Comprobación reproducible

Desde la raíz de QAgent en PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/lenguajes/test_issue310_gradle_app.py tests/lenguajes/test_issue310_gradle_ejecucion.py tests/sandbox/test_issue310_gradle_inspeccion.py tests/sandbox/test_issue310_gradle_modelo.py tests/sandbox/test_issue310_gradle_cache.py tests/sandbox/test_issue310_gradle_preparacion.py -q
.\.venv\Scripts\python.exe -m pytest tests/sandbox/test_issue310_gradle_modelo_docker.py tests/sandbox/test_issue310_gradle_ejecucion_docker.py tests/sandbox/test_issue310_gradle_cache_docker.py tests/sandbox/test_issue310_gradle_app_docker.py --docker -q -s
.\.venv\Scripts\python.exe test.py
```

Las pruebas usan IA simulada o respuestas grabadas: cero tokens reales. Un defecto
sembrado debe producir un fallo JUnit con el esperado intacto. Un resultado correcto
debe aprobarse y poder repetirse sin crear clientes IA. Una dependencia ausente o
configuración no admitida debe detener el flujo, sin atribuir un bug al método.

Decisión y límites: [ADR-024](../decisiones/ADR-024-ejecucion-java-gradle.md).
La aprobación de este cambio corresponde a la revisión del PR por el equipo.
