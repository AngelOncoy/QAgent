"""Configuración real Gradle sin red, sin compilar y sin IA (#310)."""

import pytest

from qagent.sandbox.gradle import GradleNoAdmitido
from qagent.sandbox.gradle_modelo import obtener_modelo
from qagent.sandbox.modelos import LimitesSandbox

pytestmark = pytest.mark.docker


@pytest.mark.parametrize("dsl", ["gradle", "gradle.kts"])
def test_modelo_multimodulo_real(cliente_docker, tmp_path, dsl):
    (tmp_path / f"settings.{dsl}").write_text(
        'rootProject.name = "ejemplo"\ninclude("core", "api")\n', encoding="utf-8"
    )
    for nombre in ("core", "api"):
        carpeta = tmp_path / nombre
        carpeta.mkdir()
        (carpeta / f"build.{dsl}").write_text(
            'plugins { id("java-library") }\n', encoding="utf-8"
        )
    antes = {
        p.relative_to(tmp_path): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    dato = obtener_modelo(
        tmp_path,
        cliente=cliente_docker,
        limites=LimitesSandbox(cpus=2, memoria="3g", timeout_s=120),
    )
    assert {p["ruta"] for p in dato["proyectos"]} == {":", ":core", ":api"}
    assert {p["directorio"] for p in dato["proyectos"]} == {".", "core", "api"}
    despues = {
        p.relative_to(tmp_path): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    assert antes == despues


@pytest.mark.parametrize(
    "configuracion,motivo",
    [
        (
            "java { toolchain { languageVersion = JavaLanguageVersion.of(21) } }",
            "jdk_incompatible",
        ),
        ("sourceSets.main.java.setSrcDirs(['custom/java'])", "fuentes_no_admitidas"),
        (
            "tasks.register('otra') {}; tasks.configureEach { if (name == 'qagentModelo') dependsOn 'otra' }",
            "modelo_no_disponible",
        ),
        (
            "dependencies { implementation('org.example:lib:1.+') }",
            "modelo_no_disponible",
        ),
        (
            "dependencies { annotationProcessor('org.example:processor:1.0') }",
            "modelo_no_disponible",
        ),
        ("sourceSets.create('integrationTest')", "modelo_no_disponible"),
        (
            "repositories { maven { url = uri('https://example.test/maven'); credentials { username = 'control'; password = 'NO_ES_UN_SECRETO_REAL' } } }",
            "modelo_no_disponible",
        ),
    ],
)
def test_configuracion_no_admitida_no_aprueba_modelo(
    cliente_docker, tmp_path, configuracion, motivo
):
    (tmp_path / "settings.gradle").write_text(
        "rootProject.name = 'negativo'", encoding="utf-8"
    )
    (tmp_path / "build.gradle").write_text(
        "plugins { id('java') }\n" + configuracion, encoding="utf-8"
    )
    with pytest.raises(GradleNoAdmitido) as error:
        obtener_modelo(
            tmp_path,
            cliente=cliente_docker,
            limites=LimitesSandbox(cpus=2, memoria="3g", timeout_s=120),
        )
    assert error.value.motivo == motivo
