"""Inspección inicial de Gradle sin evaluar scripts ni ejecutar procesos (#310).

Identifica descriptores raíz y valida la declaración del wrapper contra la receta.
No resuelve módulos, plugins o toolchains: eso requiere el modelo dentro de Docker.
Una inspección correcta no afirma que el proyecto compile ni habilita su ejecución.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

RECETA = Path(__file__).with_name("Dockerfile.java")
MAX_DESCRIPTOR = 1_048_576
MAX_WRAPPER = 16_384
_WRAPPER = "gradle/wrapper/gradle-wrapper.properties"


class GradleNoAdmitido(ValueError):
    """Diagnóstico estático sin contenidos o credenciales de los descriptores."""

    def __init__(self, motivo: str, mensaje: str) -> None:
        self.motivo = motivo
        super().__init__(mensaje)


@dataclass(frozen=True)
class InspeccionGradle:
    """Metadatos preliminares; los módulos efectivos no se adivinan en el host."""

    build: str | None
    settings: str | None
    version: str
    sha256: str
    wrapper: str | None
    requiere_modelo_docker: bool = True


def _raiz(ruta: Path) -> Path:
    raiz = ruta.resolve()
    if not raiz.is_dir():
        raise GradleNoAdmitido(
            "ruta_invalida", "La raíz no es una carpeta de proyecto."
        )
    return raiz


def _archivo(raiz: Path, relativa: str, limite: int) -> bytes | None:
    """Lee un descriptor acotado; rechaza enlaces antes de seguirlos o abrirlos."""
    ruta = raiz / relativa
    try:
        for parte in (ruta, *ruta.parents):
            if parte == raiz:
                break
            if parte.is_symlink() or getattr(parte, "is_junction", lambda: False)():
                raise GradleNoAdmitido(
                    "ruta_enlazada",
                    "Un descriptor usa un enlace o junction no admitido.",
                )
        if not ruta.resolve().is_relative_to(raiz):
            raise GradleNoAdmitido("ruta_externa", "El descriptor sale del proyecto.")
        if not ruta.exists():
            return None
        if not ruta.is_file():
            raise GradleNoAdmitido(
                "descriptor_invalido", "Se esperaba un archivo de configuración."
            )
        with ruta.open("rb") as entrada:
            contenido = entrada.read(limite + 1)
        if len(contenido) > limite:
            raise GradleNoAdmitido(
                "descriptor_excesivo", "Un descriptor supera el límite de inspección."
            )
        return contenido
    except OSError:
        raise GradleNoAdmitido(
            "lectura_fallida", "No se pudo leer un descriptor del proyecto."
        ) from None


def seleccionar_gestor(ruta: Path) -> str | None:
    """Conserva prioridad Maven; detecta Gradle incluso en una raíz agregadora."""
    raiz = _raiz(ruta)
    if _archivo(raiz, "pom.xml", MAX_DESCRIPTOR) is not None:
        return "maven"
    for nombre in (
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
    ):
        if _archivo(raiz, nombre, MAX_DESCRIPTOR) is not None:
            return "gradle"
    return None


def comprobar_preparacion(raiz: Path) -> dict[str, object]:
    """Admisión estática; el modelo y la compilación se comprueban en Docker."""
    try:
        dato = inspeccionar(raiz)
        return {
            "compatible": True,
            "gestor": "gradle",
            "mensaje": (
                f"Estructura Gradle reconocida: Gradle {dato.version}; JDK 25. "
                "Docker comprobará módulos, configuración, dependencias y compilación antes de usar IA. "
                "Se admiten unitarias JUnit 5; Spring, PIT y arquitectura Gradle aún no están disponibles."
            ),
            "capacidades": {
                "endpoints": False,
                "mutacion": False,
                "arquitectura": False,
            },
        }
    except (OSError, ValueError) as error:
        return {"compatible": False, "gestor": "gradle", "mensaje": str(error)}


def _descriptor(raiz: Path, base: str) -> str | None:
    encontrados = [
        nombre
        for nombre in (base, base + ".kts")
        if _archivo(raiz, nombre, MAX_DESCRIPTOR) is not None
    ]
    if len(encontrados) > 1:
        raise GradleNoAdmitido(
            "dsl_ambiguo", "Hay dos DSL para el mismo descriptor Gradle raíz."
        )
    return encontrados[0] if encontrados else None


def herramientas_gradle() -> tuple[str, str]:
    """Lee versión y checksum de la receta empaquetada, sin duplicarlos en código."""
    receta = RECETA.read_text(encoding="utf-8")
    versiones = re.findall(
        r"^ARG GRADLE_VERSION=(\d+\.\d+\.\d+)\s*$", receta, re.MULTILINE
    )
    hashes = re.findall(
        r"^ARG GRADLE_SHA256=([a-fA-F0-9]{64})\s*$", receta, re.MULTILINE
    )
    if len(versiones) != 1 or len(hashes) != 1:
        raise GradleNoAdmitido(
            "receta_invalida", "La receta no declara versión y SHA-256 Gradle únicos."
        )
    return versiones[0], hashes[0].lower()


def _desescapar(texto: str) -> str:
    """Escapes de java.util.Properties, sin interpretar código ni interpolaciones."""
    salida = []
    i = 0
    while i < len(texto):
        caracter = texto[i]
        i += 1
        if caracter == "\\":
            if i == len(texto):
                raise GradleNoAdmitido(
                    "wrapper_invalido", "Escape incompleto en wrapper."
                )
            caracter = texto[i]
            i += 1
            if caracter == "u":
                digitos = texto[i : i + 4]
                if not re.fullmatch(r"[a-fA-F0-9]{4}", digitos):
                    raise GradleNoAdmitido(
                        "wrapper_invalido", "Escape Unicode inválido en wrapper."
                    )
                caracter = chr(int(digitos, 16))
                i += 4
            else:
                caracter = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}.get(
                    caracter, caracter
                )
        salida.append(caracter)
    return "".join(salida)


def _propiedades(contenido: bytes) -> dict[str, str]:
    """Lee propiedades Java, rechazando claves duplicadas incluso con escapes."""
    resultado = {}
    pendiente = ""
    continuacion = False
    # Properties.load(InputStream) usa ISO-8859-1 y escapes Unicode.
    for linea in re.split(r"\r\n|\r|\n", contenido.decode("iso-8859-1")):
        linea = linea.lstrip(" \t\f")
        if not continuacion and (not linea or linea.startswith(("#", "!"))):
            continue
        completa = pendiente + linea
        barras = len(completa) - len(completa.rstrip("\\"))
        if barras % 2:
            pendiente = completa[:-1]
            continuacion = True
            continue
        pendiente = ""
        continuacion = False
        entrada = re.fullmatch(
            r"((?:\\.|[^\\ \t\f:=])+)[ \t\f]*(?:[=:][ \t\f]*)?(.*)", completa
        )
        if entrada is None:
            raise GradleNoAdmitido(
                "wrapper_invalido", "Propiedad wrapper no verificable."
            )
        clave, valor = (_desescapar(v) for v in entrada.groups())
        if clave in resultado:
            raise GradleNoAdmitido(
                "wrapper_ambiguo", "El wrapper repite una propiedad."
            )
        resultado[clave] = valor
    if continuacion:
        raise GradleNoAdmitido(
            "wrapper_invalido", "Continuación incompleta en wrapper."
        )
    return resultado


def _validar_wrapper(contenido: bytes, version: str, sha256: str) -> None:
    propiedades = _propiedades(contenido)
    urls = {
        f"https://{host}/distributions/gradle-{version}-bin.zip"
        for host in ("services.gradle.org", "downloads.gradle.org")
    }
    if propiedades.get("distributionUrl") not in urls:
        raise GradleNoAdmitido(
            "wrapper_incompatible",
            f"El wrapper debe declarar la distribución oficial bin de Gradle {version}; "
            "no se cambia su versión ni se aceptan URLs personalizadas.",
        )
    checksum = propiedades.get("distributionSha256Sum")
    if checksum is not None and checksum.lower() != sha256:
        raise GradleNoAdmitido(
            "checksum_incompatible", "El SHA-256 del wrapper no coincide con la receta."
        )


def inspeccionar(ruta: Path) -> InspeccionGradle:
    """Valida metadatos raíz; NO declara compatibilidad ni ejecuta el wrapper."""
    raiz = _raiz(ruta)
    if seleccionar_gestor(raiz) != "gradle":
        raise GradleNoAdmitido(
            "gestor_incorrecto",
            "Se requiere un proyecto Gradle sin POM raíz prioritario.",
        )
    build = _descriptor(raiz, "build.gradle")
    settings = _descriptor(raiz, "settings.gradle")
    version, sha256 = herramientas_gradle()
    contenido = _archivo(raiz, _WRAPPER, MAX_WRAPPER)
    if contenido is not None:
        _validar_wrapper(contenido, version, sha256)
    elif any(
        _archivo(raiz, nombre, MAX_DESCRIPTOR) is not None
        for nombre in ("gradlew", "gradlew.bat", "gradle/wrapper/gradle-wrapper.jar")
    ):
        raise GradleNoAdmitido(
            "wrapper_incompleto",
            "Hay archivos wrapper sin una declaración verificable.",
        )
    return InspeccionGradle(
        build, settings, version, sha256, _WRAPPER if contenido is not None else None
    )
