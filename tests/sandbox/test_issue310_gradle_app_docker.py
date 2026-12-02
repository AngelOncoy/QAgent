"""Aplicación completa con proveedores grabados, compilación y JUnit reales."""

import json
from pathlib import Path

import pytest

from qagent.almacenamiento import AlmacenProyecto
from qagent.config import cargar_configuracion
from qagent.llm import FakeLLMClient, RespuestaLLM
from qagent.orchestrator.corrida import ejecutar_corrida
from qagent.orchestrator.regresion import ejecutar_regresion
from qagent.sandbox.imagen import preparar_imagen
from qagent.sandbox.modelos import IMAGEN_JAVA
from tests.agents.test_generator_java import CODIGO, FUENTE, preparar

pytestmark = pytest.mark.docker


@pytest.mark.parametrize(
    "dsl,perfil,defectuoso", [("gradle", "humo", False), ("gradle.kts", "std", True)]
)
def test_corrida_real_y_regresion_sin_ia(
    cliente_docker, tmp_path, monkeypatch, dsl, perfil, defectuoso
):
    raiz = tmp_path / "proyecto"
    contrato = preparar(
        raiz, FUENTE.replace("x * 2", "x + 2") if defectuoso else FUENTE
    )
    # x=2 no distingue +2 y *2: el defecto deliberado debe violar el contrato.
    if defectuoso:
        (raiz / contrato["modulo"]).write_text(
            FUENTE.replace("x * 2", "x * 3"), encoding="utf-8"
        )
    (raiz / f"build.{dsl}").write_text(
        'plugins { id("java") }\nrepositories { mavenCentral() }\n', encoding="utf-8"
    )
    (raiz / f"settings.{dsl}").write_text(
        'rootProject.name = "app-gradle"', encoding="utf-8"
    )
    original = raiz / "src/test/java/ejemplo/OriginalTest.java"
    original.parent.mkdir(parents=True)
    original.write_text(
        'package ejemplo; import org.junit.jupiter.api.Test; class OriginalTest { @Test void original() { throw new AssertionError("NO DEBE EJECUTARSE"); } }',
        encoding="utf-8",
    )
    originales = {
        p.relative_to(raiz): p.read_bytes() for p in raiz.rglob("*") if p.is_file()
    }
    config = cargar_configuracion(simulado=True).config
    almacen = AlmacenProyecto(raiz)
    almacen.inicializar()
    imagen = preparar_imagen(raiz, cliente_docker, imagen=IMAGEN_JAVA)
    llamadas = []

    class Grabado(FakeLLMClient):
        def generar(self, prompt, rol="planner"):
            llamadas.append(rol)
            if rol == "generator":
                return RespuestaLLM(CODIGO, 0, 0, 0, "junit-grabado")
            return super().generar(prompt, rol)

    monkeypatch.setattr(
        "qagent.orchestrator.corrida.crear_cliente",
        lambda *a, **kw: Grabado(
            grabaciones={"Banco.java::Banco.duplicar": contrato["casos"]}
        ),
    )
    seleccion = [
        {
            "ruta": contrato["modulo"],
            "funciones": ["Banco.duplicar"],
            "criticas": [],
            "endpoints": [],
        }
    ]
    resultado = ejecutar_corrida(
        raiz,
        perfil,
        config,
        None,
        simulado=True,
        seleccion=seleccion,
        preparar_imagen=lambda _: imagen,
    )
    assert resultado.estado == "fin", resultado.motivo
    assert resultado.construccion["estado"] == "aprobado"
    assert resultado.total_procesados == 1 and resultado.tokens == 0
    assert resultado.aceptadas == int(not defectuoso)
    assert resultado.bugs_detectados == int(defectuoso)
    assert "planner" in llamadas and "generator" in llamadas
    detalle = json.loads(
        (Path(resultado.carpeta) / "detalle.json").read_text(encoding="utf-8")
    )
    objetivo = detalle["funciones"][0]
    assert objetivo["contrato"]["casos"][0]["valor_esperado"] == 4
    assert objetivo["intentos"][-1]["ejecucion"]["totales"]["total"] == 1
    if not defectuoso:

        def prohibido(*args, **kwargs):
            pytest.fail("Regresión no debe crear clientes IA")

        monkeypatch.setattr("qagent.orchestrator.corrida.crear_cliente", prohibido)
        repetida = ejecutar_regresion(
            raiz,
            "reg",
            config,
            run_id=almacen.crear_run()["run_id"],
            seleccion=seleccion,
            preparar_imagen=lambda _: imagen,
        )
        assert repetida.aceptadas == repetida.total_procesados == 1, repetida.motivo
        assert repetida.tokens == 0
    assert all(
        (raiz / p).read_bytes() == contenido for p, contenido in originales.items()
    )
    print(
        f"#310: {dsl}, {perfil}, accept={resultado.aceptadas}, bug={resultado.bugs_detectados}, JUnit real, originales intactos, 0 tokens"
    )
