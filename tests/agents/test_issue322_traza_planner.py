"""#322: la corrida guarda por qué cada objetivo terminó como terminó.

Todo con respuestas de IA fijas, sin red ni Docker. La traza solo observa: el plan,
los motivos y los textos de siempre no cambian.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from qagent import contracts
from qagent.agents import traza_planner
from qagent.agents.planner import PlannerAgent
from qagent.agents.traza_planner import TrazaPlanificacion
from qagent.analysis.inferencia import ContextoInferencia
from qagent.llm import RespuestaLLM, TokenTracker
from qagent.orchestrator.estados import Estado
from qagent.orchestrator.orquestador import Orquestador, ResultadoCorrida
from qagent.storage.registro import construir_planificacion

MODULO = {
    "ruta": "calc.py",
    "huella": "b" * 64,
    "funciones": [
        {"nombre": "producto", "firma": "(a, b)", "docstring": None, "llama_a": []},
        {
            "nombre": "doble",
            "firma": "(x)",
            "docstring": "Devuelve el doble de x.",
            "llama_a": [],
        },
    ],
}

CONTEXTO = ContextoInferencia(
    modulo="calc.py",
    nombre="producto",
    codigo="def producto(a, b):\n    return a * b",
    tests=(("tests/test_calc.py::test_producto", "assert producto(2, 3) == 6"),),
)


class ClienteSecuencia:
    """Devuelve una respuesta por llamada, en orden (la última se repite)."""

    def __init__(self, *respuestas: Any) -> None:
        self.respuestas = [
            r if isinstance(r, str) else json.dumps(r) for r in respuestas
        ]
        self.llamadas = 0

    def generar(self, prompt: str, rol: str = "generator") -> RespuestaLLM:
        indice = min(self.llamadas, len(self.respuestas) - 1)
        self.llamadas += 1
        return RespuestaLLM(self.respuestas[indice], 10, 5, 0.0, "modelo-prueba")


def _caso_doble(**cambios: Any) -> dict[str, Any]:
    caso = {
        "id": "doble_normal",
        "entrada": {"x": 2},
        "valor_esperado": 4,
        "origen": "docstring",
        "categoria": "normal",
    }
    return {**caso, **cambios}


def _caso_inferido(**cambios: Any) -> dict[str, Any]:
    caso = {
        "id": "producto_basico",
        "entrada": {"a": 2, "b": 3},
        "valor_esperado": 6,
        "origen": "inferido",
        "evidencia": ["test_existente:tests/test_calc.py::test_producto"],
        "categoria": "normal",
    }
    return {**caso, **cambios}


class ProveedorConTope:
    """Proveedor de contexto que, como el de Java, informa el último tope alcanzado."""

    def __init__(self, contexto: ContextoInferencia | None, tope: str | None) -> None:
        self._contexto = contexto
        self.ultimo_limite = tope

    def contexto(self, modulo: str, nombre: str) -> ContextoInferencia | None:
        return self._contexto if nombre == "producto" else None


def _registro(planner: PlannerAgent, objetivo: str) -> dict[str, Any]:
    return next(r for r in planner.registros_traza() if r["objetivo"] == objetivo)


# --- Traza --------------------------------------------------------------------


def test_los_codigos_coinciden_con_el_schema() -> None:
    defs = contracts.cargar_schema(contracts.PLANIFICACION_V1)["$defs"]
    assert set(defs["codigo_descarte"]["enum"]) == traza_planner.DESCARTES
    assert set(defs["codigo_omision"]["enum"]) == traza_planner.OMISIONES
    inferencia = defs["objetivo"]["properties"]["inferencia"]["properties"]
    assert set(inferencia["resultado"]["enum"]) == traza_planner.RESULTADOS_INFERENCIA


def test_un_codigo_desconocido_es_un_error_de_programacion() -> None:
    traza = TrazaPlanificacion()
    with pytest.raises(ValueError):
        traza.descarte("f", "otro_motivo", "x")
    with pytest.raises(ValueError):
        traza.omision("f", "otro_motivo")
    with pytest.raises(ValueError):
        traza.inferencia("f", "otro_resultado")


def test_la_traza_acota_cantidad_y_largo() -> None:
    traza = TrazaPlanificacion()
    for i in range(50):
        traza.descarte("f", "caso_repetido", "x" * 1000, caso=f"c{i}")
        traza.aviso("f", "aviso")
    [registro] = traza.registros()
    assert len(registro["descartes"]) == traza_planner.MAX_DESCARTES_POR_OBJETIVO
    assert len(registro["avisos"]) == traza_planner.MAX_AVISOS_POR_OBJETIVO
    assert len(registro["descartes"][0]["motivo"]) == traza_planner.MAX_TEXTO


# --- Planner ------------------------------------------------------------------


def test_un_caso_descartado_queda_con_su_codigo_y_el_plan_no_cambia() -> None:
    repetido = _caso_doble(entrada={"x": 3}, valor_esperado=6)
    cliente = ClienteSecuencia(
        [{"objetivo": "doble", "casos": [_caso_doble(), repetido]}]
    )
    planner = PlannerAgent(cliente, TokenTracker())

    plan = planner.planificar(MODULO)

    assert [c["objetivo"] for c in plan] == ["doble"]
    # El texto de siempre sigue igual (eventos en vivo).
    assert any("caso repetido" in d for d in planner.descartados)
    [descarte] = _registro(planner, "doble")["descartes"]
    assert descarte["codigo"] == "caso_repetido"
    assert descarte["caso"] == "doble_normal"


def test_omision_sin_docstring_guarda_codigo_y_motivo_final() -> None:
    cliente = ClienteSecuencia([{"objetivo": "doble", "casos": [_caso_doble()]}], [])
    planner = PlannerAgent(cliente, TokenTracker())

    planner.planificar(MODULO)

    registro = _registro(planner, "producto")
    assert registro["omision"]["codigo"] == "sin_docstring"
    assert registro["omision"]["motivo"] == planner.omitidas["producto"]


def test_inferencia_guarda_referencias_y_tope_sin_el_codigo() -> None:
    proveedor = ProveedorConTope(CONTEXTO, "tope de archivos de pruebas")
    cliente = ClienteSecuencia([{"objetivo": "doble", "casos": [_caso_doble()]}], [])
    planner = PlannerAgent(
        cliente, TokenTracker(), proveedor_inferencia=proveedor.contexto
    )

    planner.planificar(MODULO)

    registro = _registro(planner, "producto")
    inferencia = registro["inferencia"]
    assert inferencia["resultado"] == "sin_evidencia"
    assert inferencia["tope"] == "tope de archivos de pruebas"
    assert (
        "test_existente:tests/test_calc.py::test_producto" in inferencia["referencias"]
    )
    # Nunca el código del usuario: solo referencias y motivos.
    assert "return a * b" not in json.dumps(planner.registros_traza())
    # El aviso de evidencia parcial queda en el objetivo, no solo en vivo.
    assert any("evidencia parcial" in a for a in registro["avisos"])


def test_inferencia_sin_contexto_por_tope() -> None:
    proveedor = ProveedorConTope(None, "tope de archivos o bytes totales")
    cliente = ClienteSecuencia([{"objetivo": "doble", "casos": [_caso_doble()]}])
    planner = PlannerAgent(
        cliente, TokenTracker(), proveedor_inferencia=proveedor.contexto
    )

    planner.planificar(MODULO)

    inferencia = _registro(planner, "producto")["inferencia"]
    assert inferencia == {
        "resultado": "sin_contexto",
        "tope": "tope de archivos o bytes totales",
    }


def test_inferencia_aceptada_deja_de_estar_omitida() -> None:
    proveedor = ProveedorConTope(CONTEXTO, None)
    cliente = ClienteSecuencia(
        [{"objetivo": "doble", "casos": [_caso_doble()]}],
        [{"objetivo": "producto", "casos": [_caso_inferido()]}],
    )
    planner = PlannerAgent(
        cliente, TokenTracker(), proveedor_inferencia=proveedor.contexto
    )

    plan = planner.planificar(MODULO)

    assert {c["objetivo"] for c in plan} == {"doble", "producto"}
    registro = _registro(planner, "producto")
    assert "omision" not in registro
    assert registro["inferencia"]["resultado"] == "inferida"
    assert registro["inferencia"]["casos_propuestos"] == 1
    assert registro["inferencia"]["casos_aceptados"] == 1


# --- Orquestador y archivo de la corrida --------------------------------------


def _orquestador(planner: PlannerAgent) -> Orquestador:
    orquestador = Orquestador.__new__(Orquestador)
    orquestador.planner = planner
    orquestador._observaciones = {}
    orquestador._fallidos_planner = {}
    return orquestador


def test_el_archivo_de_la_corrida_cumple_su_schema() -> None:
    proveedor = ProveedorConTope(CONTEXTO, "tope de archivos de pruebas")
    repetido = _caso_doble(entrada={"x": 3}, valor_esperado=6)
    cliente = ClienteSecuencia(
        [{"objetivo": "doble", "casos": [_caso_doble(), repetido]}], []
    )
    planner = PlannerAgent(
        cliente, TokenTracker(), proveedor_inferencia=proveedor.contexto
    )
    planner.planificar(MODULO)
    orquestador = _orquestador(planner)
    orquestador._anotar_traza("funcion")
    observaciones = orquestador._observaciones_finales(
        [{"objetivo": "producto", "tipo": "funcion", "motivo": "Sin docstring."}]
    )
    resultado = ResultadoCorrida(
        modulo="calc.py",
        estado_final=Estado.FIN,
        motivo_fallo=None,
        objetivos=[],
        traza_estados=[],
        tokens_por_agente={},
        duracion_s=0.0,
        observaciones=observaciones,
    )

    datos = construir_planificacion("20261201-120000-abcd", [resultado])

    contracts.validar(contracts.PLANIFICACION_V1, datos)
    por_objetivo = {o["objetivo"]: o for o in datos["objetivos"]}
    assert por_objetivo["producto"]["resultado"] == "omitida"
    # El motivo es el mismo que muestra Resultados.
    assert por_objetivo["producto"]["omision"]["motivo"] == "Sin docstring."
    assert por_objetivo["doble"]["resultado"] == "planificada"
    assert "omision" not in por_objetivo["doble"]
    assert datos["resumen"] == {
        "objetivos_omitidos": 1,
        "objetivos_con_descartes": 1,
        "casos_descartados": 1,
        "topes_inferencia": 1,
        "omisiones": {"sin_docstring": 1},
    }


def test_omisiones_que_decide_el_orquestador() -> None:
    orquestador = _orquestador(PlannerAgent(ClienteSecuencia([]), TokenTracker()))
    orquestador._marcar_omision("total", "integracion", "raiz_sin_contrato", "sin raíz")

    [registro] = orquestador._observaciones_finales(
        [{"objetivo": "total", "tipo": "integracion", "motivo": "Sin raíz."}]
    )

    assert registro["resultado"] == "omitida"
    assert registro["omision"] == {"codigo": "raiz_sin_contrato", "motivo": "Sin raíz."}


def test_corrida_sin_planner_escribe_un_archivo_vacio_valido() -> None:
    datos = construir_planificacion("20261201-120000-abcd", [])
    contracts.validar(contracts.PLANIFICACION_V1, datos)
    assert datos["objetivos"] == []
