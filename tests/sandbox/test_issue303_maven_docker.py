"""Pruebas reales en Docker sin red para BOM internos, test-jar y classifiers (#303)."""

from __future__ import annotations

from pathlib import Path

import pytest

from qagent.config import cargar_configuracion
from qagent.lenguajes import JavaAdapter
from qagent.lenguajes.java_construccion import comprobar_construccion
from qagent.sandbox.ejecucion import ejecutar_comando_pruebas
from qagent.sandbox.imagen import _imagen_existe, preparar_imagen
from qagent.sandbox.modelos import IMAGEN_JAVA
from qagent.sandbox.pit_ejecucion import ejecutar_pit
from tests.lenguajes.test_issue290_maven_ejecucion import escribir, pom

pytest_plugins = ("tests.lenguajes.test_issue290_maven_ejecucion",)
pytestmark = pytest.mark.docker


def _verificar_offline(cliente, raiz: Path, pruebas: Path, modulo: str) -> None:
    originales = {
        p.relative_to(raiz): p.read_bytes() for p in raiz.rglob("*") if p.is_file()
    }
    imagen = preparar_imagen(raiz, cliente, avanzar=print, imagen=IMAGEN_JAVA)
    assert imagen != IMAGEN_JAVA
    config = cargar_configuracion(simulado=True).config
    limites = config.limites_sandbox("java")
    construccion = comprobar_construccion(
        raiz, imagen, [modulo], limites, cliente=cliente
    )
    assert construccion.aprobado, construccion.mensaje + "\n" + construccion.log
    adaptador = JavaAdapter()
    resultado = ejecutar_comando_pruebas(
        imagen,
        adaptador.comando_pruebas(modulo),
        raiz,
        pruebas,
        preparar=adaptador.preparador_sandbox(modulo),
        leer_informe=adaptador.lector_informe_sandbox(),
        archivo_informe=adaptador.entorno_sandbox().informe,
        leer_cobertura=adaptador.leer_cobertura,
        limites=limites,
        cliente=cliente,
    )
    assert resultado.exit_code == 0, resultado.stdout + resultado.stderr
    assert resultado.junit_xml is not None
    informe = adaptador.interpretar_resultados(resultado.junit_xml)
    assert informe["total"] == 1
    assert informe["fallaron"] == 0
    assert all(
        (raiz / p).read_bytes() == contenido for p, contenido in originales.items()
    )


