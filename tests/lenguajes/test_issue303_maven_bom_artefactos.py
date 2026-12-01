"""Pruebas sin Docker de BOM internos, classifiers y tipos admitidos en Maven (#303)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qagent.lenguajes.java_construccion import (
    clasificar_construccion,
    comando_construccion,
    huella_construccion,
)
from qagent.lenguajes.java_ejecucion import PREVIOS, REACTOR, TESTS, preparar_java
from qagent.lenguajes.java_vigencia import claves
from qagent.sandbox.imagen import (
    _dockerfile_maven,
    etiqueta_para_dependencias,
    preparar_imagen,
)
from qagent.sandbox.maven import (
    analizar_reactor_objetivo,
    comprobar_preparacion,
    contexto_dependencias,
    explicar_fallo,
    inspeccionar,
    orden_instalacion_pom,
)
from qagent.sandbox.modelos import (
    IMAGEN_JAVA,
    ErrorConstruccionImagen,
    ErrorPreparacionSandbox,
    ResultadoSandbox,
)


def _escribir(raiz: Path, ruta: str, texto: str) -> Path:
    destino = raiz / ruta
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(texto, encoding="utf-8")
    return destino


def _pom(cuerpo: str) -> str:
    return (
        '<project xmlns="http://maven.apache.org/POM/4.0.0">'
        "<modelVersion>4.0.0</modelVersion>" + cuerpo + "</project>"
    )


def _reactor_con_bom(raiz: Path) -> None:
    _escribir(
        raiz,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1.0</version>"
            "<packaging>pom</packaging>"
            "<properties><maven.compiler.release>21</maven.compiler.release></properties>"
            "<modules><module>bom</module><module>core</module><module>api</module></modules>"
        ),
    )
    padre = "<parent><groupId>demo</groupId><artifactId>raiz</artifactId><version>1.0</version></parent>"
    _escribir(
        raiz,
        "bom/pom.xml",
        _pom(
            padre + "<artifactId>mi-bom</artifactId><packaging>pom</packaging>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>${project.version}</version></dependency>"
            "<dependency><groupId>org.apache.commons</groupId><artifactId>commons-lang3</artifactId><version>3.17.0</version></dependency>"
            "</dependencies></dependencyManagement>"
        ),
    )
    _escribir(raiz, "core/pom.xml", _pom(padre + "<artifactId>core</artifactId>"))
    _escribir(
        raiz,
        "api/pom.xml",
        _pom(
            padre + "<artifactId>api</artifactId>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>mi-bom</artifactId><version>1.0</version><type>pom</type><scope>import</scope></dependency>"
            "</dependencies></dependencyManagement>"
            "<dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId></dependency>"
            "<dependency><groupId>org.apache.commons</groupId><artifactId>commons-lang3</artifactId></dependency>"
            "</dependencies>"
        ),
    )


def test_bom_interno_se_admite_conserva_gestion_y_resuelve_orden_instalacion(tmp_path):
    _reactor_con_bom(tmp_path)
    diag = comprobar_preparacion(tmp_path)
    assert diag["compatible"] is True, diag["mensaje"]

    archivos = inspeccionar(tmp_path).archivos
    assert orden_instalacion_pom(archivos) == ("pom.xml", "bom/pom.xml")

    transformados = contexto_dependencias(archivos)
    # El BOM conserva su dependencyManagement completo.
    assert transformados["bom/pom.xml"] == archivos["bom/pom.xml"]
    # api/pom.xml conserva el import del BOM y commons-lang3, pero omite demo:core en la copia de descarga.
    api_arbol = ET.fromstring(transformados["api/pom.xml"])
    imports = api_arbol.findall("{*}dependencyManagement/{*}dependencies/{*}dependency")
    assert len(imports) == 1
    assert imports[0].findtext("{*}artifactId") == "mi-bom"
    deps = api_arbol.findall("{*}dependencies/{*}dependency")
    assert [d.findtext("{*}artifactId") for d in deps] == ["commons-lang3"]
    # El archivo original en disco no se modifica.
    assert b"<artifactId>core</artifactId>" in (tmp_path / "api/pom.xml").read_bytes()

    dockerfile = _dockerfile_maven(IMAGEN_JAVA, archivos)
    pos_raiz = dockerfile.index("mvn -f pom.xml -N")
    pos_bom = dockerfile.index("mvn -f bom/pom.xml -N")
    pos_offline = dockerfile.index("mvn dependency:go-offline")
    assert pos_raiz < pos_bom < pos_offline


def test_bom_encadenado_respeta_orden_topologico_e_import_sobre_externos(tmp_path):
    _escribir(
        tmp_path,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version>"
            "<packaging>pom</packaging>"
            "<modules><module>bom-base</module><module>bom-app</module><module>core</module><module>api</module></modules>"
        ),
    )
    _escribir(
        tmp_path,
        "bom-base/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>bom-base</artifactId><version>1</version><packaging>pom</packaging>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version></dependency>"
            "</dependencies></dependencyManagement>"
        ),
    )
    _escribir(
        tmp_path,
        "bom-app/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>bom-app</artifactId><version>1</version><packaging>pom</packaging>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>bom-base</artifactId><version>1</version><type>pom</type><scope>import</scope></dependency>"
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>2</version></dependency>"
            "</dependencies></dependencyManagement>"
        ),
    )
    _escribir(
        tmp_path,
        "core/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>core</artifactId><version>1</version>"
        ),
    )
    # api importa bom-app: bom-app redefine demo:core a version 2 (externa).
    _escribir(
        tmp_path,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>bom-app</artifactId><version>1</version><type>pom</type><scope>import</scope></dependency>"
            "</dependencies></dependencyManagement>"
            "<dependencies><dependency><groupId>demo</groupId><artifactId>core</artifactId></dependency></dependencies>"
        ),
    )
    archivos = inspeccionar(tmp_path).archivos
    orden = orden_instalacion_pom(archivos)
    assert orden.index("bom-base/pom.xml") < orden.index("bom-app/pom.xml")
    transformados = contexto_dependencias(archivos)
    # demo:core version 2 es externa al reactor (local es version 1), por lo que NO se omite.
    deps = ET.fromstring(transformados["api/pom.xml"]).findall(
        "{*}dependencies/{*}dependency"
    )
    assert len(deps) == 1
    assert deps[0].findtext("{*}artifactId") == "core"


def test_dependencia_interna_tipo_pom_se_conserva_e_instala_antes_de_go_offline(
    tmp_path,
):
    _escribir(
        tmp_path,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version>"
            "<packaging>pom</packaging>"
            "<modules><module>comunes</module><module>api</module></modules>"
        ),
    )
    _escribir(
        tmp_path,
        "comunes/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>comunes</artifactId><version>1</version><packaging>pom</packaging>"
            "<dependencies><dependency><groupId>org.apache.commons</groupId><artifactId>commons-lang3</artifactId><version>3.17.0</version></dependency></dependencies>"
        ),
    )
    _escribir(
        tmp_path,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            "<dependencies><dependency><groupId>demo</groupId><artifactId>comunes</artifactId><version>1</version><type>pom</type></dependency></dependencies>"
        ),
    )
    assert comprobar_preparacion(tmp_path)["compatible"] is True
    archivos = inspeccionar(tmp_path).archivos
    orden = orden_instalacion_pom(archivos)
    assert "comunes/pom.xml" in orden
    transformados = contexto_dependencias(archivos)
    # La dependencia type=pom permanece en api/pom.xml para que go-offline recorra commons-lang3.
    deps = ET.fromstring(transformados["api/pom.xml"]).findall(
        "{*}dependencies/{*}dependency"
    )
    assert len(deps) == 1
    assert deps[0].findtext("{*}type") == "pom"


@pytest.mark.parametrize("forma", ["test_jar", "classifier_tests"])
def test_test_jar_interno_conserva_test_sources_del_productor_con_surefire_omitido(
    tmp_path, forma
):
    raiz, pruebas = tmp_path / "repo", tmp_path / "pruebas"
    _escribir(
        raiz,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version>"
            "<packaging>pom</packaging>"
            "<modules><module>core</module><module>helper</module><module>api</module></modules>"
        ),
    )
    _escribir(
        raiz,
        "core/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>core</artifactId><version>1</version>"
        ),
    )
    _escribir(
        raiz,
        "helper/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>helper</artifactId><version>1</version>"
        ),
    )
    dep_extra = (
        "<type>test-jar</type>"
        if forma == "test_jar"
        else "<classifier>tests</classifier>"
    )
    _escribir(
        raiz,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            "<dependencies>"
            f"<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version>{dep_extra}<scope>test</scope></dependency>"
            "<dependency><groupId>demo</groupId><artifactId>helper</artifactId><version>1</version></dependency>"
            "</dependencies>"
        ),
    )
    _escribir(
        raiz,
        "api/src/main/java/demo/Banco.java",
        "package demo; public class Banco { public static int f() { return 1; } }",
    )
    _escribir(
        pruebas,
        "BancoTest.java",
        "package demo; import org.junit.jupiter.api.Test; class BancoTest { @Test void ok() {} }",
    )
    archivos = inspeccionar(raiz).archivos
    transformados = contexto_dependencias(archivos)
    assert (
        ET.fromstring(transformados["api/pom.xml"]).findall(
            "{*}dependencies/{*}dependency"
        )
        == []
    )

    # scope=test no requiere package en compilación de producción (ADR-020).
    cmd_build = comando_construccion(raiz, ["api/src/main/java/demo/Banco.java"])
    assert cmd_build[-2:] == ["clean", "compile"]

    preparar_java(raiz, pruebas, "api/src/main/java/demo/Banco.java")
    core_pom = ET.parse(raiz / REACTOR / "core/pom.xml").getroot()
    helper_pom = ET.parse(raiz / REACTOR / "helper/pom.xml").getroot()
    assert core_pom.findtext("{*}build/{*}testSourceDirectory") == (
        "/work/proyecto/core/src/test/java"
    )
    assert helper_pom.findtext("{*}build/{*}testSourceDirectory").endswith(TESTS)
    surefire_core = next(
        p
        for p in core_pom.findall("{*}build/{*}plugins/{*}plugin")
        if p.findtext("{*}artifactId") == "maven-surefire-plugin"
    )
    assert surefire_core.findtext("{*}configuration/{*}skip") == "true"
    assert (raiz / REACTOR / PREVIOS).read_text(encoding="utf-8") == "core,helper"


def test_classifier_interno_produccion_activa_package_e_instalacion_previa(tmp_path):
    raiz, pruebas = tmp_path / "repo", tmp_path / "pruebas"
    _escribir(
        raiz,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version>"
            "<packaging>pom</packaging>"
            "<modules><module>core</module><module>api</module></modules>"
        ),
    )
    _escribir(
        raiz,
        "core/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>core</artifactId><version>1</version>"
        ),
    )
    _escribir(
        raiz,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            "<dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><classifier>client</classifier></dependency>"
            "<dependency><groupId>com.example</groupId><artifactId>ext</artifactId><version>1</version><classifier>linux-x86_64</classifier></dependency>"
            "</dependencies>"
        ),
    )
    _escribir(
        raiz,
        "api/src/main/java/demo/Banco.java",
        "package demo; public class Banco { public static int f() { return 1; } }",
    )
    _escribir(
        pruebas,
        "BancoTest.java",
        "package demo; import org.junit.jupiter.api.Test; class BancoTest { @Test void ok() {} }",
    )
    archivos = inspeccionar(raiz).archivos
    transformados = contexto_dependencias(archivos)
    deps = ET.fromstring(transformados["api/pom.xml"]).findall(
        "{*}dependencies/{*}dependency"
    )
    # La dependencia externa con classifier se conserva; la interna se omite en descarga.
    assert [d.findtext("{*}artifactId") for d in deps] == ["ext"]

    cmd_build = comando_construccion(raiz, ["api/src/main/java/demo/Banco.java"])
    assert cmd_build[-2:] == ["clean", "package"]
    assert "-Dmaven.test.skip=true" in cmd_build

    preparar_java(raiz, pruebas, "api/src/main/java/demo/Banco.java")
    assert (raiz / REACTOR / PREVIOS).read_text(encoding="utf-8") == "core"


def test_test_jar_en_scope_compile_omite_maven_test_skip_en_construccion(tmp_path):
    _escribir(
        tmp_path,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version>"
            "<packaging>pom</packaging><modules><module>core</module><module>api</module></modules>"
        ),
    )
    _escribir(
        tmp_path,
        "core/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>core</artifactId><version>1</version>"
        ),
    )
    _escribir(
        tmp_path,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            "<dependencies><dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><type>test-jar</type></dependency></dependencies>"
        ),
    )
    _escribir(
        tmp_path,
        "api/src/main/java/demo/Banco.java",
        "package demo; public class Banco { public static int f() { return 1; } }",
    )
    cmd = comando_construccion(tmp_path, ["api/src/main/java/demo/Banco.java"])
    assert cmd[-2:] == ["clean", "package"]
    assert "-DskipTests=true" in cmd
    assert "-Dmaven.test.skip=true" not in cmd


def test_cambio_en_bom_invalida_imagen_construccion_y_reutilizacion(tmp_path):
    _reactor_con_bom(tmp_path)
    fuente = _escribir(
        tmp_path,
        "api/src/main/java/demo/Banco.java",
        "package demo; public class Banco { /** Suma. */ public static int sumar(int a) { return a; } }",
    )
    docker = MagicMock()
    from docker.errors import ImageNotFound

    docker.images.get.side_effect = [
        MagicMock(),
        ImageNotFound("nueva"),
        MagicMock(),
        MagicMock(),
    ]
    et1 = preparar_imagen(tmp_path, docker, imagen=IMAGEN_JAVA)
    cmd = comando_construccion(tmp_path, ["api/src/main/java/demo/Banco.java"])
    img_id = "sha256:" + "a" * 64
    h1 = huella_construccion(tmp_path, img_id, cmd)
    modulos = [
        {
            "ruta": "api/src/main/java/demo/Banco.java",
            "huella": __import__("hashlib").sha256(fuente.read_bytes()).hexdigest(),
            "funciones": [{"nombre": "Banco.sumar", "docstring": "Suma."}],
        }
    ]
    c1 = claves(tmp_path, modulos, imagen=et1)

    # Modifica únicamente el BOM.
    bom_ruta = tmp_path / "bom/pom.xml"
    bom_ruta.write_text(
        bom_ruta.read_text(encoding="utf-8").replace("3.17.0", "3.18.0"),
        encoding="utf-8",
    )
    et2 = etiqueta_para_dependencias("java-", inspeccionar(tmp_path).archivos)
    h2 = huella_construccion(tmp_path, img_id, cmd)
    c2 = claves(tmp_path, modulos, imagen=et2)

    assert et1 != et2
    assert h1 != h2
    assert c1 != c2


@pytest.mark.parametrize(
    "dependencia,esperado",
    [
        (
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><type>war</type></dependency>",
            "no está admitido",
        ),
        (
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><classifier>sources</classifier></dependency>",
            "no está admitido",
        ),
        (
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><type>test-jar</type><classifier>otro</classifier></dependency>",
            "no admite classifier",
        ),
        (
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><type>pom</type></dependency>",
            "declara packaging 'jar'",
        ),
        (
            "<dependency><groupId>demo</groupId><artifactId>bom</artifactId><version>1</version></dependency>",
            "packaging 'pom'",
        ),
        (
            "<dependency><groupId>demo</groupId><artifactId>bom</artifactId><version>1</version><type>pom</type><scope>import</scope></dependency>",
            "dependencyManagement",
        ),
    ],
)
def test_rechaza_temprano_tipos_y_classifiers_internos_no_admitidos(
    tmp_path, dependencia, esperado
):
    _escribir(
        tmp_path,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version><packaging>pom</packaging>"
            "<modules><module>bom</module><module>core</module><module>api</module></modules>"
        ),
    )
    _escribir(
        tmp_path,
        "bom/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>bom</artifactId><version>1</version><packaging>pom</packaging>"
        ),
    )
    _escribir(
        tmp_path,
        "core/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>core</artifactId><version>1</version>"
        ),
    )
    _escribir(
        tmp_path,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            f"<dependencies>{dependencia}</dependencies>"
        ),
    )
    diag = comprobar_preparacion(tmp_path)
    assert diag["compatible"] is False
    assert esperado in diag["mensaje"]


def test_rechaza_temprano_bom_sobre_jar_y_ciclos_bom_o_modulos(tmp_path):
    # 1. BOM apuntando a un módulo jar
    _escribir(
        tmp_path,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version><packaging>pom</packaging>"
            "<modules><module>core</module><module>api</module></modules>"
        ),
    )
    _escribir(
        tmp_path,
        "core/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>core</artifactId><version>1</version>"
        ),
    )
    _escribir(
        tmp_path,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><type>pom</type><scope>import</scope></dependency>"
            "</dependencies></dependencyManagement>"
        ),
    )
    diag = comprobar_preparacion(tmp_path)
    assert diag["compatible"] is False
    assert "packaging 'pom'" in diag["mensaje"]

    # 2. Ciclo entre dos BOM internos
    _escribir(
        tmp_path,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version><packaging>pom</packaging>"
            "<modules><module>bom-a</module><module>bom-b</module></modules>"
        ),
    )
    _escribir(
        tmp_path,
        "bom-a/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>bom-a</artifactId><version>1</version><packaging>pom</packaging>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>bom-b</artifactId><version>1</version><type>pom</type><scope>import</scope></dependency>"
            "</dependencies></dependencyManagement>"
        ),
    )
    _escribir(
        tmp_path,
        "bom-b/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>bom-b</artifactId><version>1</version><packaging>pom</packaging>"
            "<dependencyManagement><dependencies>"
            "<dependency><groupId>demo</groupId><artifactId>bom-a</artifactId><version>1</version><type>pom</type><scope>import</scope></dependency>"
            "</dependencies></dependencyManagement>"
        ),
    )
    with pytest.raises(ErrorConstruccionImagen, match="ciclo"):
        contexto_dependencias(inspeccionar(tmp_path).archivos)

    # 3. Ciclo entre dependencias internas de módulos
    _escribir(
        tmp_path,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version><packaging>pom</packaging>"
            "<modules><module>bom-a</module><module>bom-b</module></modules>"
        ),
    )
    _escribir(
        tmp_path,
        "bom-a/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>a</artifactId><version>1</version>"
            "<dependencies><dependency><groupId>demo</groupId><artifactId>b</artifactId><version>1</version></dependency></dependencies>"
        ),
    )
    _escribir(
        tmp_path,
        "bom-b/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>b</artifactId><version>1</version>"
            "<dependencies><dependency><groupId>demo</groupId><artifactId>a</artifactId><version>1</version></dependency></dependencies>"
        ),
    )
    with pytest.raises(ErrorConstruccionImagen, match="ciclo"):
        analizar_reactor_objetivo(inspeccionar(tmp_path).archivos, "bom-a")


def test_preparar_java_propaga_error_si_falta_modulo_o_tipo_es_invalido(tmp_path):
    raiz, pruebas = tmp_path / "repo", tmp_path / "pruebas"
    _escribir(
        raiz,
        "pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>raiz</artifactId><version>1</version><packaging>pom</packaging>"
            "<modules><module>core</module><module>api</module></modules>"
        ),
    )
    _escribir(
        raiz,
        "core/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>core</artifactId><version>1</version>"
        ),
    )
    _escribir(
        raiz,
        "api/pom.xml",
        _pom(
            "<groupId>demo</groupId><artifactId>api</artifactId><version>1</version>"
            "<dependencies><dependency><groupId>demo</groupId><artifactId>core</artifactId><version>1</version><type>war</type></dependency></dependencies>"
        ),
    )
    _escribir(
        pruebas,
        "BancoTest.java",
        "class BancoTest {}",
    )
    with pytest.raises(ErrorPreparacionSandbox, match="no está admitido"):
        preparar_java(raiz, pruebas, "api/src/main/java/demo/Banco.java")


def test_diagnostico_bom_y_ciclo_en_logs_maven():
    assert "BOM" in explicar_fallo(
        {}, "[ERROR] Non-resolvable import POM: Could not find artifact demo:bom:pom:1"
    )
    assert (
        clasificar_construccion(
            ResultadoSandbox(1, "", "[ERROR] Non-resolvable import POM for demo:api")
        ).categoria
        == "dependencias"
    )
    assert (
        clasificar_construccion(
            ResultadoSandbox(
                1, "", "[ERROR] The projects in the reactor contain a cyclic reference"
            )
        ).categoria
        == "configuracion"
    )
