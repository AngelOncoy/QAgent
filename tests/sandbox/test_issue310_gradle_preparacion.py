"""Aislamiento de preparación, limpieza y rechazo de entornos incompletos."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qagent.sandbox import gradle_preparacion as gp
from qagent.sandbox.gradle import GradleNoAdmitido
from qagent.sandbox.modelos import LimitesSandbox
from tests.lenguajes.test_issue310_gradle_ejecucion import CODIGO


def configurar(tmp_path, monkeypatch, estado=0):
    raiz = tmp_path / "proyecto"
    raiz.mkdir()
    (raiz / "build.gradle").write_text("plugins { id('java') }", encoding="utf-8")
    modelo = {
        "proyectos": [
            {"ruta": ":", "directorio": ".", "java": True, "fuentes": ["src/main/java"]}
        ]
    }
    monkeypatch.setattr(gp, "obtener_modelo", lambda *a, **k: modelo)
    monkeypatch.setattr(gp.espacio, "verificar_espacio_libre", lambda: None)
    monkeypatch.setattr(gp, "ajustar_cpus_a_docker", lambda limites, cliente: limites)
    contenedor = Mock()
    contenedor.attrs = {"State": {"OOMKilled": False}}
    contenedor.logs.return_value = b"fallo de resolucion"
    opciones = {}

    def run(imagen, comando, **kwargs):
        assert imagen == "sha256:fixture"
        opciones.update(kwargs)
        assert "--offline" not in comando
        assert comando[-1] == ":qagentResolve"
        salida = next(m["Source"] for m in kwargs["mounts"] if m["Target"] == "/out")
        (Path(salida) / "cache/caches").mkdir(parents=True)
        return contenedor

    cliente = SimpleNamespace(
        containers=SimpleNamespace(run=run),
        images=SimpleNamespace(
            get=lambda etiqueta: SimpleNamespace(id="sha256:fixture")
        ),
    )
    monkeypatch.setattr(gp, "_esperar_cancelable", lambda *a: (estado, False, False))
    return raiz, cliente, contenedor, opciones


def test_preparacion_aislada_no_monta_original_ni_hereda_entorno(tmp_path, monkeypatch):
    raiz, cliente, contenedor, opciones = configurar(tmp_path, monkeypatch)
    limites = LimitesSandbox(cpus=1, memoria="1g", timeout_s=15)
    with gp.preparar_entorno(
        raiz,
        "src/main/java/demo/Calculo.java",
        CODIGO,
        limites=limites,
        cliente=cliente,
    ) as entorno:
        temporal = entorno.proyecto
        assert temporal.exists()
        assert opciones["user"] == "1000:1000"
        assert opciones["read_only"] is True
        assert opciones["network_mode"] == "bridge"
        assert opciones["cap_drop"] == ["ALL"]
        assert opciones["nano_cpus"] == 1_000_000_000
        assert opciones["mem_limit"] == "1g"
        assert set(opciones["environment"]) == {"HOME", "GRADLE_USER_HOME"}
        assert all(Path(m["Source"]) != raiz for m in opciones["mounts"])
    assert not temporal.exists()
    contenedor.remove.assert_called_once()


def test_dependencia_fallida_no_publica_cache_y_limpia_contenedor(
    tmp_path, monkeypatch
):
    raiz, cliente, contenedor, _ = configurar(tmp_path, monkeypatch, estado=1)
    with (
        pytest.raises(GradleNoAdmitido) as error,
        gp.preparar_entorno(
            raiz,
            "src/main/java/demo/Calculo.java",
            CODIGO,
            limites=LimitesSandbox(),
            cliente=cliente,
        ),
    ):
        pytest.fail("No debe entregar un entorno incompleto")
    assert error.value.motivo == "dependencias_incompletas"
    contenedor.remove.assert_called_once()


def test_cancelacion_previa_no_inicia_contenedor(tmp_path, monkeypatch):
    raiz, cliente, contenedor, _ = configurar(tmp_path, monkeypatch)
    with (
        pytest.raises(GradleNoAdmitido) as error,
        gp.preparar_entorno(
            raiz,
            "src/main/java/demo/Calculo.java",
            CODIGO,
            limites=LimitesSandbox(),
            cliente=cliente,
            cancelado=lambda: True,
        ),
    ):
        pytest.fail("No debe iniciar una preparación cancelada")
    assert error.value.motivo == "cancelado"
    contenedor.reload.assert_not_called()
