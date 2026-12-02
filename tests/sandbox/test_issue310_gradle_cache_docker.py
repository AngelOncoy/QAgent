"""Imagen persistente y entrada del ejecutor que consumirá la aplicación."""

from functools import partial

import pytest

from qagent.lenguajes.java_gradle_app import comando_app, preparar_copia
from qagent.sandbox.ejecucion import ejecutar_en_sandbox
from qagent.sandbox.gradle_cache import preparar_imagen_gradle
from qagent.sandbox.modelos import LimitesSandbox
from tests.sandbox.test_issue310_gradle_ejecucion_docker import escribir

pytestmark = pytest.mark.docker


def test_imagen_reutilizada_y_entrada_app_preservan_veredicto(cliente_docker, tmp_path):
    raiz = tmp_path / "proyecto"
    escribir(raiz, "settings.gradle", "rootProject.name = 'cache'")
    escribir(
        raiz, "build.gradle", "plugins { id('java') }; repositories { mavenCentral() }"
    )
    fuente = "src/main/java/demo/Calculo.java"
    codigo = "package demo; public class Calculo { public static int sumar(int a, int b) { return a + b; } }"
    escribir(raiz, fuente, codigo)
    pruebas = tmp_path / "pruebas"
    escribir(
        pruebas,
        "CasoTest.java",
        """package demo;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class CasoTest { @Test void suma() { assertEquals(5, Calculo.sumar(2, 3)); } }
""",
    )
    limites = LimitesSandbox(cpus=2, memoria="3g", timeout_s=300)
    imagen = preparar_imagen_gradle(raiz, cliente_docker, limites)
    assert imagen.startswith("sha256:")
    assert preparar_imagen_gradle(raiz, cliente_docker, limites) == imagen
    for defectuoso in (False, True):
        escribir(
            raiz, fuente, codigo.replace("a + b", "a - b") if defectuoso else codigo
        )
        originales = {
            p.relative_to(raiz): p.read_bytes() for p in raiz.rglob("*") if p.is_file()
        }
        informes = {}

        def recoger(_copia, salida, informes=informes):
            informes["jacoco"] = (salida / "jacoco.xml").is_file()
            informes["junit"] = len(list((salida / "junit-results").glob("TEST-*.xml")))

        resultado = ejecutar_en_sandbox(
            imagen,
            comando_app(),
            raiz,
            pruebas,
            limites,
            cliente=cliente_docker,
            preparar=partial(preparar_copia, modulo=fuente),
            al_terminar=recoger,
        )
        assert bool(resultado.exit_code) == defectuoso, (
            resultado.stdout + resultado.stderr
        )
        assert informes == {"jacoco": True, "junit": 1}, (
            resultado.stdout + resultado.stderr
        )
        assert originales == {
            p.relative_to(raiz): p.read_bytes() for p in raiz.rglob("*") if p.is_file()
        }
