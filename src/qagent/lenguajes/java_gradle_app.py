"""Entrada del ejecutor Gradle al puerto de sandbox usado por la aplicación."""

from __future__ import annotations

import json
import tempfile
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from qagent.lenguajes.base import ResultadoConstruccion
from qagent.lenguajes.java_ejecucion import _identidad_prueba
from qagent.lenguajes.java_gradle import herramientas
from qagent.sandbox.gradle import inspeccionar
from qagent.sandbox.maven import separar_fuente
from qagent.sandbox.modelos import ErrorPreparacionSandbox, LimitesSandbox

ENTRADA = ".qagent-gradle-run"
HOME = ".qagent-gradle-home"


def preparar_copia(copia: Path, pruebas: Path, modulo: str, fase="qagentTest") -> None:
    """Escribe solo en la copia; Gradle resuelve el módulo por directorio real."""
    try:
        inspeccionar(copia)
        directorio, _ = separar_fuente(modulo)
        if fase not in {"qagentTest", "qagentCompile"}:
            raise ValueError("Fase Gradle inválida")
        for nombre in (ENTRADA, HOME):
            if (copia / nombre).exists() or (copia / nombre).is_symlink():
                raise ValueError("Existe una ruta reservada del ejecutor Gradle")
        fuente = copia / modulo
        if not fuente.is_file() or not fuente.resolve().is_relative_to(copia.resolve()):
            raise ValueError("La fuente seleccionada no existe dentro de la copia")
        archivos = sorted(pruebas.rglob("*.java")) if fase == "qagentTest" else []
        if fase == "qagentTest" and len(archivos) != 1:
            raise ValueError("Se requiere exactamente una prueba Java generada")
        codigo = (
            archivos[0].read_text(encoding="utf-8")
            if archivos
            else "class QAgentPreparacionTest {}"
        )
        ruta, clase = _identidad_prueba(codigo)
        entrada = copia / ENTRADA
        # Ninguna clase ni informe del proyecto se reutiliza como resultado nuevo.
        from qagent.sandbox.gradle_preparacion import limpiar_copia

        limpiar_copia(copia)
        archivo = entrada / "generated" / ruta
        archivo.parent.mkdir(parents=True)
        archivo.write_text(codigo, encoding="utf-8")
        from qagent.sandbox.gradle_modelo import script_validado

        (entrada / "ejecucion.gradle").write_bytes(script_validado("ejecucion.gradle"))
        (entrada / "ejecutar.sh").write_text(
            comando_app()[2], encoding="utf-8", newline="\n"
        )
        (entrada / "seleccion.json").write_text(
            json.dumps(
                {
                    "directorio": directorio or ".",
                    "fase": fase,
                    "clase": clase,
                    **herramientas(),
                }
            ),
            encoding="utf-8",
        )
    except (OSError, ValueError) as error:
        raise ErrorPreparacionSandbox(str(error)) from error


def comando_app() -> list[str]:
    """Restablece una caché privada desde la imagen; todas las tareas sin red."""
    return [
        "sh",
        "-c",
        """set -eu
cd /work/proyecto
test -d /opt/qagent/gradle-cache/caches
test ! -e .qagent-gradle-home
mkdir .qagent-gradle-home
cp -R /opt/qagent/gradle-cache/caches .qagent-gradle-home/caches
export GRADLE_USER_HOME=/work/proyecto/.qagent-gradle-home
echo QAGENT_JAVA_ETAPA=proyecto
set +e
gradle --offline --no-daemon --no-build-cache --no-configuration-cache --console=plain \\
 -Dorg.gradle.java.installations.auto-download=false \\
 -Dqagent.inputs=/work/proyecto/.qagent-gradle-run \\
 --init-script /work/proyecto/.qagent-gradle-run/ejecucion.gradle :qagentRun
estado=$?
if test -f /out/jacoco.xml; then echo QAGENT_JAVA_ETAPA=ejecucion; fi
exit "$estado"
""",
    ]


def comprobar_construccion(
    raiz: Path,
    imagen: str,
    modulos: list[str],
    limites: LimitesSandbox,
    cancelado: Callable[[], bool] | None = None,
    *,
    cliente: Any = None,
) -> ResultadoConstruccion:
    """Compila solo producción seleccionada, antes de Planner/Generator y sin red."""
    from qagent.lenguajes.java_construccion import clasificar_construccion
    from qagent.sandbox.cliente import obtener_cliente
    from qagent.sandbox.ejecucion import copiar_proyecto, ejecutar_en_sandbox
    from qagent.storage.diagnostico_entorno import sanear_diagnostico

    inicio = time.monotonic()
    try:
        if not modulos:
            raise ValueError("No hay fuentes Java seleccionadas.")
        if cancelado and cancelado():
            return ResultadoConstruccion(
                "cancelado",
                "cancelado",
                "Construcción Gradle cancelada antes de usar IA.",
            )
        cliente = cliente or obtener_cliente()
        imagen_id = cliente.images.get(imagen).id
        with tempfile.TemporaryDirectory(
            prefix="qagent-gradle-construccion-"
        ) as temporal:
            base = Path(temporal)
            copia = copiar_proyecto(raiz, base / "proyecto")
            pruebas = base / "tests"
            pruebas.mkdir()
            seleccionados: dict[str, str] = {}
            for modulo in sorted(set(modulos)):
                seleccionados.setdefault(separar_fuente(modulo)[0], modulo)
            for modulo in seleccionados.values():
                if cancelado and cancelado():
                    return ResultadoConstruccion(
                        "cancelado",
                        "cancelado",
                        "Construcción Gradle cancelada antes de usar IA.",
                    )
                salida = ejecutar_en_sandbox(
                    imagen_id,
                    comando_app(),
                    copia,
                    pruebas,
                    limites,
                    cliente=cliente,
                    cancelado=cancelado,
                    preparar=partial(
                        preparar_copia, modulo=modulo, fase="qagentCompile"
                    ),
                )
                resultado = clasificar_construccion(salida)
                resultado.imagen_id = imagen_id
                resultado.comando = comando_app()
                resultado.duracion_s = round(time.monotonic() - inicio, 3)
                if not resultado.aprobado:
                    return resultado
            return resultado
    except Exception as error:  # noqa: BLE001 — bloquea IA ante cualquier fallo técnico
        return ResultadoConstruccion(
            "fallido",
            "configuracion",
            "No se pudo comprobar Gradle; no se llamó a la IA.",
            sanear_diagnostico(str(error)),
            duracion_s=round(time.monotonic() - inicio, 3),
        )