def test_bom_interno_resuelve_versiones_y_ejecuta_en_docker_sin_red(
    cliente_docker, tmp_path
):
    """El BOM interno gestiona core y commons-lang3 sin que api declare versiones."""
    if not _imagen_existe(cliente_docker, IMAGEN_JAVA):
        pytest.skip("Falta la imagen base Java.")
    raiz, pruebas = tmp_path / "repo-bom", tmp_path / "pruebas"
    escribir(
        raiz,
        "pom.xml",
        pom(
            "<groupId>qagent.fixture303</groupId><artifactId>raiz</artifactId><version>1.0</version>"
            "<packaging>pom</packaging>"
            "<properties><maven.compiler.release>21</maven.compiler.release></properties>"
            "<modules><module>bom</module><module>core</module><module>api</module></modules>"
        ),
    )
    padre = "<parent><groupId>qagent.fixture303</groupId><artifactId>raiz</artifactId><version>1.0</version></parent>"
    escribir(
        raiz,
        "bom/pom.xml",
        pom(
            padre + "<artifactId>bom</artifactId><packaging>pom</packaging>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>qagent.fixture303</groupId><artifactId>core</artifactId><version>${project.version}</version></dependency>"
            "<dependency><groupId>org.apache.commons</groupId><artifactId>commons-lang3</artifactId><version>3.17.0</version></dependency>"
            "</dependencies></dependencyManagement>"
        ),
    )
    escribir(raiz, "core/pom.xml", pom(padre + "<artifactId>core</artifactId>"))
    escribir(
        raiz,
        "api/pom.xml",
        pom(
            padre + "<artifactId>api</artifactId>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>qagent.fixture303</groupId><artifactId>bom</artifactId><version>1.0</version><type>pom</type><scope>import</scope></dependency>"
            "</dependencies></dependencyManagement>"
            "<dependencies>"
            "<dependency><groupId>qagent.fixture303</groupId><artifactId>core</artifactId></dependency>"
            "<dependency><groupId>org.apache.commons</groupId><artifactId>commons-lang3</artifactId></dependency>"
            "</dependencies>"
        ),
    )
    escribir(
        raiz,
        "core/src/main/java/demo/Core.java",
        "package demo; public class Core { public static int sumar(int a, int b) { return a + b; } }",
    )
    escribir(
        raiz,
        "api/src/main/java/demo/Banco.java",
        "package demo; public class Banco { /** Suma y longitud. */ public static int medir(String s, int a) { return Core.sumar(org.apache.commons.lang3.StringUtils.length(s), a); } }",
    )
    for mod in ("core", "api"):
        escribir(raiz, f"{mod}/src/test/java/demo/ExistenteTest.java", "NO COMPILAR")
    escribir(
        pruebas,
        "api/src/test/java/demo/BancoTest.java",
        'package demo; import org.junit.jupiter.api.Test; import static org.junit.jupiter.api.Assertions.assertEquals; class BancoTest { @Test void ok() { assertEquals(5, Banco.medir("ab", 3)); } }',
    )
    _verificar_offline(
        cliente_docker, raiz, pruebas, "api/src/main/java/demo/Banco.java"
    )


def test_test_jar_interno_se_empaqueta_sin_ejecutar_tests_existentes(
    cliente_docker, tmp_path
):
    """api usa un helper de test-jar de core; CoreExistenteTest nunca se ejecuta."""
    if not _imagen_existe(cliente_docker, IMAGEN_JAVA):
        pytest.skip("Falta la imagen base Java.")
    raiz, pruebas = tmp_path / "repo-test-jar", tmp_path / "pruebas"
    escribir(
        raiz,
        "pom.xml",
        pom(
            "<groupId>qagent.fixture303</groupId><artifactId>raiz-tj</artifactId><version>1.0</version>"
            "<packaging>pom</packaging>"
            "<properties><maven.compiler.release>21</maven.compiler.release></properties>"
            "<modules><module>core</module><module>api</module></modules>"
        ),
    )
    padre = "<parent><groupId>qagent.fixture303</groupId><artifactId>raiz-tj</artifactId><version>1.0</version></parent>"
    escribir(
        raiz,
        "core/pom.xml",
        pom(
            padre + "<artifactId>core</artifactId>"
            "<build><plugins><plugin>"
            "<groupId>org.apache.maven.plugins</groupId><artifactId>maven-jar-plugin</artifactId><version>3.5.1</version>"
            "<executions><execution><goals><goal>test-jar</goal></goals></execution></executions>"
            "</plugin></plugins></build>"
        ),
    )
    escribir(
        raiz,
        "api/pom.xml",
        pom(
            padre + "<artifactId>api</artifactId>"
            "<dependencies>"
            "<dependency><groupId>qagent.fixture303</groupId><artifactId>core</artifactId><version>1.0</version><type>test-jar</type><scope>test</scope></dependency>"
            "</dependencies>"
        ),
    )
    escribir(
        raiz,
        "core/src/test/java/demo/HelperPrueba.java",
        "package demo; public class HelperPrueba { public static int base() { return 10; } }",
    )
    escribir(
        raiz,
        "core/src/test/java/demo/CoreExistenteTest.java",
        'package demo; import org.junit.jupiter.api.Test; public class CoreExistenteTest { @Test void fallaSiCorre() { throw new AssertionError("NO DEBE EJECUTARSE"); } }',
    )
    escribir(
        raiz,
        "api/src/main/java/demo/Banco.java",
        "package demo; public class Banco { /** Doble. */ public static int doble(int n) { return n * 2; } }",
    )
    escribir(raiz, "api/src/test/java/demo/ExistenteTest.java", "NO COMPILAR")
    escribir(
        pruebas,
        "api/src/test/java/demo/BancoTest.java",
        "package demo; import org.junit.jupiter.api.Test; import static org.junit.jupiter.api.Assertions.assertEquals; class BancoTest { @Test void ok() { assertEquals(20, Banco.doble(HelperPrueba.base())); } }",
    )
    _verificar_offline(
        cliente_docker, raiz, pruebas, "api/src/main/java/demo/Banco.java"
    )


