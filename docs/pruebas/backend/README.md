# Pruebas del backend de QAgent

Ejecución de la suite interna de QAgent, repetida 27 veces, sobre `develop` en el commit `addcbf3` (02/12/2026). El 14/12/2026, en Windows 11 con Python 3.11 e IA simulada (`QAGENT_FAKE_LLM=1`), **4 634 de 4 639 pruebas pasaron, ninguna falló y las 27 repeticiones dieron el mismo resultado**.

## Resultados por tipo

| Tipo | Pruebas | Pasan | Fallan | Tiempo medio (s) |
| --- | --- | --- | --- | --- |
| Unitaria | 2 574 | 2 569 | 0 | 64,8 ± 6,1 |
| Integración | 153 | 153 | 0 | 1,0 ± 0,1 |
| Agentes | 1 300 | 1 300 | 0 | 97,6 ± 8,2 |
| Funcional | 612 | 612 | 0 | 9,5 ± 0,7 |
| Humo | 115 | 115 | 0 | 0,7 ± 0,2 |
| Caja negra | 890 | 890 | 0 | 10,9 ± 0,8 |
| Caja blanca | 3 749 | 3 744 | 0 | 161,9 ± 13,4 |
| Carga | 5 tamaños | 5 | 0 | 4,8 ± 0,2 |

- **Caja blanca:** cobertura de QAgent de 91,9 % de líneas y 84,7 % de ramas.
- **Carga:** el analizador estático tarda unos 0,25 ms por función, de forma lineal: 0,12 s con 500 funciones y 2,51 s con 10 000; memoria pico de 73 MB.
- **Suite completa:** 192 s de media por repetición (mínimo 176 s, máximo 259 s).
- **Omitidas (5):** pruebas de enlaces simbólicos que Windows no permite crear sin privilegios de administrador. Por eso RF-15 aparece como "Revisar" en `funcional_requerimientos.csv`: no falló ninguna prueba.
- **No incluidas:** 128 pruebas marcadas `docker` o `red` (filtro `not docker and not red`), porque necesitan Docker o internet y no serían deterministas.

## Archivos

| Archivo | Contenido |
| --- | --- |
| `reporte_pruebas_backend.html` | Reporte completo con tablas y gráficos |
| `resultados_por_tipo.csv` | Resumen por los 8 tipos de prueba |
| `funcional_requerimientos.csv` | Trazabilidad RF-01 a RF-16 → pruebas → resultado |
| `repeticiones.csv` | Pruebas, aprobadas y duración de cada una de las 27 repeticiones |
| `carga_detalle.csv`, `carga_resumen.csv` | Tiempo y memoria por tamaño de proyecto |
| `cobertura_por_paquete.csv`, `cobertura.json` | Cobertura de líneas y ramas |
| `grafico_*.png` | Gráficos del reporte |
| `logs/` | Salida de pytest de cada repetición y de la corrida de cobertura |
| `evidencia_detallada.zip` | Detalle prueba por prueba (`pruebas_detalle.csv`), JUnit de cada repetición y cobertura HTML línea por línea |
| `manifiesto.json` | Commit, entorno, paquetes instalados y huellas SHA-256 de los CSV |

## Cómo reproducirlo

Abrir `notebooks/QAgent_pruebas_backend.ipynb` en Google Colab o en Jupyter y ejecutar todas las celdas. El cuaderno clona QAgent en el commit indicado, lo instala en un entorno aparte y repite la suite. La clasificación en los 8 tipos se hace por la ruta de cada archivo de prueba y está en la sección 2 del cuaderno.

El estado de cada prueba (pasa, falla u omitida) debe coincidir en cualquier ejecución. Los tiempos varían según la máquina.
