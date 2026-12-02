"""El modelo no confiable se valida antes de utilizar rutas (#310)."""

import json

import pytest

from qagent.sandbox import gradle_modelo
from qagent.sandbox.gradle import GradleNoAdmitido
from qagent.sandbox.gradle_modelo import validar_modelo
from qagent.sandbox.modelos import LimitesSandbox, ResultadoSandbox


def modelo():
    return {
        "version": 1,
        "gradle": "9.8.2",
        "proyectos": [
            {
                "ruta": ":",
                "directorio": ".",
                "java": True,
                "fuentes": ["src/main/java"],
                "recursos": ["src/main/resources"],
                "toolchain": None,
                "release": 17,
                "plugins": [],
            }
        ],
    }


def test_modelo_estandar_preserva_release():
    dato = modelo()
    assert validar_modelo(json.dumps(dato).encode(), "9.8.2") == dato


@pytest.mark.parametrize(
    "campo,valor",
    [
        ("directorio", "../otro"),
        ("directorio", "/tmp"),
        ("directorio", "C:/otro"),
        ("fuentes", ["../otro"]),
        ("fuentes", ["custom/java"]),
        ("java", 1),
        ("ruta", ":../otro"),
        ("toolchain", 21),
        ("release", True),
        ("release", 26),
        ("plugins", "java"),
    ],
)
def test_no_utiliza_modelo_invalido(campo, valor):
    dato = modelo()
    dato["proyectos"][0][campo] = valor
    with pytest.raises(GradleNoAdmitido):
        validar_modelo(json.dumps(dato).encode(), "9.8.2")


@pytest.mark.parametrize(
    "contenido", [b"[]", b"null", b"{}", b'{"version":1,"version":1}']
)
def test_json_incompleto_o_duplicado(contenido):
    with pytest.raises(GradleNoAdmitido):
        validar_modelo(contenido, "9.8.2")


@pytest.mark.parametrize(
    "estado", ["exit_code", "timed_out", "oom_killed", "cancelado"]
)
def test_fallo_del_sandbox_no_se_convierte_en_modelo_valido(
    tmp_path, monkeypatch, estado
):
    (tmp_path / "build.gradle").write_text("", encoding="utf-8")
    salida = ResultadoSandbox(0, "", "")
    setattr(salida, estado, 1 if estado == "exit_code" else True)
    limites = LimitesSandbox(cpus=1, memoria="1g", timeout_s=10)

    def ejecutar(imagen, comando, raiz, pruebas, efectivos, **opciones):
        assert "--offline" in comando
        assert efectivos is limites
        assert (pruebas / "modelo.gradle").is_file()
        return salida

    monkeypatch.setattr(gradle_modelo, "ejecutar_en_sandbox", ejecutar)
    with pytest.raises(GradleNoAdmitido, match="sandbox"):
        gradle_modelo.obtener_modelo(tmp_path, limites=limites)


def test_proceso_exitoso_sin_informe_no_es_modelo_aprobado(tmp_path, monkeypatch):
    (tmp_path / "build.gradle").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        gradle_modelo,
        "ejecutar_en_sandbox",
        lambda *a, **k: ResultadoSandbox(0, "", ""),
    )
    with pytest.raises(GradleNoAdmitido) as error:
        gradle_modelo.obtener_modelo(tmp_path, limites=LimitesSandbox())
    assert error.value.motivo == "modelo_ausente"