def test_classifier_interno_y_pit_funcionan_en_reactor_offline(
    cliente_docker, tmp_path
):
    """api depende de core con classifier=client en compilación, prueba y PIT."""
    if not _imagen_existe(cliente_docker, IMAGEN_JAVA):
        pytest.skip("Falta la imagen base Java.")
    raiz, pruebas = tmp_path / "repo-classifier", tmp_path / "pruebas"
    escribir(
        raiz,
        "pom.xml",
        pom(
            "<groupId>qagent.fixture303</groupId><artifactId>raiz-clf</artifactId><version>1.0</version>"
            "<packaging>pom</packaging>"
            "<properties><maven.compiler.release>21</maven.compiler.release></properties>"
            "<modules><module>core</module><module>api</module></modules>"
        ),
    )
    padre = "<parent><groupId>qagent.fixture303</groupId><artifactId>raiz-clf</artifactId><version>1.0</version></parent>"
    escribir(
        raiz,
        "core/pom.xml",
        pom(
            padre + "<artifactId>core</artifactId>"
            "<build><plugins><plugin>"
            "<groupId>org.apache.maven.plugins</groupId><artifactId>maven-jar-plugin</artifactId><version>3.5.1</version>"
            "<executions><execution><id>cliente</id><goals><goal>jar</goal></goals>"
            "<configuration><classifier>client</classifier></configuration>"
            "</execution></executions>"
            "</plugin></plugins></build>"
        ),
    )
    escribir(
        raiz,
        "api/pom.xml",
        pom(
            padre + "<artifactId>api</artifactId>"
            "<dependencies>"
            "<dependency><groupId>qagent.fixture303</groupId><artifactId>core</artifactId><version>1.0</version><classifier>client</classifier></dependency>"
            "</dependencies>"
        ),
    )
    escribir(
        raiz,
        "core/src/main/java/demo/ClienteCore.java",
        "package demo; public class ClienteCore { public static int factor() { return 3; } }",
    )
    escribir(
        raiz,
        "api/src/main/java/demo/Banco.java",
        "package demo; public class Banco { /** Triple. */ public static int triple(int n) { return n * ClienteCore.factor(); } }",
    )
    for mod in ("core", "api"):
        escribir(raiz, f"{mod}/src/test/java/demo/ExistenteTest.java", "NO COMPILAR")
    escribir(
        pruebas,
        "api/src/test/java/demo/BancoTest.java",
        "package demo; import org.junit.jupiter.api.Test; import static org.junit.jupiter.api.Assertions.assertEquals; class BancoTest { @Test void ok() { assertEquals(12, Banco.triple(4)); } }",
    )
    modulo = "api/src/main/java/demo/Banco.java"
    _verificar_offline(cliente_docker, raiz, pruebas, modulo)
    config = cargar_configuracion(simulado=True).config
    imagen = preparar_imagen(raiz, cliente_docker, imagen=IMAGEN_JAVA)
    pit = ejecutar_pit(
        imagen,
        raiz,
        pruebas,
        modulo,
        ["Banco.triple"],
        limites=config.limites_sandbox("java"),
        cliente=cliente_docker,
    )
    assert pit.funciones["Banco.triple"].estado != "error", pit.funciones[
        "Banco.triple"
    ].mensaje
