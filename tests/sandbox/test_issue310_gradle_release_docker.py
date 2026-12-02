"""Compilación real: options.release no se sustituye por el JDK del sandbox."""

import pytest

from qagent.sandbox.gradle_preparacion import ejecutar_preparado, preparar_entorno
from qagent.sandbox.modelos import LimitesSandbox
from tests.sandbox.test_issue310_gradle_ejecucion_docker import escribir

pytestmark = pytest.mark.docker


def test_release_8_17_21_25_se_conserva_en_bytecode(cliente_docker, tmp_path):
    raiz = tmp_path / "proyecto"
    escribir(raiz, "settings.gradle", "rootProject.name = 'release'")
    build = "plugins { id('java') }; repositories { mavenCentral() }; tasks.withType(JavaCompile).configureEach { options.release = %s }"
    escribir(raiz, "build.gradle", build % 8)
    fuente = "src/main/java/demo/Calculo.java"
    escribir(
        raiz,
        fuente,
        "package demo; public class Calculo { public static int sumar(int a, int b) { return a+b; } }",
    )
    limites = LimitesSandbox(cpus=2, memoria="3g", timeout_s=300)
    with preparar_entorno(
        raiz, fuente, "class ControlTest {}", limites=limites, cliente=cliente_docker
    ) as entorno:
        for release in (8, 17, 21, 25):
            escribir(entorno.proyecto, "build.gradle", build % release)
            clases = []

            def recoger(copia, salida, clases=clases):
                contenido = (
                    copia / "build/classes/java/main/demo/Calculo.class"
                ).read_bytes()
                clases.append(int.from_bytes(contenido[6:8], "big"))

            resultado = ejecutar_preparado(
                entorno,
                fase="qagentCompile",
                limites=limites,
                cliente=cliente_docker,
                al_terminar=recoger,
            )
            assert resultado.exit_code == 0, resultado.stdout + resultado.stderr
            assert clases == [44 + release]
            print(
                f"#310: release={release}; bytecode={clases[0]}; compilación Docker offline"
            )
