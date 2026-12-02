"""Metadatos Gradle reales en disco, sin ejecutar builds, Docker ni IA (#310)."""

from pathlib import Path

import pytest

from qagent.sandbox import gradle


def escribir(raiz: Path, nombre: str, contenido: str) -> Path:
    archivo = raiz / nombre
    archivo.parent.mkdir(parents=True, exist_ok=True)
    archivo.write_text(contenido, encoding="utf-8")
    return archivo


def wrapper(raiz: Path, contenido: str | None = None) -> Path:
    version, sha = gradle.herramientas_gradle()
    return escribir(
        raiz,
        "gradle/wrapper/gradle-wrapper.properties",
        contenido
        if contenido is not None
        else (
            "distributionBase=GRADLE_USER_HOME\n"
            "distributionPath=wrapper/dists\n"
            f"distributionUrl=https\\://services.gradle.org/distributions/gradle-{version}-bin.zip\n"
            f"distributionSha256Sum={sha}\n"
            "networkTimeout=10000\nvalidateDistributionUrl=true\n"
            "zipStoreBase=GRADLE_USER_HOME\nzipStorePath=wrapper/dists\n"
        ),
    )


@pytest.mark.parametrize("extension", ["gradle", "gradle.kts"])
@pytest.mark.parametrize("agregador", [False, True])
def test_reconoce_raiz_simple_y_agregadora_sin_adivinar_modulos(
    tmp_path, extension, agregador
):
    escribir(tmp_path, f"settings.{extension}", 'include("core", "api")\n')
    if not agregador:
        escribir(tmp_path, f"build.{extension}", "plugins { java }\n")
    datos = gradle.inspeccionar(tmp_path)
    assert datos.settings == f"settings.{extension}"
    assert datos.build == (None if agregador else f"build.{extension}")
    assert datos.requiere_modelo_docker
    assert datos.wrapper is None


def test_build_sin_settings_es_un_candidato_no_una_construccion_aprobada(tmp_path):
    escribir(tmp_path, "build.gradle", "apply plugin: 'java'\n")
    datos = gradle.inspeccionar(tmp_path)
    assert datos.settings is None
    assert datos.requiere_modelo_docker


def test_preserva_prioridad_maven_aunque_gradle_sea_ambiguo(tmp_path):
    escribir(tmp_path, "pom.xml", "<project/>")
    escribir(tmp_path, "build.gradle", "")
    escribir(tmp_path, "build.gradle.kts", "")
    assert gradle.seleccionar_gestor(tmp_path) == "maven"
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "gestor_incorrecto"


@pytest.mark.parametrize("base", ["build.gradle", "settings.gradle"])
def test_rechaza_dos_dsl_para_el_mismo_descriptor(tmp_path, base):
    escribir(tmp_path, base, "")
    escribir(tmp_path, base + ".kts", "")
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "dsl_ambiguo"


def test_admite_dsl_distintos_entre_build_y_settings(tmp_path):
    escribir(tmp_path, "build.gradle", "")
    escribir(tmp_path, "settings.gradle.kts", "")
    assert gradle.inspeccionar(tmp_path).settings == "settings.gradle.kts"


