"""Puertos de la aplicación: admisión, precompilación, vigencia y perfiles."""

import json
from unittest.mock import MagicMock

import pytest

from qagent.config import cargar_configuracion
from qagent.lenguajes import JavaAdapter
from qagent.lenguajes.java_gradle_app import comando_app, preparar_copia
from qagent.lenguajes.java_vigencia import claves
from qagent.sandbox.modelos import (
    ErrorPreparacionSandbox,
    LimitesSandbox,
    ResultadoSandbox,
)
from tests.agents.test_generator_java import CODIGO, preparar


@pytest.fixture
def proyecto(tmp_path):
    contrato = preparar(tmp_path)
    (tmp_path / "build.gradle").write_text("plugins { id('java') }")
    return tmp_path, contrato


def test_admision_y_capacidades_no_prometen_modelo_ni_mutacion(proyecto):
    raiz, _ = proyecto
    adaptador = JavaAdapter()
    datos = adaptador.comprobar_preparacion(raiz)
    assert datos["compatible"] and datos["gestor"] == "gradle"
    assert datos["capacidades"] == {
        "endpoints": False,
        "mutacion": False,
        "arquitectura": False,
    }
    assert adaptador.motivo_perfil_no_admitido(raiz, "std") is None
    assert "PIT" in adaptador.motivo_perfil_no_admitido(raiz, "deep")
    assert "PIT" in adaptador.motivo_perfil_no_admitido(raiz, "reg_deep")
    with pytest.raises(ValueError, match="arquitectura"):
        adaptador.traducir_reglas_arquitectura([], raiz)
    with pytest.raises(ValueError, match="PIT"):
        adaptador.ejecutar_mutacion(
            "imagen", raiz, raiz, "src/main/java/ejemplo/Banco.java", ["Banco.duplicar"]
        )


def test_preparador_comun_gradle_conserva_codigo_y_limpia_solo_copia(
    proyecto, tmp_path
):
    raiz, contrato = proyecto
    pruebas = tmp_path / "tests-propios"
    pruebas.mkdir()
    (pruebas / "BancoTest.java").write_text(CODIGO, encoding="utf-8")
    (raiz / "build/classes").mkdir(parents=True)
    (raiz / "build/classes/antigua.class").write_bytes(b"anterior")
    JavaAdapter().preparador_sandbox(contrato["modulo"])(raiz, pruebas)
    assert not (raiz / "build").exists()
    entrada = raiz / ".qagent-gradle-run"
    assert (entrada / "generated/ejemplo/BancoTest.java").read_text(
        encoding="utf-8"
    ) == CODIGO
    assert json.loads((entrada / "seleccion.json").read_text())["fase"] == "qagentTest"
    assert "--offline" in (entrada / "ejecutar.sh").read_text()
    assert (raiz / "build.gradle").read_text() == "plugins { id('java') }"


def test_ruta_reservada_rechazada_antes_de_copiar_test(proyecto):
    raiz, contrato = proyecto
    (raiz / ".qagent-gradle-home").mkdir()
    with pytest.raises(ErrorPreparacionSandbox, match="reservada"):
        preparar_copia(raiz, raiz, contrato["modulo"])


@pytest.mark.parametrize(
    "estado,categoria",
    [
        (0, "aprobado"),
        (1, "compilacion"),
        ("timeout", "timeout"),
        ("oom", "recursos"),
        ("cancelado", "cancelado"),
    ],
)
def test_precompilacion_usa_puerto_offline_y_limites(
    proyecto, monkeypatch, estado, categoria
):
    from qagent.lenguajes.java_gradle_app import comprobar_construccion

    raiz, contrato = proyecto
    cliente = MagicMock()
    cliente.images.get.return_value.id = "sha256:" + "1" * 64
    limites = LimitesSandbox(cpus=1, memoria="2g", timeout_s=31)

    def ejecutar(imagen, comando, copia, pruebas, efectivos, **opciones):
        assert imagen == "sha256:" + "1" * 64 and comando == comando_app()
        assert efectivos == limites and copia != raiz
        opciones["preparar"](copia, pruebas)
        assert (
            json.loads((copia / ".qagent-gradle-run/seleccion.json").read_text())[
                "fase"
            ]
            == "qagentCompile"
        )
        return ResultadoSandbox(
            int(estado != 0),
            "error: cannot find symbol" if estado == 1 else "",
            "",
            timed_out=estado == "timeout",
            oom_killed=estado == "oom",
            cancelado=estado == "cancelado",
        )

    monkeypatch.setattr("qagent.sandbox.ejecucion.ejecutar_en_sandbox", ejecutar)
    resultado = comprobar_construccion(
        raiz, "imagen", [contrato["modulo"]], limites, cliente=cliente
    )
    assert resultado.categoria == categoria
    assert resultado.aprobado == (estado == 0)


def test_claves_gradle_cambian_por_catalogo_y_son_estables_antes_de_fijar_imagen(
    proyecto,
):
    raiz, _ = proyecto
    adaptador = JavaAdapter()
    modulos = adaptador.analizar(raiz)["modulos"]
    config = cargar_configuracion(simulado=True).config
    primera = claves(raiz, modulos, config)
    con_imagen = claves(raiz, modulos, config, "sha256:" + "1" * 64)
    assert primera and primera.keys() == con_imagen.keys()
    k = next(iter(primera))
    assert primera[k]["spec"] == con_imagen[k]["spec"]
    assert primera[k]["pruebas"] == con_imagen[k]["pruebas"]
    archivo = raiz / "gradle/libs.versions.toml"
    archivo.parent.mkdir()
    archivo.write_text('[versions]\nlib = "1.0"')
    assert claves(raiz, modulos, config)[k]["spec"] != primera[k]["spec"]


def test_perfil_no_admitido_bloquea_ia_antes_de_preparar_entorno(proyecto, monkeypatch):
    from qagent.orchestrator.corrida import ejecutar_corrida

    raiz, _ = proyecto

    def prohibido(*args, **kwargs):
        pytest.fail(
            "No debe prepararse Docker ni crearse IA para un perfil no admitido"
        )

    monkeypatch.setattr("qagent.orchestrator.corrida.crear_cliente", prohibido)
    resultado = ejecutar_corrida(
        raiz,
        "deep",
        cargar_configuracion(simulado=True).config,
        None,
        simulado=True,
        preparar_imagen=prohibido,
    )
    assert resultado.estado == "fallo_controlado" and resultado.tokens == 0
    assert "PIT" in resultado.motivo
