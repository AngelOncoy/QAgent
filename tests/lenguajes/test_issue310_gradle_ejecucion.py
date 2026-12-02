"""Entradas de Gradle sin ejecución host ni alteración de expectativas."""

import json

import pytest

from qagent.lenguajes.java_gradle import comando, herramientas, preparar_entrada

CODIGO = """package demo;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class CasoTest { @Test void caso() { assertEquals(5, Calculo.sumar(2, 3)); } }
"""
MODELO = {
    "proyectos": [{"ruta": ":core", "java": True, "fuentes": ["core/src/main/java"]}]
}


def test_prepara_unicamente_prueba_generada_sin_modificar_codigo(tmp_path):
    entrada = tmp_path / "entrada"
    assert (
        preparar_entrada(
            entrada, MODELO, "core/src/main/java/demo/Calculo.java", CODIGO
        )
        == ":core"
    )
    assert (entrada / "generated/demo/CasoTest.java").read_text(
        encoding="utf-8"
    ) == CODIGO
    datos = json.loads((entrada / "seleccion.json").read_text(encoding="utf-8"))
    assert datos == {"proyecto": ":core", "clase": "demo.CasoTest", **herramientas()}
    assert len(list((entrada / "generated").rglob("*.java"))) == 1


@pytest.mark.parametrize(
    "fuente",
    [
        "../src/main/java/X.java",
        "core/src/main/java/../X.java",
        "/core/src/main/java/X.java",
        "otro/src/main/java/X.java",
        "core/src/main/java/X.class",
    ],
)
def test_fuente_invalida_no_crea_entrada(tmp_path, fuente):
    entrada = tmp_path / "entrada"
    with pytest.raises(ValueError):
        preparar_entrada(entrada, MODELO, fuente, CODIGO)
    assert not entrada.exists()


@pytest.mark.parametrize("fase", ["qagentCompile", "qagentTest"])
def test_ejecucion_siempre_offline(fase):
    assert "--offline" in comando(":core", fase)
    assert comando(":core", fase)[-1] == ":core:" + fase
    with pytest.raises(ValueError):
        comando(":core", fase, offline=False)


@pytest.mark.parametrize(
    "modulo", ["../otro", ":core;touch /tmp/a", "--version", ":core\n"]
)
def test_modulo_no_se_interpreta_como_comando(modulo):
    with pytest.raises(ValueError):
        comando(modulo)


def test_solo_resolucion_admite_red():
    assert "--offline" not in comando(":", "qagentResolve", offline=False)
    assert comando(":", "qagentResolve", offline=False)[-1] == ":qagentResolve"