def test_wrapper_original_no_se_modifica_ni_se_ejecuta(tmp_path, monkeypatch):
    escribir(tmp_path, "build.gradle", "throw new GradleException('no ejecutar')")
    escribir(tmp_path, "gradlew", "no ejecutar wrapper\n")
    archivo = wrapper(tmp_path)
    antes = {
        p.relative_to(tmp_path): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }

    def prohibido(*args, **kwargs):
        pytest.fail("La inspección no puede ejecutar procesos")

    monkeypatch.setattr("subprocess.Popen", prohibido)
    datos = gradle.inspeccionar(tmp_path)
    assert datos.wrapper == archivo.relative_to(tmp_path).as_posix()
    assert datos.version == gradle.herramientas_gradle()[0]
    despues = {
        p.relative_to(tmp_path): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    assert antes == despues


@pytest.mark.parametrize("sufijo", ["", "\ndistributionSha256Sum={sha}"])
@pytest.mark.parametrize("host", ["services.gradle.org", "downloads.gradle.org"])
def test_wrapper_oficial_con_checksum_opcional(tmp_path, host, sufijo):
    escribir(tmp_path, "build.gradle", "")
    version, sha = gradle.herramientas_gradle()
    wrapper(
        tmp_path,
        f"distributionUrl=https://{host}/distributions/gradle-{version}-bin.zip"
        + sufijo.format(sha=sha),
    )
    assert gradle.inspeccionar(tmp_path).wrapper


@pytest.mark.parametrize(
    "contenido",
    [
        "distributionUrl=https://otra.example/gradle-{version}-bin.zip",
        "distributionUrl=https://services.gradle.org/distributions/gradle-8.0-bin.zip",
        "distributionUrl=https://services.gradle.org/distributions/gradle-{version}-all.zip",
        "distributionUrl=http://services.gradle.org/distributions/gradle-{version}-bin.zip",
        "distributionUrl=https://services.gradle.org.ejemplo.invalid/distributions/gradle-{version}-bin.zip",
        "distributionUrl=https://usuario:SECRETO@services.gradle.org/distributions/gradle-{version}-bin.zip",
        "distributionUrl=https://services.gradle.org/distributions/gradle-{version}-bin.zip?token=SECRETO",
        "distributionUrl=file:///tmp/gradle-{version}-bin.zip",
        "distributionUrl=../gradle-{version}-bin.zip",
        "distributionUrl=${{VERSION}}",
        "networkTimeout=10000",
    ],
)
def test_wrapper_incompatible_no_cambia_version_ni_expone_url(tmp_path, contenido):
    escribir(tmp_path, "build.gradle", "")
    version, _ = gradle.herramientas_gradle()
    archivo = wrapper(tmp_path, contenido.format(version=version))
    antes = archivo.read_bytes()
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "wrapper_incompatible"
    assert "SECRETO" not in str(error.value)
    assert archivo.read_bytes() == antes


@pytest.mark.parametrize("checksum", ["0" * 64, "invalido", ""])
def test_checksum_incorrecto_se_rechaza(tmp_path, checksum):
    escribir(tmp_path, "build.gradle", "")
    version, _ = gradle.herramientas_gradle()
    wrapper(
        tmp_path,
        f"distributionUrl=https://services.gradle.org/distributions/gradle-{version}-bin.zip\ndistributionSha256Sum={checksum}",
    )
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "checksum_incompatible"


def test_properties_escapes_y_continuacion_no_evaluan_expresiones(tmp_path):
    escribir(tmp_path, "build.gradle", "")
    version, _ = gradle.herramientas_gradle()
    wrapper(
        tmp_path,
        "! comentario\n# comentario\ndistribution\\u0055rl : https\\://services.gradle.org/\\\n  distributions/gradle-"
        + version
        + "-bin.zip\n",
    )
    assert gradle.inspeccionar(tmp_path).wrapper


@pytest.mark.parametrize("separador", ["\n", "\r\n", "\r"])
def test_comentario_en_continuacion_no_crea_una_propiedad_duplicada(
    tmp_path, separador
):
    escribir(tmp_path, "build.gradle", "")
    archivo = wrapper(tmp_path)
    archivo.write_bytes(
        archivo.read_bytes()
        + separador.join(["", "\\", "#nota\\", "distributionUrl=metadato"]).encode(
            "ascii"
        )
    )
    assert gradle.inspeccionar(tmp_path).wrapper


@pytest.mark.parametrize(
    "extra",
    [
        "distributionUrl=otra",
        r"distribution\u0055rl=otra",
    ],
)
def test_propiedad_duplicada_se_rechaza_incluso_con_escapes(tmp_path, extra):
    escribir(tmp_path, "build.gradle", "")
    archivo = wrapper(tmp_path)
    archivo.write_text(archivo.read_text() + "\n" + extra, encoding="utf-8")
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "wrapper_ambiguo"


@pytest.mark.parametrize(
    "contenido", [r"distribution\uZZZZrl=x", "distributionUrl=x\\", "\\"]
)
def test_properties_malformadas_se_rechazan(tmp_path, contenido):
    escribir(tmp_path, "build.gradle", "")
    wrapper(tmp_path, contenido)
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "wrapper_invalido"


@pytest.mark.parametrize(
    "nombre", ["gradlew", "gradlew.bat", "gradle/wrapper/gradle-wrapper.jar"]
)
def test_wrapper_sin_propiedades_no_se_ignora(tmp_path, nombre):
    escribir(tmp_path, "build.gradle", "")
    escribir(tmp_path, nombre, "no ejecutar")
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "wrapper_incompleto"


@pytest.mark.parametrize("atributo", ["is_symlink", "is_junction"])
def test_rechaza_directorio_wrapper_enlazado_antes_de_abrirlo(
    tmp_path, monkeypatch, atributo
):
    escribir(tmp_path, "build.gradle", "")
    wrapper(tmp_path)
    original = getattr(Path, atributo, lambda self: False)
    monkeypatch.setattr(
        Path, atributo, lambda p: p == tmp_path / "gradle" or original(p), raising=False
    )
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "ruta_enlazada"


@pytest.mark.parametrize(
    "nombre", ["build.gradle", "gradle/wrapper/gradle-wrapper.properties"]
)
def test_no_trunca_descriptores_excesivos(tmp_path, monkeypatch, nombre):
    escribir(tmp_path, "build.gradle", "")
    escribir(tmp_path, nombre, "x" * 65)
    monkeypatch.setattr(gradle, "MAX_DESCRIPTOR", 64)
    monkeypatch.setattr(gradle, "MAX_WRAPPER", 64)
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "descriptor_excesivo"


def test_directorio_no_se_acepta_como_descriptor(tmp_path):
    (tmp_path / "build.gradle").mkdir()
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "descriptor_invalido"


def test_carpeta_vacia_no_se_anuncia_como_gradle(tmp_path):
    assert gradle.seleccionar_gestor(tmp_path) is None
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.inspeccionar(tmp_path)
    assert error.value.motivo == "gestor_incorrecto"


def test_receta_ambigua_no_fija_una_version_arbitraria(tmp_path, monkeypatch):
    receta = escribir(
        tmp_path,
        "Dockerfile",
        "ARG GRADLE_VERSION=9.8.2\nARG GRADLE_VERSION=9.9.2\nARG GRADLE_SHA256="
        + "a" * 64,
    )
    monkeypatch.setattr(gradle, "RECETA", receta)
    with pytest.raises(gradle.GradleNoAdmitido) as error:
        gradle.herramientas_gradle()
    assert error.value.motivo == "receta_invalida"
