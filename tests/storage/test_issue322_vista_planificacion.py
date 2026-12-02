"""#322: la función omitida muestra por qué, en palabras simples."""

from __future__ import annotations

import json
from pathlib import Path

from qagent import contracts
from qagent.storage.vista_ejecucion import vista_ejecucion
from qagent.storage.vista_planificacion import (
    explicar,
    leer_planificacion,
    resumen_topes,
)

RAIZ = Path(__file__).resolve().parents[2]
FRONTEND = RAIZ / "src" / "qagent" / "frontend" / "componentes" / "ejecucion"


def _ejemplo() -> dict:
    ruta = contracts.DIR_CONTRATOS / "ejemplos" / "planificacion.v1.json"
    return json.loads(ruta.read_text(encoding="utf-8"))


def _registro(**cambios) -> dict:
    base = {
        "modulo": "src/main/java/demo/MathBuilder.java",
        "objetivo": "MathBuilder.Builder.addIf",
        "tipo": "funcion",
        "resultado": "omitida",
        "descartes": [],
        "avisos": [],
        "omision": {"codigo": "sin_docstring", "motivo": "Sin docstring."},
    }
    return {**base, **cambios}


def test_sin_tests_por_tope_lo_dice_en_palabras_simples() -> None:
    # El caso real de TheAlgorithms/Java que originó #322.
    registro = _registro(
        inferencia={
            "resultado": "sin_evidencia",
            "referencias": ["cuerpo"],
            "tope": "tope de archivos de pruebas",
            "casos_propuestos": 0,
            "casos_aceptados": 0,
        }
    )

    observacion = explicar(registro)

    assert observacion["puntos"][0].startswith("No tiene docstring")
    assert any(
        p == "No llegó ningún test existente: se alcanzó un tope al buscarlos "
        "(tope de archivos de pruebas)."
        for p in observacion["puntos"]
    )
    assert observacion["evidencia"] == ["cuerpo"]
    assert (
        "Para deducir su comportamiento solo se leyó su código."
        in (observacion["puntos"])
    )


def test_cuenta_la_evidencia_que_recibio() -> None:
    registro = _registro(
        inferencia={
            "resultado": "sin_evidencia",
            "referencias": [
                "cuerpo",
                "llamador:a.py::f",
                "test_existente:t.py::test_a",
                "test_existente:t.py::test_b",
            ],
        }
    )

    puntos = explicar(registro)["puntos"]

    assert (
        "Para deducir su comportamiento se leyó su código, 1 función que la usa "
        "y 2 tests existentes." in puntos
    )
    assert not any("ningún test" in p for p in puntos)


def test_descartes_traducidos_con_su_detalle() -> None:
    registro = _registro(
        resultado="planificada",
        omision=None,
        descartes=[
            {
                "codigo": "limite_sin_especificacion",
                "caso": "c1",
                "motivo": "caso límite sin Javadoc",
            }
        ],
    )
    registro.pop("omision")

    observacion = explicar(registro)

    assert observacion["puntos"] == ["Se descartó 1 caso propuesto."]
    assert observacion["descartes"] == [
        {
            "caso": "c1",
            "motivo": "límite que la documentación no describe",
            "detalle": "caso límite sin Javadoc",
        }
    ]


def test_sin_nada_que_explicar_no_hay_observacion() -> None:
    registro = _registro(resultado="planificada")
    registro.pop("omision")
    assert explicar(registro) is None
    assert explicar(None) is None


def test_vista_ejecucion_agrega_la_observacion_al_omitido() -> None:
    planificacion = _ejemplo()
    results = json.loads(
        (contracts.DIR_CONTRATOS / "ejemplos" / "run_log.results.json").read_text(
            encoding="utf-8"
        )
    )
    results["omitidos"] = [
        {
            "modulo": "src/main/java/com/thealgorithms/maths/MathBuilder.java",
            "objetivo": "MathBuilder.Builder.addIf",
            "tipo": "funcion",
            "motivo": "Sin docstring.",
            "lenguaje": "java",
        }
    ]

    vista = vista_ejecucion(results, None, planificacion)

    [omitido] = vista["omitidos"]
    assert omitido["motivo"] == "Sin docstring."  # el texto de siempre no cambia
    assert any("ningún test existente" in p for p in omitido["observacion"]["puntos"])
    assert vista["aviso_topes_inferencia"].startswith("1 función sin docstring tuvo")
    # Sin planificacion.json (corridas anteriores) se ve igual que antes.
    anterior = vista_ejecucion(results)
    assert "observacion" not in anterior["omitidos"][0]
    assert anterior["aviso_topes_inferencia"] is None


def test_resumen_topes() -> None:
    assert resumen_topes(None) is None
    assert resumen_topes({"resumen": {"topes_inferencia": 0}}) is None
    assert resumen_topes({"resumen": {"topes_inferencia": 3}}).startswith(
        "3 funciones sin docstring tuvieron evidencia incompleta"
    )


def test_leer_planificacion(tmp_path: Path) -> None:
    carpeta = tmp_path / ".qagent" / "runs" / "20261201-120000-abcd"
    carpeta.mkdir(parents=True)
    assert leer_planificacion(tmp_path, "20261201-120000-abcd") is None
    (carpeta / "planificacion.json").write_text(json.dumps(_ejemplo()), "utf-8")
    assert leer_planificacion(tmp_path, "20261201-120000-abcd")["tipo"] == (
        "planificacion"
    )
    (carpeta / "planificacion.json").write_text("{roto", "utf-8")
    assert leer_planificacion(tmp_path, "20261201-120000-abcd") is None
    # El run_id no sale de la carpeta de corridas.
    assert leer_planificacion(tmp_path, "../../fuera") is None


def test_la_tarjeta_muestra_el_por_que_del_omitido() -> None:
    js = (FRONTEND / "ejecucion.js").read_text(encoding="utf-8")
    assert "observacion: o.observacion || null" in js
    assert "porQueOmitido(e.observacion)" in js
    # Todo texto que viene de la corrida pasa por escHtml.
    cuerpo = js[js.index("function porQueOmitido") : js.index("// Panel derecho")]
    assert "${p}" not in cuerpo and "${d.motivo}" not in cuerpo
