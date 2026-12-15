# Pruebas End-to-End (E2E) de QAgent

Una corrida, el 15/12/2026, sobre el commit `a3cb589` (develop `addcbf3` más esta documentación), en Windows 11 con Docker 29.10.1 y Python 3.11. **12 de 14 casos pasan**; los 2 que fallan son defectos reales de Java, descritos abajo.

Cada caso recorre el flujo completo que haría un usuario: análisis del proyecto, Planner, Generator, Reviewer, ejecución de las pruebas generadas en el **sandbox Docker real sin red**, y almacenamiento de resultados, historial e informe. La IA es simulada o usa respuestas grabadas (`QAGENT_FAKE_LLM=1`), así que el resultado es determinista y no se llama a ninguna API. Los bancos tienen defectos sembrados conocidos, y cada prueba sabe de antemano qué funciones deben aprobarse y cuáles deben salir como `bug_detectado`.

## Resultados por lenguaje

| Lenguaje | Casos | Pasan | Qué recorre |
| --- | --- | --- | --- |
| Python | 3 | 3 | Corrida con bugs sembrados; mutación con mutmut solo en críticas; repetir y reutilizar |
| Python API (FastAPI) | 3 | 3 | TestClient generado detecta exactamente los 3 bugs del banco |
| Java (Maven) | 3 | 1 | Desde la entrada de escritorio hasta resultados y regresión; PIT; regresión |
| Java Spring | 1 | 1 | MockMvc y Mockito reales: detecta el bug y omite lo no declarado |
| Java Gradle | 2 | 2 | Aplicación Gradle completa y regresión sin IA (Groovy y Kotlin DSL) |
| JavaScript/TypeScript | 1 | 1 | Tres agentes y Vitest: detecta tres bugs y guarda métricas |
| React | 1 | 1 | Vitest, Testing Library y jsdom |

## Fallas encontradas

| Caso | Qué pasa | Origen |
| --- | --- | --- |
| `test_profundo_java_usa_pit_y_regresion_reutiliza_score` | Maven rechaza el `pom.xml`: *"Expected root element 'project' but found 'ns0:project'"* | **Defecto del caso de prueba.** La prueba reescribe el POM con `xml.etree` sin registrar el espacio de nombres de Maven, y queda el prefijo `ns0:`. No depende del sistema operativo |
| `test_entrada_de_corrida_java_guarda_resultados_para_la_aplicacion` | La primera corrida aprueba, pero la regresión marca `requiere_corrida_nueva` con motivo `huella_distinta` aunque el código no cambió | **Probable defecto de QAgent en Windows.** Los archivos del banco tienen fin de línea CRLF; la huella del objetivo Java en la regresión no coincide con la guardada |

## Archivos

| Archivo | Contenido |
| --- | --- |
| `reporte_pruebas_e2e.html` | Reporte con la tabla de casos, el resumen por lenguaje y el gráfico |
| `e2e_casos.csv`, `e2e_por_lenguaje.csv` | Resultado de cada caso y resumen por lenguaje |
| `e2e.log` | Salida completa de pytest, con el detalle de las fallas |
| `junit_e2e.xml` | Resultado en formato JUnit |
| `preparar_imagenes.log` | Imágenes de Docker usadas: base Java y Node, derivadas de `bench_java` y del banco Spring |
| `manifiesto_e2e.json` | Commit, entorno, versión de Docker, archivos ejecutados y huellas SHA-256 |

## Cómo reproducirlo

Abrir `notebooks/QAgent_pruebas_e2e.ipynb` en Jupyter (no en Colab, porque necesita Docker), con Docker Desktop abierto, y ejecutar todas las celdas. La primera vez construye las imágenes del sandbox (necesita internet). En Windows, el cuaderno usa `C:\qt` como carpeta temporal de las pruebas, porque las rutas de la caché de Gradle superan los 260 caracteres dentro de `AppData\Local\Temp`.

Las pruebas de `tests/e2e/` no forman parte de este conjunto: prueban la funcionalidad de QAgent que genera pruebas E2E con Playwright para otros proyectos, y se cuentan como Integración en `docs/pruebas/backend/`.
