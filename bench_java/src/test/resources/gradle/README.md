# Banco manual Gradle de #310

Proyecto Java multimódulo, sin POM raíz, con Gradle Groovy DSL y Java release 21.
No declara wrapper: QAgent utiliza explícitamente Gradle 9.8.2/JDK 25 de Docker.
`servicio` depende de `core`. Los tres métodos tienen Javadoc y son correctos.

1. Abrir QAgent desde la rama de #310: `python -m qagent`.
2. Seleccionar **esta carpeta**, no la raíz de `bench_java`.
3. Analizar y elegir `Calculos.sumar` o `Calculos.doble`.
4. Preparar Humo y Unitarias. Docker comprueba el modelo, las dependencias y
   la compilación antes de generar; no se necesitan Gradle ni JDK en el host.
5. Comprobar JUnit, cobertura y originales conservados en Resultados.
6. Volver a correr las aprobadas sin IA, mientras el contexto siga vigente.

Una corrida desde la interfaz con el proveedor real puede consumir tokens. Las
pruebas automatizadas de #310 usan respuestas grabadas y no consumen tokens reales.
Spring, PIT, arquitectura Gradle y perfiles con mutación no están habilitados.

Los defectos intencionales se comprueban en `tests/sandbox/test_issue310_gradle_*`;
este banco manual no contiene uno.
