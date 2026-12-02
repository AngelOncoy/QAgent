"""#322 de punta a punta: Planner → orquestador → planificacion.json → vista e informe.

Con la IA simulada, sin Docker ni red. El caso imita al de TheAlgorithms/Java: un
método sin Javadoc cuya inferencia no pudo reunir evidencia por un tope.
"""

from __future__ import annotations

import json

from qagent import contracts
from qagent.agents.planner import PlannerAgent
from qagent.lenguajes import JavaAdapter
from qagent.llm import FakeLLMClient, TokenTracker, cargar_precios
from qagent.orchestrator import Orquestador
from qagent.storage import escribir_corrida
from qagent.storage.exportar_informe import construir_markdown_informe, datos_informe
from qagent.storage.vista_ejecucion import vista_ejecucion
from qagent.storage.vista_planificacion import leer_planificacion
from tests.orchestrator.fakes import GeneratorSimulado, ReviewerGuionado

TOPE = "tope de archivos de pruebas o bytes totales de evidencia estática Java"


def test_la_corrida_guarda_y_muestra_por_que_se_omitio(tmp_path) -> None:
    (tmp_path / "Banco.java").write_text(
        "class Banco { public int f(int x) { return x; } }", encoding="utf-8"
    )
    [modulo] = JavaAdapter().analizar(tmp_path)["modulos"]
    tracker = TokenTracker()

    class SinContexto:
        """Como ProveedorInferenciaJava cuando el barrido agotó el tope."""

        ultimo_limite = TOPE

        def contexto(self, ruta: str, nombre: str):
            return None

    planner = PlannerAgent(
        FakeLLMClient(grabaciones={"Banco.java::Banco.f": []}),
        tracker,
        es_simulado=True,
        adaptador=JavaAdapter(),
        proveedor_inferencia=SinContexto().contexto,
    )
    resultado = Orquestador(
        planner,
        GeneratorSimulado(tracker),
        ReviewerGuionado(tracker, []),
        tracker=tracker,
    ).ejecutar(modulo)
    [omitido] = resultado.omitidos

    rutas = escribir_corrida(
        tmp_path,
        resultado,
        tracker,
        cargar_precios(),
        "std",
        omitidos=[{"modulo": "Banco.java", **omitido}],
    )

    # Fase 1: el archivo de la corrida, validado contra su schema.
    planificacion = json.loads(rutas.planificacion.read_text(encoding="utf-8"))
    contracts.validar(contracts.PLANIFICACION_V1, planificacion)
    [registro] = planificacion["objetivos"]
    assert registro["objetivo"] == "Banco.f"
    assert registro["resultado"] == "omitida"
    assert registro["omision"]["codigo"] == "sin_docstring"
    assert registro["inferencia"] == {"resultado": "sin_contexto", "tope": TOPE}
    assert planificacion["resumen"]["topes_inferencia"] == 1
    # Sin código del usuario.
    assert "return x" not in rutas.planificacion.read_text(encoding="utf-8")

    # Fase 2: la tarjeta de la función omitida explica el porqué.
    results = json.loads(rutas.results.read_text(encoding="utf-8"))
    vista = vista_ejecucion(results, None, leer_planificacion(tmp_path, rutas.run_id))
    puntos = vista["omitidos"][0]["observacion"]["puntos"]
    assert puntos[0].startswith("No tiene docstring")
    assert f"No se pudo reunir su evidencia: se alcanzó un tope ({TOPE})." in puntos

    # Fase 3: el informe resume los topes.
    datos = datos_informe(tmp_path, rutas.run_id)
    assert datos["aviso_topes_inferencia"].startswith("1 función sin docstring tuvo")
    assert datos["aviso_topes_inferencia"] in construir_markdown_informe(datos)
    assert tracker.total_tokens == 0
