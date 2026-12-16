# Comandos para ejecutar las pruebas de QAgent por tipo

Comandos para correr cada uno de los 8 tipos de prueba por separado, con las mismas pruebas que se reportaron en el informe (ejecución del 14/12/2026, commit `addcbf3`).

## Antes de empezar

1. Abrir PowerShell en la carpeta del repositorio:

   ```powershell
   cd C:\PyAgent\QAgent-develop
   ```

2. Activar el entorno virtual del proyecto.
3. No hace falta Docker ni internet: `--rapido` usa la IA simulada (`QAGENT_FAKE_LLM=1`), omite el lint y deja fuera las pruebas marcadas `docker` o `red`.

Todo lo que se escribe después de `python test.py --rapido` se le pasa a pytest. Los tipos se arman según la carpeta o el archivo de cada prueba, igual que en el cuaderno `notebooks/QAgent_pruebas_backend.ipynb`.

## Resumen

| Tipo | Pruebas | Tiempo aproximado (1 ejecución) | Resultado esperado |
| --- | --- | --- | --- |
| Humo | 115 | 10 a 20 s | 115 passed |
| Integración | 153 | 10 a 20 s | 153 passed |
| Funcional | 612 | 20 a 30 s | 612 passed |
| Caja negra | 890 | 20 a 30 s | 890 passed |
| Unitaria | 2 574 | 1 a 1,5 min | 2 569 passed, 5 skipped |
| Agentes | 1 300 | 1,5 a 2 min | 1 300 passed |
| Caja blanca | 3 749 | 2,5 a 3 min | 3 744 passed, 5 skipped |
| Carga | 5 tamaños | ~8 min (27 repeticiones) | Solo desde el cuaderno |
| Todo junto | 4 639 | ~3 min | 4 634 passed, 5 skipped |
| Cobertura | 4 639 | ~5 min | 91,9 % líneas, 84,7 % ramas |

Los tiempos incluyen unos 10 a 20 s de arranque de pytest. La primera ejecución puede tardar algo más, y los tiempos suben si la laptop está ocupada.

## Comandos por tipo

### Humo (115 pruebas, 10 a 20 s)

Subconjunto corto y crítico: arranque, distribución, contratos e integración básica.

```powershell
python test.py --rapido tests/app/test_desktop_arranque.py tests/test_distribucion.py tests/test_recursos_paquete.py tests/test_contracts.py tests/e2e/test_integracion.py
```

### Funcional (612 pruebas, 20 a 30 s)

Operaciones que usa el usuario: aplicación, interfaz y proyectos.

```powershell
python test.py --rapido tests/app tests/frontend tests/proyectos --ignore=tests/app/test_desktop_recientes_flujo.py --ignore=tests/frontend/test_fase2_seleccion_clonado.py
```

### Caja negra (890 pruebas, 20 a 30 s)

Pruebas que solo usan la interfaz pública: DesktopAPI, interfaz, proyectos y contratos.

```powershell
python test.py --rapido tests/app tests/frontend tests/proyectos tests/e2e tests/test_contracts.py tests/test_contracts_componentes.py tests/test_contracts_integracion.py tests/test_contracts_java_archivos.py tests/test_contracts_versionados.py
```

### Caja blanca (3 749 pruebas, 2,5 a 3 min)

Todo lo que no es caja negra: pruebas del código interno.

```powershell
python test.py --rapido --ignore=tests/app --ignore=tests/frontend --ignore=tests/proyectos --ignore=tests/e2e --ignore=tests/test_contracts.py --ignore=tests/test_contracts_componentes.py --ignore=tests/test_contracts_integracion.py --ignore=tests/test_contracts_java_archivos.py --ignore=tests/test_contracts_versionados.py
```

**Cobertura de código (~5 min).** Se mide sobre la suite completa, como en el informe:

```powershell
pip install coverage
$env:QAGENT_FAKE_LLM="1"; python -m coverage run --branch --source=src/qagent -m pytest -q -m "not docker and not red"; python -m coverage report
```

Para ver la cobertura línea por línea en el navegador:

```powershell
python -m coverage html
start htmlcov\index.html
```

### Integración (153 pruebas, 10 a 20 s)

Varios módulos juntos: arquitectura, compatibilidad Java, flujos y contratos de integración.

```powershell
python test.py --rapido tests/arquitectura tests/compatibilidad_java tests/e2e/test_deteccion.py tests/e2e/test_integracion.py tests/e2e/test_interpretacion_persistencia.py tests/analysis/test_integracion.py tests/app/test_desktop_recientes_flujo.py tests/frontend/test_fase2_seleccion_clonado.py tests/test_contracts_integracion.py
```

### Agentes (1 300 pruebas, 1,5 a 2 min)

Planner, Generator, Reviewer, orquestador, LLM simulado y control de debilitamiento.

```powershell
python test.py --rapido tests/agents tests/orchestrator tests/llm tests/test_laundering.py tests/test_en18_explanation.py tests/test_en18_oraculos_js_ts.py tests/test_issue193_comparison_contract.py tests/test_issue199_recommendation_contract.py
```

### Unitaria (2 574 pruebas, 1 a 1,5 min)

Todo lo que no es agentes, integración ni funcional.

```powershell
python test.py --rapido --ignore=tests/agents --ignore=tests/orchestrator --ignore=tests/llm --ignore=tests/test_laundering.py --ignore=tests/test_en18_explanation.py --ignore=tests/test_en18_oraculos_js_ts.py --ignore=tests/test_issue193_comparison_contract.py --ignore=tests/test_issue199_recommendation_contract.py --ignore=tests/app --ignore=tests/frontend --ignore=tests/proyectos --ignore=tests/e2e --ignore=tests/arquitectura --ignore=tests/compatibilidad_java --ignore=tests/analysis/test_integracion.py --ignore=tests/test_contracts_integracion.py
```

### Carga (5 tamaños, ~8 min)

No es una prueba de pytest, así que `test.py` no la ejecuta. Mide el tiempo y la memoria del analizador estático con proyectos de 500, 1 000, 2 500, 5 000 y 10 000 funciones. Se corre desde el cuaderno `notebooks/QAgent_pruebas_backend.ipynb`, en su sección de carga.

### Todo junto (4 639 pruebas, ~3 min)

```powershell
python test.py --rapido
```

## Repetir un tipo varias veces

Ejemplo: humo 27 veces (unos 5 a 9 minutos).

```powershell
$env:PYTHONHASHSEED="0"; 1..27 | ForEach-Object { python test.py --rapido tests/app/test_desktop_arranque.py tests/test_distribucion.py tests/test_recursos_paquete.py tests/test_contracts.py tests/e2e/test_integracion.py }
```

Tiempo aproximado de 27 repeticiones por tipo:

| Tipo | 27 repeticiones |
| --- | --- |
| Humo | 5 a 9 min |
| Integración | 5 a 9 min |
| Funcional | 9 a 14 min |
| Caja negra | 9 a 14 min |
| Unitaria | 30 a 40 min |
| Agentes | 45 a 55 min |
| Caja blanca | 70 a 80 min |
| Todo junto | 80 a 115 min |

## Cómo leer el resultado

- **El número entre paréntesis** es la cantidad de pruebas que corre el comando. Pytest lo muestra al final, por ejemplo `115 passed`. Una prueba con varios casos (`@pytest.mark.parametrize`) cuenta cada caso por separado.
- **`skipped`**: las 5 pruebas de enlaces simbólicos, que Windows no permite crear sin permisos de administrador. Aparecen en unitaria y caja blanca. No son fallas.
- **`deselected`**: pruebas marcadas `docker` o `red`, que `--rapido` deja fuera. Tampoco son fallas.
- **Los totales no se suman**: una prueba puede pertenecer a varios tipos. Por ejemplo, las de `tests/app/` son a la vez funcionales y de caja negra.

Estos comandos muestran el resultado en la consola. Los reportes en Excel y HTML, los logs de cada repetición y la verificación del determinismo salen del cuaderno `notebooks/QAgent_pruebas_backend.ipynb`.
