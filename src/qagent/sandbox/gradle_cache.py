"""Imagen persistente de dependencias Gradle, identificada por inputs e imagen base."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path

from docker.errors import ImageNotFound

from qagent.recursos import recursos_actuales
from qagent.sandbox.ejecucion import copiar_proyecto
from qagent.sandbox.gradle import GradleNoAdmitido, inspeccionar
from qagent.sandbox.gradle_modelo import obtener_modelo
from qagent.sandbox.gradle_preparacion import (
    _limpiar_salidas,
    ejecutar_preparado,
    limpiar_copia,
    preparar_entorno,
)
from qagent.sandbox.limpieza import registrar_uso
from qagent.sandbox.modelos import IMAGEN_JAVA, LimitesSandbox

POLITICA = "gradle-dependencias-v1"


def huella(copia: Path, imagen: str, limites: LimitesSandbox) -> str:
    """Todos los inputs de la copia: un script Gradle puede leer cualquier fuente."""
    digest = hashlib.sha256(
        json.dumps([POLITICA, imagen, asdict(limites)], sort_keys=True).encode()
    )
    herramientas = [
        *Path(__file__).parent.glob("gradle*.py"),
        *Path(__file__).with_name("java").glob("*.gradle"),
        *Path(__file__).parents[1].joinpath("lenguajes").glob("java_gradle*.py"),
        Path(__file__).with_name("java") / "calentamiento/pom.xml",
    ]
    for prefijo, archivos, raiz in (
        ("proyecto", sorted(copia.rglob("*")), copia),
        ("herramienta", sorted(herramientas), Path(__file__).parents[1]),
    ):
        for archivo in archivos:
            if archivo.is_symlink() or getattr(archivo, "is_junction", lambda: False)():
                raise GradleNoAdmitido(
                    "entrada_enlazada",
                    "La preparación Gradle no admite entradas enlazadas.",
                )
            nombre = (prefijo + "/" + archivo.relative_to(raiz).as_posix()).encode()
            digest.update(len(nombre).to_bytes(8, "big") + nombre)
            digest.update(b"D" if archivo.is_dir() else b"F")
            if archivo.is_file():
                digest.update(archivo.stat().st_size.to_bytes(8, "big"))
                with archivo.open("rb") as entrada:
                    while bloque := entrada.read(1_048_576):
                        digest.update(bloque)
    return digest.hexdigest()


def preparar_imagen_gradle(
    raiz: Path, cliente, limites: LimitesSandbox, avanzar=None
) -> str:
    """Publica únicamente tras resolver y comprobar la caché sin red."""
    from qagent.sandbox.imagen import _construir

    inspeccionar(raiz)
    base_id = cliente.images.get(IMAGEN_JAVA).id
    registro = recursos_actuales()
    cancelado = registro.cancelado if registro else lambda: False
    with tempfile.TemporaryDirectory(prefix="qagent-gradle-imagen-") as temporal:
        base = Path(temporal).resolve()
        copia = copiar_proyecto(raiz, base / "proyecto")
        limpiar_copia(copia)
        modelo = obtener_modelo(
            copia, limites=limites, cliente=cliente, cancelado=cancelado, imagen=base_id
        )
        _limpiar_salidas(copia, modelo)
        clave = huella(copia, base_id, limites)
        etiqueta = "qagent-sandbox:java-gradle-" + clave
        try:
            imagen = cliente.images.get(etiqueta)
            if imagen.labels.get("qagent.gradle.huella") == clave:
                registrar_uso(etiqueta)
                return imagen.id
        except ImageNotFound:
            pass
        if cancelado():
            raise GradleNoAdmitido("cancelado", "Preparación Gradle cancelada.")
        candidatos = [p for p in modelo["proyectos"] if p["java"]]
        if not candidatos:
            raise GradleNoAdmitido(
                "sin_java", "El modelo Gradle no contiene módulos Java."
            )
        fuente = candidatos[0]["fuentes"][0] + "/QAgentPreparacion.java"
        codigo = "class QAgentPreparacionTest {}"
        if avanzar:
            avanzar("Preparando dependencias Gradle en Docker")
        with preparar_entorno(
            copia, fuente, codigo, limites=limites, cliente=cliente, cancelado=cancelado
        ) as entorno:
            if entorno.imagen != base_id:
                raise GradleNoAdmitido(
                    "imagen_cambiada", "Cambió la imagen Java durante la preparación."
                )
            comprobacion = ejecutar_preparado(
                entorno,
                fase="qagentResolve",
                limites=limites,
                cliente=cliente,
                cancelado=cancelado,
            )
            if (
                comprobacion.exit_code
                or comprobacion.timed_out
                or comprobacion.oom_killed
                or comprobacion.cancelado
            ):
                raise GradleNoAdmitido(
                    "cache_incompleta",
                    "La caché Gradle no superó la comprobación offline.",
                )
            contexto = base / "imagen"
            contexto.mkdir()
            for archivo in entorno.cache.rglob("*"):
                if (
                    archivo.is_symlink()
                    or getattr(archivo, "is_junction", lambda: False)()
                ):
                    raise GradleNoAdmitido(
                        "cache_enlazada", "La caché Gradle contiene enlaces."
                    )
            shutil.copytree(entorno.cache, contexto / "caches")
            (contexto / "Dockerfile").write_text(
                f"FROM {base_id}\nCOPY caches/ /opt/qagent/gradle-cache/caches/\nUSER sandbox\n",
                encoding="utf-8",
            )
            if cancelado():
                raise GradleNoAdmitido("cancelado", "Preparación Gradle cancelada.")
            _construir(
                cliente,
                contexto,
                etiqueta,
                "No se pudo guardar la caché Gradle",
                avanzar,
                labels={"qagent.gradle.huella": clave},
            )
        imagen_id = cliente.images.get(etiqueta).id
        registrar_uso(etiqueta)
        return imagen_id
