"""Modelo Gradle obtenido en Docker, validado antes de usar sus rutas (#310)."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from qagent.sandbox.ejecucion import ejecutar_en_sandbox
from qagent.sandbox.gradle import GradleNoAdmitido, inspeccionar
from qagent.sandbox.modelos import IMAGEN_JAVA, LimitesSandbox
from qagent.storage.diagnostico_entorno import sanear_diagnostico

MAX_MODELO = 1_048_576
SCRIPT = Path(__file__).with_name("java") / "modelo.gradle"


def script_validado(nombre: str) -> bytes:
    """Une admisión y tarea propias; solo se evalúan dentro del contenedor."""
    java = SCRIPT.parent
    return (
        (java / "admision.gradle").read_bytes() + b"\n" + (java / nombre).read_bytes()
    )


def _ruta(valor: Any) -> str:
    if not isinstance(valor, str) or not valor or "\\" in valor:
        raise GradleNoAdmitido("modelo_invalido", "Ruta de modelo Gradle inválida.")
    ruta = PurePosixPath(valor)
    if (
        ruta.is_absolute()
        or ".." in ruta.parts
        or ":" in valor
        or ruta.as_posix() != valor
        or any(ord(c) < 32 for c in valor)
    ):
        raise GradleNoAdmitido("modelo_invalido", "Ruta de modelo Gradle no contenida.")
    return valor


def validar_modelo(contenido: bytes, version: str) -> dict[str, Any]:
    """No confía en rutas ni estructura del JSON producido por scripts externos."""
    if len(contenido) > MAX_MODELO:
        raise GradleNoAdmitido("modelo_excesivo", "El modelo Gradle supera el límite.")

    def unico(pares):
        objeto = {}
        for clave, valor in pares:
            if clave in objeto:
                raise ValueError("Clave duplicada")
            objeto[clave] = valor
        return objeto

    try:
        modelo = json.loads(contenido, object_pairs_hook=unico)
        if (
            set(modelo) != {"version", "gradle", "proyectos"}
            or type(modelo["version"]) is not int
            or modelo["version"] != 1
            or modelo["gradle"] != version
            or not isinstance(modelo["proyectos"], list)
            or not modelo["proyectos"]
        ):
            raise ValueError("Cabecera inválida")
        rutas, directorios = set(), set()
        for proyecto in modelo["proyectos"]:
            if set(proyecto) != {
                "ruta",
                "directorio",
                "java",
                "fuentes",
                "recursos",
                "toolchain",
                "release",
                "plugins",
            }:
                raise ValueError("Campos inválidos")
            nombre = proyecto["ruta"]
            if not isinstance(nombre, str) or not re.fullmatch(
                r":|(?::[A-Za-z0-9_.-]+)+", nombre
            ):
                raise ValueError("Identidad inválida")
            directorio = _ruta(proyecto["directorio"])
            if nombre in rutas or directorio in directorios:
                raise ValueError("Módulo duplicado")
            rutas.add(nombre)
            directorios.add(directorio)
            if (nombre == ":") != (directorio == "."):
                raise ValueError("Raíz inválida")
            if type(proyecto["java"]) is not bool:
                raise ValueError("Tipo Java inválido")
            for campo in ("fuentes", "recursos", "plugins"):
                if not isinstance(proyecto[campo], list) or any(
                    not isinstance(v, str) for v in proyecto[campo]
                ):
                    raise ValueError("Lista inválida")
            for campo, sufijo in (("fuentes", "java"), ("recursos", "resources")):
                esperado = (PurePosixPath(directorio) / "src/main" / sufijo).as_posix()
                valores = [_ruta(v) for v in proyecto[campo]]
                if valores != ([esperado] if proyecto["java"] else []):
                    raise GradleNoAdmitido(
                        "fuentes_no_admitidas",
                        "El proyecto usa fuentes o recursos personalizados.",
                    )
            for campo in ("toolchain", "release"):
                valor = proyecto[campo]
                if valor is not None and (
                    type(valor) is not int or valor < 8 or valor > 25
                ):
                    raise GradleNoAdmitido(
                        "jdk_incompatible", "Versión Java no admitida."
                    )
            if proyecto["toolchain"] not in (None, 25):
                raise GradleNoAdmitido(
                    "jdk_incompatible", "La toolchain requiere otro JDK."
                )
        if ":" not in rutas:
            raise ValueError("Falta raíz")
        return modelo
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as error:
        if isinstance(error, GradleNoAdmitido):
            raise
        raise GradleNoAdmitido(
            "modelo_invalido", "Modelo Gradle inválido o ambiguo."
        ) from None


def obtener_modelo(
    raiz: Path,
    *,
    limites: LimitesSandbox,
    cliente=None,
    cancelado=None,
    imagen: str = IMAGEN_JAVA,
) -> dict[str, Any]:
    """Configura una copia en Docker offline; no afirma preparación de dependencias."""
    declaracion = inspeccionar(raiz)
    informes = []

    def recoger(_copia, salida):
        archivo = salida / "gradle-modelo.json"
        if archivo.is_file() and not archivo.is_symlink():
            with archivo.open("rb") as entrada:
                informes.append(entrada.read(MAX_MODELO + 1))

    with tempfile.TemporaryDirectory(prefix="qagent-gradle-modelo-") as temporal:
        tests = Path(temporal)
        (tests / "modelo.gradle").write_bytes(script_validado("modelo.gradle"))
        resultado = ejecutar_en_sandbox(
            imagen,
            [
                "gradle",
                "--offline",
                "--no-daemon",
                "--console=plain",
                "--no-configuration-cache",
                "-Dorg.gradle.java.installations.auto-download=false",
                "--project-dir",
                "/work/proyecto",
                "--init-script",
                "/work/tests/modelo.gradle",
                "qagentModelo",
            ],
            raiz,
            tests,
            limites,
            cliente=cliente,
            cancelado=cancelado,
            al_terminar=recoger,
        )
    if (
        resultado.exit_code
        or resultado.timed_out
        or resultado.oom_killed
        or resultado.cancelado
    ):
        log = sanear_diagnostico(resultado.stdout[-8192:] + resultado.stderr[-8192:])
        motivo = "modelo_no_disponible"
        if "toolchain diferente de JDK 25" in log or "release Java fuera" in log:
            motivo = "jdk_incompatible"
        elif "fuentes o recursos personalizados" in log:
            motivo = "fuentes_no_admitidas"
        raise GradleNoAdmitido(
            motivo,
            "No se pudo obtener el modelo Gradle dentro del sandbox.\n" + log,
        )
    if len(informes) != 1:
        raise GradleNoAdmitido(
            "modelo_ausente", "Gradle no produjo un modelo verificable."
        )
    return validar_modelo(informes[0], declaracion.version)
