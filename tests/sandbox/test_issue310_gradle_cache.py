"""Invalidación conservadora de dependencias Gradle por todos sus inputs."""

from dataclasses import replace

import pytest

from qagent.sandbox.gradle import GradleNoAdmitido
from qagent.sandbox.gradle_cache import huella
from qagent.sandbox.modelos import LimitesSandbox


@pytest.mark.parametrize(
    "archivo",
    [
        "build.gradle",
        "settings.gradle.kts",
        "core/build.gradle",
        "gradle/libs.versions.toml",
        "gradle.lockfile",
        "gradle/verification-metadata.xml",
        "gradle/wrapper/gradle-wrapper.properties",
        "core/src/main/java/A.java",
        "api/src/main/resources/datos.txt",
        "configuracion-adicional.txt",
    ],
)
def test_cada_input_del_build_invalida_cache(tmp_path, archivo):
    destino = tmp_path / archivo
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(b"antes")
    anterior = huella(tmp_path, "sha256:base", LimitesSandbox())
    destino.write_bytes(b"despues")
    assert huella(tmp_path, "sha256:base", LimitesSandbox()) != anterior


def test_imagen_y_limites_forman_parte_de_la_huella(tmp_path):
    limites = LimitesSandbox()
    anterior = huella(tmp_path, "sha256:a", limites)
    assert anterior == huella(tmp_path, "sha256:a", limites)
    assert anterior != huella(tmp_path, "sha256:b", limites)
    assert anterior != huella(tmp_path, "sha256:a", replace(limites, timeout_s=500))


def test_entradas_enlazadas_no_generan_cache(tmp_path, monkeypatch):
    archivo = tmp_path / "build.gradle"
    archivo.write_bytes(b"build")
    original = type(archivo).is_symlink
    monkeypatch.setattr(
        type(archivo), "is_symlink", lambda p: p == archivo or original(p)
    )
    with pytest.raises(GradleNoAdmitido):
        huella(tmp_path, "sha256:a", LimitesSandbox())


def test_reutilizar_id_inmutable_registra_uso_por_etiqueta_para_limpieza(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from qagent.sandbox import gradle_cache as cache

    (tmp_path / "build.gradle").write_text("plugins { id('java') }")
    modelo = {"proyectos": [{"ruta": ":", "directorio": ".", "java": True}]}
    monkeypatch.setattr(cache, "obtener_modelo", lambda *a, **k: modelo)
    usos = []
    monkeypatch.setattr(cache, "registrar_uso", usos.append)

    def obtener(etiqueta):
        if etiqueta == "qagent-sandbox:java":
            return SimpleNamespace(id="sha256:base")
        return SimpleNamespace(
            id="sha256:preparada",
            labels={"qagent.gradle.huella": etiqueta.rsplit("-", 1)[1]},
        )

    cliente = SimpleNamespace(images=SimpleNamespace(get=obtener))
    assert (
        cache.preparar_imagen_gradle(tmp_path, cliente, LimitesSandbox())
        == "sha256:preparada"
    )
    assert len(usos) == 1 and usos[0].startswith("qagent-sandbox:java-gradle-")
