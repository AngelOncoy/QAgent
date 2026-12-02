"""Preparación de pruebas Gradle propias sin ejecutar código en el host (#310)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from typing import Any

from qagent.lenguajes.java_ejecucion import _identidad_prueba
from qagent.sandbox.gradle import GradleNoAdmitido

JAVA = Path(__file__).resolve().parents[1] / "sandbox/java"


def herramientas() -> dict[str, str]:
    """Versiones compartidas con Maven; no se sustituyen versiones del proyecto."""
    propiedades = (
        ET.parse(JAVA / "calentamiento/pom.xml").getroot().find("{*}properties")
    )
    junit = propiedades.findtext("{*}junit.version")
    jacoco = propiedades.findtext("{*}jacoco.version")
    if not all(re.fullmatch(r"\d+\.\d+\.\d+", v or "") for v in (junit, jacoco)):
        raise ValueError("Versiones de herramientas Java inválidas.")
    if not junit.startswith("5."):
        raise ValueError("El ejecutor requiere JUnit Jupiter 5.")
    return {"junit": junit, "platform": "1." + junit[2:], "jacoco": jacoco}


def preparar_entrada(
    destino: Path,
    modelo: dict[str, Any],
    fuente: str,
    codigo: str,
) -> str:
    """Crea una entrada propia para el sandbox; no modifica el proyecto original."""
    if destino.exists():
        raise ValueError("La entrada Gradle debe ser una carpeta nueva.")
    ruta_fuente = PurePosixPath(fuente)
    if (
        ruta_fuente.is_absolute()
        or ".." in ruta_fuente.parts
        or "\\" in fuente
        or ":" in fuente
        or ruta_fuente.as_posix() != fuente
        or not fuente.endswith(".java")
    ):
        raise GradleNoAdmitido("seleccion_invalida", "Ruta de fuente Java inválida.")
    modulos = [
        p
        for p in modelo["proyectos"]
        if p["java"]
        and any(fuente.startswith(carpeta + "/") for carpeta in p["fuentes"])
    ]
    if len(modulos) != 1:
        raise GradleNoAdmitido(
            "seleccion_invalida", "La fuente no pertenece a un módulo Java único."
        )
    ruta, clase = _identidad_prueba(codigo)
    destino.mkdir(parents=True)
    archivo = destino / "generated" / ruta
    archivo.parent.mkdir(parents=True, exist_ok=True)
    archivo.write_text(codigo, encoding="utf-8")
    from qagent.sandbox.gradle_modelo import script_validado

    (destino / "ejecucion.gradle").write_bytes(script_validado("ejecucion.gradle"))
    seleccion = {"proyecto": modulos[0]["ruta"], "clase": clase, **herramientas()}
    (destino / "seleccion.json").write_text(json.dumps(seleccion), encoding="utf-8")
    return modulos[0]["ruta"]


def comando(
    proyecto: str, fase: str = "qagentTest", *, offline: bool = True
) -> list[str]:
    """Argumentos sin interpolación shell; wrapper del usuario nunca invocado."""
    if not re.fullmatch(r":|(?::[A-Za-z0-9_.-]+)+", proyecto):
        raise ValueError("Identidad de módulo inválida.")
    if fase not in {"qagentResolve", "qagentCompile", "qagentTest"}:
        raise ValueError("Etapa Gradle inválida.")
    if not offline and fase != "qagentResolve":
        raise ValueError("Solo la resolución de dependencias admite red.")
    return [
        "gradle",
        *(["--offline"] if offline else []),
        "--no-daemon",
        "--no-configuration-cache",
        "--no-build-cache",
        "--console=plain",
        "-Dorg.gradle.java.installations.auto-download=false",
        "--project-dir",
        "/work/proyecto",
        "--init-script",
        "/work/tests/ejecucion.gradle",
        proyecto.rstrip(":") + ":" + fase,
    ]
