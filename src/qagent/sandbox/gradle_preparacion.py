"""Preparación Gradle aislada con red; ejecución posterior exclusivamente offline."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docker.types import Mount

from qagent.lenguajes.java_gradle import comando, preparar_entrada
from qagent.recursos import recursos_actuales
from qagent.sandbox import espacio
from qagent.sandbox.cliente import obtener_cliente
from qagent.sandbox.ejecucion import (
    _eliminar,
    _esperar_cancelable,
    _leer_logs,
    ajustar_cpus_a_docker,
    copiar_proyecto,
    ejecutar_en_sandbox,
)
from qagent.sandbox.gradle import GradleNoAdmitido
from qagent.sandbox.gradle_modelo import obtener_modelo
from qagent.sandbox.modelos import ETIQUETA_CONTENEDOR, IMAGEN_JAVA, LimitesSandbox
from qagent.storage.diagnostico_entorno import sanear_diagnostico


@dataclass(frozen=True)
class EntornoGradle:
    """Inputs de una preparación temporal; no comparte clases compiladas ni informes."""

    proyecto: Path
    entrada: Path
    cache: Path
    modulo: str
    modelo: dict[str, Any]
    imagen: str


def limpiar_copia(copia: Path) -> None:
    """Elimina salidas convencionales de una copia; nunca sigue enlaces/junctions."""
    import os

    for carpeta, dirs, archivos in os.walk(copia, followlinks=False):
        for nombre in [*dirs, *archivos]:
            ruta = Path(carpeta) / nombre
            if ruta.is_symlink() or getattr(ruta, "is_junction", lambda: False)():
                raise GradleNoAdmitido(
                    "entrada_enlazada", "Gradle no admite entradas enlazadas."
                )
        for nombre in ("build", ".gradle"):
            if nombre not in dirs:
                continue
            ruta = (Path(carpeta) / nombre).resolve()
            if not ruta.is_relative_to(copia.resolve()):
                raise GradleNoAdmitido("salida_externa", "Salida fuera de la copia.")
            shutil.rmtree(ruta)
            dirs.remove(nombre)


def _limpiar_salidas(copia: Path, modelo: dict[str, Any]) -> None:
    """Solo retira salidas convencionales dentro de la copia desechable."""
    for proyecto in modelo["proyectos"]:
        for nombre in ("build", ".gradle"):
            ruta = copia / proyecto["directorio"] / nombre
            if not ruta.resolve().is_relative_to(copia.resolve()) or ruta.is_symlink():
                raise GradleNoAdmitido(
                    "salida_externa", "Salida de construcción enlazada o externa."
                )
            if ruta.exists():
                if not ruta.is_dir():
                    raise GradleNoAdmitido(
                        "salida_invalida", "Se esperaba una carpeta de construcción."
                    )
                shutil.rmtree(ruta)


@contextmanager
def preparar_entorno(
    raiz: Path,
    fuente: str,
    codigo: str,
    *,
    limites: LimitesSandbox,
    cliente=None,
    cancelado: Callable[[], bool] | None = None,
) -> Iterator[EntornoGradle]:
    """Resuelve estrictamente con red en un contenedor no privilegiado y acotado."""
    cliente = cliente or obtener_cliente()
    registro = recursos_actuales()
    detener = cancelado or (
        registro.cancelado if registro is not None else lambda: False
    )
    if detener():
        raise GradleNoAdmitido("cancelado", "Preparación Gradle cancelada.")
    espacio.verificar_espacio_libre()
    imagen = cliente.images.get(IMAGEN_JAVA).id
    with tempfile.TemporaryDirectory(prefix="qagent-gradle-") as temporal:
        base = Path(temporal).resolve()
        original = copiar_proyecto(raiz, base / "original")
        limpiar_copia(original)
        modelo = obtener_modelo(
            original, limites=limites, cliente=cliente, cancelado=detener, imagen=imagen
        )
        _limpiar_salidas(original, modelo)
        entrada = base / "entrada"
        modulo = preparar_entrada(entrada, modelo, fuente, codigo)
        copia = copiar_proyecto(original, base / "resolucion")
        salida = base / "salida"
        salida.mkdir()
        salida.chmod(0o777)
        contenedor = None
        try:
            efectivos = ajustar_cpus_a_docker(limites, cliente)
            contenedor = cliente.containers.run(
                imagen,
                comando(modulo, "qagentResolve", offline=False),
                detach=True,
                user="1000:1000",
                working_dir="/work/proyecto",
                environment={"HOME": "/tmp", "GRADLE_USER_HOME": "/out/cache"},
                mounts=[
                    Mount("/work/proyecto", str(copia), type="bind"),
                    Mount("/work/tests", str(entrada), type="bind", read_only=True),
                    Mount("/out", str(salida), type="bind"),
                ],
                network_mode="bridge",
                nano_cpus=int(efectivos.cpus * 1_000_000_000),
                mem_limit=efectivos.memoria,
                memswap_limit=efectivos.memoria,
                pids_limit=128,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                read_only=True,
                tmpfs={"/tmp": "rw,size=64m"},
                labels=ETIQUETA_CONTENEDOR,
            )
            if registro is not None:
                registro.anotar_contenedor(contenedor)
            estado, timeout, cancelada = _esperar_cancelable(
                contenedor, efectivos.timeout_s, detener
            )
            contenedor.reload()
            if (
                estado
                or timeout
                or cancelada
                or contenedor.attrs.get("State", {}).get("OOMKilled")
            ):
                log = sanear_diagnostico(
                    _leer_logs(contenedor, True)[-8192:]
                    + _leer_logs(contenedor, False)[-8192:]
                )
                raise GradleNoAdmitido(
                    "dependencias_incompletas",
                    "No se completó la preparación Gradle.\n" + log,
                )
        finally:
            if contenedor is not None:
                _eliminar(contenedor)
        cache = salida / "cache" / "caches"
        if (
            not cache.is_dir()
            or cache.is_symlink()
            or not cache.resolve().is_relative_to(base)
        ):
            raise GradleNoAdmitido(
                "cache_ausente", "Gradle no produjo su caché de dependencias."
            )
        # No se conservan daemon, logs, configuración global ni fuentes compiladas.
        yield EntornoGradle(original, entrada, cache, modulo, modelo, imagen)


def ejecutar_preparado(
    entorno: EntornoGradle,
    *,
    limites: LimitesSandbox,
    cliente=None,
    fase: str = "qagentTest",
    al_terminar=None,
    cancelado=None,
):
    """Copia privada de caché y producción nueva en cada ejecución sin red."""

    def preparar(copia, _tests):
        destino = copia / ".qagent-gradle-home"
        if destino.exists() or destino.is_symlink():
            raise GradleNoAdmitido(
                "ruta_reservada", "Existe una ruta Gradle reservada."
            )
        for archivo in entorno.cache.rglob("*"):
            if archivo.is_symlink() or getattr(archivo, "is_junction", lambda: False)():
                raise GradleNoAdmitido("cache_invalida", "La caché contiene enlaces.")
        shutil.copytree(entorno.cache, destino / "caches")

    return ejecutar_en_sandbox(
        entorno.imagen,
        comando(entorno.modulo, fase),
        entorno.proyecto,
        entorno.entrada,
        limites,
        entorno={"GRADLE_USER_HOME": "/work/proyecto/.qagent-gradle-home"},
        cliente=cliente,
        preparar=preparar,
        al_terminar=al_terminar,
        cancelado=cancelado,
    )
