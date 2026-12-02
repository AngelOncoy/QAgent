"""JUnit y JaCoCo reales, pruebas originales excluidas, sin API de IA (#310)."""

import xml.etree.ElementTree as ET

import pytest

from qagent.sandbox.gradle import GradleNoAdmitido
from qagent.sandbox.gradle_preparacion import ejecutar_preparado, preparar_entorno
from qagent.sandbox.modelos import LimitesSandbox

pytestmark = pytest.mark.docker


def escribir(raiz, ruta, texto):
    archivo = raiz / ruta
    archivo.parent.mkdir(parents=True, exist_ok=True)
    archivo.write_text(texto, encoding="utf-8")


@pytest.mark.parametrize("defectuoso", [False, True])
def test_junit_offline_detecta_defecto_sin_correr_tests_originales(
    cliente_docker, tmp_path, defectuoso
):
    raiz = tmp_path / "proyecto"
    escribir(raiz, "settings.gradle", "rootProject.name = 'ejemplo'\n")
    escribir(
        raiz,
        "build.gradle",
        "plugins { id('java') }; repositories { mavenCentral() }\n",
    )
    fuente = "src/main/java/demo/Calculo.java"
    escribir(
        raiz,
        fuente,
        "package demo; public class Calculo { public static int sumar(int a, int b) { return a "
        + ("-" if defectuoso else "+")
        + " b; } }",
    )
    escribir(
        raiz, "src/test/java/demo/Original.java", "ESTO NO COMPILA NI DEBE EJECUTARSE"
    )
    codigo = """package demo;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class CalculoTest {
 @Test void suma() { assertEquals(5, Calculo.sumar(2, 3)); }
}
"""
    originales = {
        p.relative_to(raiz): p.read_bytes() for p in raiz.rglob("*") if p.is_file()
    }
    limites = LimitesSandbox(cpus=2, memoria="3g", timeout_s=300)
    informes = {}

    def recoger(_copia, salida):
        informes["junit"] = [
            p.read_text(encoding="utf-8")
            for p in (salida / "junit-results").glob("TEST-*.xml")
        ]
        if (salida / "jacoco.xml").exists():
            informes["jacoco"] = (salida / "jacoco.xml").read_text(encoding="utf-8")

    with preparar_entorno(
        raiz, fuente, codigo, limites=limites, cliente=cliente_docker
    ) as entorno:
        compilacion = ejecutar_preparado(
            entorno, fase="qagentCompile", limites=limites, cliente=cliente_docker
        )
        assert compilacion.exit_code == 0, compilacion.stdout + compilacion.stderr
        resultado = ejecutar_preparado(
            entorno, limites=limites, cliente=cliente_docker, al_terminar=recoger
        )
    assert bool(resultado.exit_code) == defectuoso, resultado.stdout + resultado.stderr
    assert len(informes["junit"]) == 1, resultado.stdout + resultado.stderr
    suite = ET.fromstring(informes["junit"][0])
    assert suite.get("tests") == "1"
    assert suite.get("failures") == str(int(defectuoso))
    assert suite.get("skipped") == "0"
    cobertura = ET.fromstring(informes["jacoco"])
    assert cobertura.find(".//class[@name='demo/Calculo']") is not None
    assert originales == {
        p.relative_to(raiz): p.read_bytes() for p in raiz.rglob("*") if p.is_file()
    }


def test_kotlin_multimodulo_con_dependencias_interna_y_externa(
    cliente_docker, tmp_path
):
    raiz = tmp_path / "proyecto"
    escribir(
        raiz,
        "settings.gradle.kts",
        'rootProject.name = "multi"\ninclude("core", "api")',
    )
    escribir(
        raiz,
        "core/build.gradle.kts",
        """plugins { `java-library` }
repositories { mavenCentral() }
dependencies { implementation("org.apache.commons:commons-lang3:3.17.0") }
""",
    )
    escribir(
        raiz,
        "api/build.gradle.kts",
        """plugins { java }
repositories { mavenCentral() }
dependencies { implementation(project(":core")) }
""",
    )
    escribir(
        raiz,
        "core/src/main/java/demo/Base.java",
        """package demo;
public class Base { public static int longitud(String s) {
return org.apache.commons.lang3.StringUtils.length(s); } }
""",
    )
    fuente = "api/src/main/java/demo/Servicio.java"
    escribir(
        raiz,
        fuente,
        """package demo;
public class Servicio { public static int longitud(String s) { return Base.longitud(s); } }
""",
    )
    codigo = """package demo;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class ServicioTest { @Test void longitud() { assertEquals(3, Servicio.longitud("abc")); } }
"""
    limites = LimitesSandbox(cpus=2, memoria="3g", timeout_s=300)
    informes = {}

    def recoger(_copia, salida):
        informes["jacoco"] = (salida / "jacoco.xml").read_text(encoding="utf-8")
        informes["junit"] = list((salida / "junit-results").glob("TEST-*.xml"))

    with preparar_entorno(
        raiz, fuente, codigo, limites=limites, cliente=cliente_docker
    ) as entorno:
        resultado = ejecutar_preparado(
            entorno, limites=limites, cliente=cliente_docker, al_terminar=recoger
        )
    assert resultado.exit_code == 0, resultado.stdout + resultado.stderr
    assert len(informes["junit"]) == 1
    reporte = ET.fromstring(informes["jacoco"])
    assert reporte.find(".//class[@name='demo/Servicio']") is not None
    assert reporte.find(".//class[@name='demo/Base']") is None


def test_dependencia_ausente_no_produce_entorno_listo(cliente_docker, tmp_path):
    escribir(tmp_path, "settings.gradle", "rootProject.name = 'ausente'")
    escribir(
        tmp_path,
        "build.gradle",
        """plugins { id('java') }
repositories { mavenCentral() }
dependencies { implementation 'invalid.qagent.fixture:artefacto-inexistente:0.0.0' }
""",
    )
    with (
        pytest.raises(GradleNoAdmitido) as error,
        preparar_entorno(
            tmp_path,
            "src/main/java/demo/A.java",
            "package demo; class ATest {}",
            limites=LimitesSandbox(cpus=2, memoria="3g", timeout_s=120),
            cliente=cliente_docker,
        ),
    ):
        pytest.fail("La resolución incompleta no debe entregar un entorno")
    assert error.value.motivo == "dependencias_incompletas"
