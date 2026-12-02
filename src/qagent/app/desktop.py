"""Módulo principal de la aplicación de escritorio con pywebview."""

import logging
import sys
import threading
from pathlib import Path
from typing import Any

import webview

from qagent.almacenamiento import AlmacenProyecto, BloqueoCorrida, recientes
from qagent.app import bitacora
from qagent.app.monitor_eventos import a_evento_bitacora, a_fila_monitor
from qagent.proyectos import proyecto_local
from qagent.storage.registro import (
    PERFIL_REGRESION_PROFUNDA,
    PERFILES_REGRESION,
    nombre_perfil,
)

# Interfaz web (HTML/CSS/JS), separada del backend e instalada con el paquete: qagent/frontend/
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"


class DesktopAPI:
    """Puente de comunicación entre la interfaz JS y el backend Python."""

    def __init__(self) -> None:
        self._window: webview.Window | None = None
        self._corrida: threading.Thread | None = None  # corrida real en curso
        self._cancelar_corrida = threading.Event()
        # #275 (ADR-016): la corrida espera aquí a que la persona revise los contratos
        # inferidos; `responder_revision_inferidos` la despierta.
        self._revision_evento: threading.Event | None = None
        self._revision_aceptados: set[str] = set()

    def set_window(self, window: webview.Window) -> None:
        """Asigna la instancia de la ventana activa."""
        self._window = window

    def select_folder(self) -> str | None:
        """Abre el diálogo nativo del sistema operativo para seleccionar una carpeta.

        Returns:
            str | None: Ruta absoluta de la carpeta seleccionada, o None si se canceló.
        """
        if not self._window:
            return None

        # webview.FOLDER_DIALOG abre el selector de carpetas nativo (Windows/Linux/Mac)
        result = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        if result and len(result) > 0:
            folder_path = result[0]
            bitacora.registro.info("Carpeta seleccionada: %s", folder_path)
            return folder_path
        return None

    def destino_clonado(self, url: str) -> dict:
        """Valida la URL y propone la carpeta destino del clonado (HU-02).

        Returns:
            dict: ``{"ok": bool, "destino": str, "formato": str}``.
        """
        from qagent.proyectos import clonador

        if not clonador.validar_url(url):
            return {"ok": False, "destino": "", "formato": clonador.FORMATO_URL}
        destino = str(clonador.destino_por_defecto(url))
        return {"ok": True, "destino": destino, "formato": clonador.FORMATO_URL}

    def clonar_repositorio(
        self, url: str, rama: str, destino: str, superficial: bool = True
    ) -> dict:
        """Inicia ``git clone`` en un hilo para no bloquear la interfaz (HU-02).

        El avance llega a la interfaz con eventos ``clonado_avance`` y el final con
        ``clonado_fin`` (el resultado de ``clonador.clonar``).

        Returns:
            dict: ``{"iniciado": True}``.
        """
        import threading
        from dataclasses import asdict

        from qagent.proyectos import clonador

        def avanzar(porcentaje: int | None, linea: str) -> None:
            self.emit_event(
                "clonado_avance", {"porcentaje": porcentaje, "linea": linea}
            )

        def trabajo() -> None:
            resultado = clonador.clonar(
                url, rama, destino, superficial, al_avanzar=avanzar
            )
            if resultado.ok and any(Path(resultado.destino).iterdir()):
                import shutil

                inspeccion = proyecto_local.inspeccionar_carpeta(resultado.destino)
                if not inspeccion["ok"]:
                    shutil.rmtree(resultado.destino, ignore_errors=True)
                    self.emit_event(
                        "clonado_fin",
                        {
                            "ok": False,
                            "destino": resultado.destino,
                            "tipo_error": "incompatibilidad_lenguaje",
                            "error": inspeccion["error"],
                        },
                    )
                    return
            datos = asdict(resultado)
            if resultado.ok:
                nombre = Path(resultado.destino).name or clonador.nombre_repositorio(
                    url
                )
                try:
                    recientes.registrar(nombre, "git", resultado.destino, url=url)
                except OSError as exc:
                    bitacora.registro.warning(
                        "El repositorio se clonó, pero no se pudo registrar en recientes: %s",
                        exc,
                    )
                    datos["advertencia"] = (
                        "El repositorio se clonó correctamente, pero no se pudo guardar "
                        "en Proyectos recientes."
                    )
                _preparar_almacen(resultado.destino)
            self.emit_event("clonado_fin", datos)

        threading.Thread(target=trabajo, name="clonado-git", daemon=True).start()
        return {"iniciado": True}

    def inspeccionar_carpeta(
        self, ruta: str, subcarpetas: list[str] | None = None
    ) -> dict:
        """Valida la carpeta y cuenta las fuentes del adaptador elegido (HU-01).

        Returns:
            dict: lenguaje, cantidad de fuentes, ruta, rama, metadatos de exploración y motivo si no se puede abrir.
        """
        return proyecto_local.inspeccionar_carpeta(ruta, subcarpetas=subcarpetas)

    def abrir_proyecto(self, ruta: str, subcarpetas: list[str] | None = None) -> dict:
        """Revalida la carpeta y, si tiene fuentes soportadas, registra el proyecto.

        Una carpeta sin fuentes analizables nunca se registra.

        Returns:
            dict: El resultado de ``inspeccionar_carpeta``; si no se pudo
            guardar en recientes, ``ok`` es False con el motivo en ``error``.
        """
        proyecto = proyecto_local.inspeccionar_carpeta(ruta, subcarpetas=subcarpetas)
        if not proyecto["ok"]:
            return proyecto
        try:
            recientes.registrar(proyecto["nombre"], "local", proyecto["ruta"])
        except OSError:
            return {
                **proyecto,
                "ok": False,
                "error": "No se pudo guardar el proyecto en Proyectos recientes "
                f"({recientes.ruta_por_defecto()}).",
            }
        _preparar_almacen(proyecto["ruta"])
        almacen = AlmacenProyecto(proyecto["ruta"])
        tiene_pruebas = almacen.tiene_pruebas_aprobadas()
        # #139: solo cuentan las corridas con resultados (no las interrumpidas).
        tiene_corridas = _corridas_al_abrir(almacen)
        return {
            **proyecto,
            "tiene_pruebas": tiene_pruebas,
            "tiene_corridas": tiene_corridas,
            "ya_cargo_prueba": tiene_corridas or tiene_pruebas,
        }

    def listar_recientes(self) -> list[dict]:
        """Hasta 10 proyectos recientes para la Bienvenida (HU-03)."""
        return recientes.listar()

    def abrir_reciente(self, ruta: str) -> dict:
        """Reabre un proyecto reciente y devuelve los datos para la Vista previa (HU-03).

        Returns:
            dict: Lo mismo que ``inspeccionar_carpeta`` más ``origen`` y ``url``; si la
            carpeta ya no existe, ``ok`` es False y ``motivo`` es ``"no_encontrada"``.
        """
        try:
            abierto = recientes.abrir(ruta)
        except OSError:
            return {
                "ok": False,
                "motivo": "error",
                "error": "No se pudo actualizar Proyectos recientes.",
            }
        if not abierto["ok"]:
            return abierto
        reciente = abierto["proyecto"]
        proyecto = proyecto_local.inspeccionar_carpeta(reciente["ruta"])
        tiene_pruebas = False
        tiene_corridas = False
        if proyecto["ok"]:
            _preparar_almacen(proyecto["ruta"])
            almacen = AlmacenProyecto(proyecto["ruta"])
            tiene_pruebas = almacen.tiene_pruebas_aprobadas()
            # #139: solo cuentan las corridas con resultados (no las interrumpidas ni
            # la fecha de recientes, que se anota aunque la corrida no deje resultados).
            tiene_corridas = _corridas_al_abrir(almacen)
        return {
            **proyecto,
            "origen": reciente["origen"],
            "url": reciente["url"],
            "ultima_corrida": reciente.get("ultima_corrida"),
            "tiene_pruebas": tiene_pruebas,
            "tiene_corridas": tiene_corridas,
            "ya_cargo_prueba": tiene_corridas or tiene_pruebas,
        }

    def quitar_reciente(self, ruta: str) -> bool:
        """Quita un proyecto de la lista de recientes sin borrar su carpeta (HU-03)."""
        try:
            return recientes.quitar(ruta)
        except OSError:
            return False

    def obtener_vista_previa(
        self, ruta: str, subcarpetas: list[str] | None = None
    ) -> dict:
        """Obtiene la vista previa del proyecto analizado por AST (HU-04).

        Devuelve los módulos priorizados (primero los que tienen más funciones
        con ramas), los errores de sintaxis, el resumen de métricas e
        inconsistencias según el JSON de EN-02 y el estado de la exploración.
        """
        from qagent.proyectos import vista_previa

        return vista_previa.generar_vista_previa(ruta, subcarpetas=subcarpetas)

    def analizar_proyecto(
        self, ruta: str, subcarpetas: list[str] | None = None
    ) -> dict:
        """Alias de obtener_vista_previa para la interfaz JavaScript (HU-04)."""
        return self.obtener_vista_previa(ruta, subcarpetas=subcarpetas)

    def continuar_exploracion(self, ruta: str, subcarpetas: list[str]) -> dict:
        """Continúa la exploración del proyecto para las carpetas o módulos seleccionados."""
        return self.obtener_vista_previa(ruta, subcarpetas=subcarpetas)

    def obtener_seleccion_objetivos(self, ruta: str) -> dict:
        """Recupera la selección de Explorar guardada para este proyecto."""
        from qagent.proyectos.preferencias import cargar_seleccion_objetivos

        return {"ok": True, "seleccion": cargar_seleccion_objetivos(ruta)}

    def guardar_seleccion_objetivos(self, ruta: str, seleccion: dict) -> dict:
        """Persiste la selección de Explorar dentro del almacén del proyecto."""
        from qagent.proyectos.preferencias import guardar_seleccion_objetivos

        try:
            guardar_seleccion_objetivos(ruta, seleccion)
        except (OSError, TypeError, ValueError) as exc:
            bitacora.registro.warning(
                "No se pudo guardar la selección de objetivos en '%s': %s", ruta, exc
            )
            return {"ok": False, "error": str(exc)}
        return {"ok": True}

    def verificar_entorno(self) -> dict:
        """Verifica config.toml, claves de .env, Docker y Git (EN-06).

        Se vuelve a leer todo en cada llamada, así que el usuario puede corregir el
        `.env` y pulsar Reintentar sin reiniciar la aplicación. Nunca devuelve claves.

        Returns:
            dict: `listo`, `mensaje`, `problemas` y `comprobaciones` (ver
            `qagent.config.verificar_entorno`).
        """
        from qagent.config import carga as config_carga
        from qagent.config import verificar_entorno

        self._refrescar_estado_local()  # #251: IA simulada y claves del .env al día
        return verificar_entorno(
            config_carga.RUTA_CONFIG,
            config_carga.RUTA_ENV,
            ruta_local=config_carga.RUTA_CONFIG_LOCAL,
        )

    def listar_proveedores(self) -> list[dict]:
        """Proveedores y modelos del catálogo para el formulario «Agregar API» (HU-30)."""
        from qagent.config.roles import listar_proveedores

        return listar_proveedores()

    def obtener_version(self) -> str:
        """Versión instalada de QAgent (la de `qagent --version`), para la interfaz."""
        from qagent import __version__

        return __version__

    def obtener_roles(self) -> list[dict]:
        """Proveedor, modelo y clave enmascarada de cada agente (HU-30).

        Incluye al Recomendador (#244), que es opcional: sin su clave se usan las reglas.
        """
        from qagent.config import carga as config_carga
        from qagent.config.roles import leer_roles

        return leer_roles(
            config_carga.RUTA_CONFIG,
            config_carga.RUTA_ENV,
            config_carga.RUTA_CONFIG_LOCAL,
            con_opcionales=True,
        )

    def guardar_api_rol(
        self, agente: str, proveedor: str, modelo: str, clave: str | None = None
    ) -> dict:
        """Prueba la conexión y, si responde, guarda la API del agente (HU-30).

        La clave va solo a `.env`, en la variable propia del agente; el
        `config.local.toml` del usuario (`~/.qagent/`) recibe proveedor y modelo. El proveedor puede repetirse entre agentes, la clave
        no. Si la prueba falla no se guarda nada. La respuesta nunca incluye la clave.

        Returns:
            dict: ``{"ok", "mensaje", "detalle"?, "roles"}``.
        """
        from qagent.config import carga as config_carga
        from qagent.config.roles import configurar_rol

        resultado = configurar_rol(
            agente,
            proveedor,
            modelo,
            clave,
            ruta_config=config_carga.RUTA_CONFIG,
            ruta_env=config_carga.RUTA_ENV,
            ruta_local=config_carga.RUTA_CONFIG_LOCAL,
        )
        if resultado["ok"]:
            if clave:
                _ocultar_claves_en_bitacora()
            bitacora.registro.info(
                "API del %s guardada: %s / %s", agente, proveedor, modelo
            )
            if resultado.get("aviso"):
                bitacora.registro.warning("  %s", resultado["aviso"])
        else:
            bitacora.registro.warning(
                "API del %s no guardada (%s / %s): %s",
                agente,
                proveedor,
                modelo,
                resultado["mensaje"],
            )
        return {**resultado, "roles": self.obtener_roles()}

    def eliminar_api_rol(self, agente: str) -> dict:
        """Deja al agente «Sin configurar» en esta computadora y quita su clave (HU-30).

        Returns:
            dict: ``{"ok", "mensaje", "roles"}``.
        """
        from qagent.config import carga as config_carga
        from qagent.config.roles import eliminar_rol

        resultado = eliminar_rol(
            agente,
            ruta_config=config_carga.RUTA_CONFIG,
            ruta_env=config_carga.RUTA_ENV,
            ruta_local=config_carga.RUTA_CONFIG_LOCAL,
        )
        if resultado["ok"]:
            bitacora.registro.info("API del %s eliminada: sin configurar.", agente)
        return {**resultado, "roles": self.obtener_roles()}

    def obtener_limites(self) -> dict:
        """Límites de verificación vigentes para la pantalla Configuración.

        Returns:
            dict: ver `qagent.config.limites.leer_limites`.
        """
        from qagent.config.limites import leer_limites

        return leer_limites()

    def guardar_limites(self, max_intentos: int, max_tokens: int | None = None) -> dict:
        """Guarda los intentos y el presupuesto de tokens en el `config.local.toml`.

        El tiempo máximo por prueba no se guarda: `[sandbox]` lo define solo el equipo.

        Returns:
            dict: ``{"ok", "mensaje", "limites"}``.
        """
        from qagent.config.limites import (
            guardar_limites as config_guardar_limites,
        )
        from qagent.config.limites import (
            leer_limites,
        )

        resultado = config_guardar_limites(
            max_intentos=max_intentos, max_tokens=max_tokens
        )
        if resultado["ok"]:
            bitacora.registro.info(
                "Límites actualizados: intentos=%s, tokens=%s", max_intentos, max_tokens
            )
        return {**resultado, "limites": leer_limites()}

    def obtener_espacio_disco(self) -> dict:
        """Cuánto ocupa QAgent en Docker y cuánto espacio libre queda (Configuración, #267).

        Returns:
            dict: ver `qagent.sandbox.uso_disco.medir_uso`.
        """
        from qagent.sandbox.uso_disco import medir_uso

        return medir_uso()

    def liberar_espacio(self, incluir_cache: bool = False) -> dict:
        """Borra lo que QAgent puede reconstruir en Docker (botón «Liberar espacio», #267).

        Conserva las imágenes base y no corre mientras haya una corrida en curso (su imagen
        no se puede borrar). La caché de compilación de Docker, que es de todos los
        `docker build` y no solo de QAgent, solo se poda con `incluir_cache`, que la interfaz
        pide tras avisarlo en la confirmación.

        Returns:
            dict: ver `qagent.sandbox.uso_disco.liberar_espacio`, más `uso` (la medición
            nueva) y `en_curso` si se rechazó por la corrida.
        """
        from qagent.sandbox.uso_disco import liberar_espacio, medir_uso

        if self._corrida is not None and self._corrida.is_alive():
            return {
                "ok": False,
                "en_curso": True,
                "mensaje": (
                    "Hay una corrida en curso y está usando el entorno aislado: "
                    "espera a que termine para liberar espacio."
                ),
            }
        if not _LIBERANDO_ESPACIO.acquire(blocking=False):
            return {"ok": False, "mensaje": "Ya se está liberando espacio."}
        try:
            resultado = liberar_espacio(incluir_cache=bool(incluir_cache))
            if resultado["ok"]:
                bitacora.registro.info("Sandbox: %s", resultado["mensaje"])
            return {**resultado, "uso": medir_uso()}
        finally:
            _LIBERANDO_ESPACIO.release()

    def detener_corrida(self) -> dict:
        """Detiene de forma controlada la corrida en curso."""
        if self._corrida is not None and self._corrida.is_alive():
            self._cancelar_corrida.set()
            bitacora.registro.info("Solicitud de detención de corrida recibida.")
            return {"ok": True, "mensaje": "Deteniendo corrida de forma controlada..."}
        return {"ok": False, "mensaje": "No hay una corrida en ejecución."}

    def _revisar_inferidos(self, propuestas: list[dict[str, Any]]) -> set[str]:
        """Espera a que la persona revise los contratos inferidos (#275, ADR-016).

        Envía el evento ``revision_inferidos`` y bloquea el hilo de la corrida hasta que
        llegue ``responder_revision_inferidos`` o se detenga la corrida (en ese caso no
        se acepta nada).
        """
        self._revision_aceptados = set()
        evento = threading.Event()
        self._revision_evento = evento
        self.emit_event("revision_inferidos", {"propuestas": propuestas})
        while not evento.wait(0.5):
            if self._cancelar_corrida.is_set():
                self._revision_evento = None
                return set()
        self._revision_evento = None
        return set(self._revision_aceptados)

    def responder_revision_inferidos(self, aceptados: list[str]) -> dict:
        """Recibe de la interfaz los objetivos cuyo contrato inferido se acepta."""
        evento = self._revision_evento
        if evento is None or evento.is_set():
            return {
                "ok": False,
                "mensaje": "No hay una revisión de contratos pendiente.",
            }
        self._revision_aceptados = {str(n) for n in aceptados or []}
        evento.set()
        return {"ok": True}

    def obtener_tema(self) -> dict:
        """Tema visual vigente (oscuro o claro) para la interfaz de escritorio."""
        from qagent.config.apariencia import leer_tema

        return {"ok": True, "tema": leer_tema()}

    def guardar_tema(self, tema: str) -> dict:
        """Guarda la preferencia de tema (oscuro o claro) en `config.local.toml`."""
        from qagent.config.apariencia import guardar_tema

        resultado = guardar_tema(tema)
        if resultado["ok"]:
            bitacora.registro.info("Tema de la interfaz: %s", tema)
        return resultado

    def obtener_ejecucion(self, ruta: str, run_id: str | None = None) -> dict:
        """Datos de la vista Ejecución de una corrida (HU-18).

        Todo sale de `.qagent/runs/<run_id>/results.json` (por defecto, la corrida más
        reciente con resultados): indicadores comparados con las metas, filtros por
        estado y pruebas agrupadas por módulo.

        Returns:
            dict: ``{"ok": True, ...}`` con lo que arma `vista_ejecucion()`, o
            ``{"ok": False, "motivo": str}`` si no hay resultados que mostrar.
        """
        from qagent.storage.vista_comparacion import cargar_vista_comparacion
        from qagent.storage.vista_ejecucion import (
            ResultadosNoDisponibles,
            leer_results,
            vista_ejecucion,
        )

        try:
            results = leer_results(ruta, run_id)
            comparacion = cargar_vista_comparacion(
                ruta, results["run_id"], results.get("perfil")
            )
            from qagent.storage.vista_planificacion import leer_planificacion

            planificacion = leer_planificacion(ruta, results["run_id"])
            return {"ok": True, **vista_ejecucion(results, comparacion, planificacion)}
        except ResultadosNoDisponibles as error:
            return {"ok": False, "motivo": str(error)}

    def obtener_reporte(self, ruta: str, run_id: str | None = None) -> dict:
        """Datos del Reporte de auditoría de una corrida (HU-21).

        Las cifras y los controles salen de `results.json`; el contrato, el test y la
        traza de cada función, de `detalle.json` (misma carpeta de la corrida).

        Returns:
            dict: ``{"ok": True, ...}`` con lo que arma `vista_reporte()`, o
            ``{"ok": False, "motivo": str}`` si no hay resultados que mostrar.
        """
        from qagent.storage.vista_comparacion import cargar_vista_comparacion
        from qagent.storage.vista_ejecucion import (
            ResultadosNoDisponibles,
            leer_results,
        )
        from qagent.storage.vista_reporte import (
            leer_detalle,
            leer_explicaciones,
            vista_reporte,
        )

        try:
            results = leer_results(ruta, run_id)
        except ResultadosNoDisponibles as error:
            return {"ok": False, "motivo": str(error)}
        detalle = leer_detalle(ruta, results["run_id"])
        explicaciones = leer_explicaciones(ruta, results)
        comparacion = cargar_vista_comparacion(
            ruta, results["run_id"], results.get("perfil")
        )
        return {
            "ok": True,
            **vista_reporte(results, detalle, explicaciones, comparacion),
        }

    def carpeta_corrida(self, ruta: str, run_id: str | None = None) -> str:
        """Devuelve la carpeta por defecto `<proyecto>/.qagent/runs/<run_id>/` para exportar."""
        from qagent.storage.corrida_demo import CORRIDA_DEMO_ID
        from qagent.storage.exportar_informe import carpeta_por_defecto

        raiz = _resolver_ruta_proyecto(ruta, run_id)
        carpeta = carpeta_por_defecto(raiz, run_id or CORRIDA_DEMO_ID)
        return str(carpeta) + "\\"

    def abrir_carpeta_corrida(self, ruta: str, run_id: str | None = None) -> dict:
        """Abre la carpeta `.qagent/runs/<run_id>/` en el explorador de archivos."""
        from qagent.storage.corrida_demo import CORRIDA_DEMO_ID, asegurar_corrida_demo
        from qagent.storage.exportar_informe import carpeta_por_defecto

        raiz = _resolver_ruta_proyecto(ruta, run_id)
        id_efectivo = run_id or CORRIDA_DEMO_ID
        try:
            if id_efectivo == CORRIDA_DEMO_ID:
                carpeta = asegurar_corrida_demo(raiz, id_efectivo)
            else:
                carpeta = carpeta_por_defecto(raiz, id_efectivo)
                carpeta.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            return {"ok": False, "motivo": str(error)}

        if self._window is not None:
            _mostrar_en_explorador(carpeta, seleccionar_archivo=False)
        return {"ok": True, "carpeta": str(carpeta)}

    def exportar_informe(
        self,
        ruta: str,
        run_id: str | None = None,
        formato: str = "pdf",
        opciones: dict | None = None,
        carpeta_destino: str | None = None,
    ) -> dict:
        """Exporta el informe de la corrida como evidencia en PDF, Markdown o JSON (HU-22).

        Por defecto se guarda en `<proyecto>/.qagent/runs/<run_id>/` como
        `informe_<run_id>.pdf` o `.md`, o `results_<run_id>.json`; si se indica
        `carpeta_destino`, se escribe en esa carpeta.

        Returns:
            dict: ``{"ok": True, "run_id", "formato", "nombre", "ruta", "carpeta",
            "opciones"}``, o ``{"ok": False, "motivo": str}`` si no se pudo exportar.
        """
        from qagent.storage.exportar_informe import FormatoInvalido, exportar_informe
        from qagent.storage.vista_ejecucion import ResultadosNoDisponibles

        raiz = _resolver_ruta_proyecto(ruta, run_id)
        try:
            resultado = exportar_informe(
                raiz,
                run_id=run_id,
                formato=formato,
                opciones=opciones,
                carpeta_destino=carpeta_destino,
            )
        except (ResultadosNoDisponibles, FormatoInvalido, OSError) as error:
            return {"ok": False, "motivo": str(error)}

        if self._window is not None and resultado.get("ok"):
            _mostrar_en_explorador(Path(resultado["ruta"]), seleccionar_archivo=True)
        return resultado

    def obtener_historial(self, ruta: str) -> dict:
        """Corridas y specs persistidas del proyecto para la pantalla Historial."""
        from qagent.almacenamiento.historial import construir_historial

        return {"ok": True, **construir_historial(ruta)}

    def obtener_resultado_arquitectura(self, ruta: str, run_id: str) -> dict:
        """Lee una corrida arquitectónica sin confundirla con `results.json`."""
        from qagent.arquitectura.ejecucion import leer_resultado_arquitectura

        try:
            return {"ok": True, **leer_resultado_arquitectura(ruta, run_id)}
        except (OSError, TypeError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def obtener_reglas_arquitectura(self, ruta: str) -> dict:
        """Reglas vigentes: la universal y las declaradas en `.qagent`."""
        try:
            return {
                "ok": True,
                **AlmacenProyecto(ruta).leer_reglas_arquitectura(),
            }
        except (OSError, TypeError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def guardar_reglas_arquitectura(self, ruta: str, documento: dict) -> dict:
        """Valida y persiste reglas declaradas; nunca acepta comandos ejecutables."""
        try:
            guardado = AlmacenProyecto(ruta).guardar_reglas_arquitectura(documento)
            return {"ok": True, **guardado}
        except (OSError, TypeError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def verificar_arquitectura(self, ruta: str) -> dict:
        """Ejecuta la comprobación determinista en Docker y devuelve su Run ID."""
        from qagent.arquitectura.ejecucion import verificar_arquitectura
        from qagent.config import cargar_configuracion
        from qagent.lenguajes import REGISTRO

        try:
            lenguaje = REGISTRO.lenguaje_principal(ruta)
            carga = cargar_configuracion()
            limites = carga.config.limites_sandbox(lenguaje) if carga.config else None
            return {"ok": True, **verificar_arquitectura(ruta, limites=limites)}
        except (OSError, TypeError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def exportar_informe_arquitectura(
        self, ruta: str, run_id: str, formato: str = "pdf", destino: str | None = None
    ) -> dict:
        """Exporta una corrida arquitectónica como JSON, MD, HTML o PDF."""
        from qagent.arquitectura.informe import exportar

        try:
            return exportar(ruta, run_id, formato, destino)
        except (OSError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def detectar_e2e(self, ruta: str) -> dict:
        """Presenta las rutas antes de que la persona decida ejecutar Playwright."""
        from qagent.e2e.deteccion import detectar_plan_e2e

        try:
            return {"ok": True, **detectar_plan_e2e(ruta)}
        except (OSError, TypeError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def ejecutar_e2e(self, ruta: str) -> dict:
        """Ejecuta voluntariamente el humo E2E determinista, nunca al abrir el proyecto."""
        from qagent.e2e.ejecucion import ejecutar_humo_e2e

        try:
            return {"ok": True, **ejecutar_humo_e2e(ruta)}
        except (OSError, TypeError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def obtener_resultado_e2e(self, ruta: str, run_id: str) -> dict:
        """Lee una corrida E2E separada de los resultados de agentes."""
        from qagent.e2e.ejecucion import leer_resultado_e2e

        try:
            return {"ok": True, **leer_resultado_e2e(ruta, run_id)}
        except (OSError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def exportar_informe_e2e(
        self, ruta: str, run_id: str, formato: str = "html", destino: str | None = None
    ) -> dict:
        """Exporta un resultado E2E con sus referencias de evidencia."""
        from qagent.e2e.informe import exportar

        try:
            return exportar(ruta, run_id, formato, destino)
        except (OSError, ValueError) as error:
            return {"ok": False, "motivo": str(error)}

    def tiene_pruebas_aprobadas(self, ruta: str) -> bool:
        """Habilita Regresion solo si hay pruebas aprobadas persistidas."""
        return AlmacenProyecto(ruta).tiene_pruebas_aprobadas()

    def pruebas_repetibles(self, ruta: str) -> list[dict[str, str]]:
        """Funciones y endpoints con prueba guardada que hoy se puede repetir (#70)."""
        from qagent.orchestrator.regresion import objetivos_repetibles

        try:
            return objetivos_repetibles(ruta)
        except OSError as error:
            bitacora.registro.warning("No se leyeron las pruebas guardadas: %s", error)
            return []

    def verificar_correccion(self, ruta: str, run_origen_id: str) -> dict:
        """Inicia desde Historial una verificación determinista de la corrida elegida."""
        from qagent.almacenamiento import ErrorAlmacen
        from qagent.config import carga as config_carga
        from qagent.config import verificar_entorno
        from qagent.orchestrator.verificacion_correccion import (
            inspeccionar_verificacion,
        )
        from qagent.sandbox import DockerNoDisponible, verificar_docker

        if self._corrida is not None and self._corrida.is_alive():
            return {
                "status": "en_curso",
                "mensaje": "Ya hay una corrida en curso: espera a que termine.",
            }
        try:
            inspeccion = inspeccionar_verificacion(ruta, run_origen_id)
        except (OSError, ErrorAlmacen, ValueError) as error:
            return {"status": "no_verificable", "mensaje": str(error)}

        if inspeccion["ejecutables"]:
            try:
                verificar_docker()
            except DockerNoDisponible as error:
                return {"status": "docker_no_disponible", "mensaje": str(error)}

        entorno = verificar_entorno(
            config_carga.RUTA_CONFIG,
            config_carga.RUTA_ENV,
            simulado=True,
            ruta_local=config_carga.RUTA_CONFIG_LOCAL,
        )
        if not entorno["listo"]:
            return {
                "status": "blocked",
                "motivo": entorno["mensaje"],
                "problemas": entorno["problemas"],
            }

        self._cancelar_corrida.clear()
        run_id = _registrar_run(ruta, usa_docker=bool(inspeccion["ejecutables"]))
        if run_id is None:
            return {
                "status": "blocked",
                "motivo": "No se pudo registrar la corrida de verificación.",
            }
        bloqueo = _tomar_bloqueo(ruta, run_id)
        self._corrida = threading.Thread(
            target=self._correr_verificacion_y_liberar,
            args=(ruta, run_origen_id, run_id, bloqueo),
            name="qagent-verificar-correccion",
            daemon=True,
        )
        self._corrida.start()
        self.emit_event(
            "log",
            {
                "message": (
                    f"Verificación de corrección iniciada desde {run_origen_id}; "
                    "se reutilizan las pruebas originales y no se usa IA"
                )
            },
        )
        return {
            "status": "started",
            "folder": ruta,
            "run_origen_id": run_origen_id,
            "run_id": run_id,
            "modo": "real",
            **inspeccion,
        }

    def _correr_verificacion_y_liberar(
        self,
        ruta: str,
        run_origen_id: str,
        run_id: str,
        bloqueo: BloqueoCorrida | None,
    ) -> None:
        """Ejecuta la verificación en segundo plano y libera su bloqueo."""
        try:
            from qagent.config import carga as config_carga
            from qagent.config import cargar_configuracion
            from qagent.orchestrator.corrida import ResumenCorrida
            from qagent.orchestrator.verificacion_correccion import (
                ejecutar_verificacion_correccion,
            )

            carga = cargar_configuracion(
                simulado=True, ruta_local=config_carga.RUTA_CONFIG_LOCAL
            )
            if carga.config is None:
                resumen = ResumenCorrida(
                    run_id,
                    "fallo_controlado",
                    "config.toml no es válido: " + "; ".join(carga.avisos),
                    0,
                )
            else:
                resumen = ejecutar_verificacion_correccion(
                    ruta,
                    run_origen_id,
                    carga.config,
                    al_evento=self._reenviar_evento,
                    run_id=run_id,
                    cancelado=self._cancelar_corrida.is_set,
                )
            try:
                recientes.registrar_corrida(ruta)
            except OSError as error:
                bitacora.registro.warning(
                    "No se pudo registrar la última corrida en recientes: %s", error
                )
            datos = resumen.a_dict()
            datos["run_origen_id"] = run_origen_id
            self.emit_event("corrida_fin", datos)
        finally:
            if bloqueo is not None:
                bloqueo.liberar()
            _limpiar_sandbox_tras_corrida()

    def descargar_specs_zip(self, ruta: str, modulo: str | None = None) -> dict:
        """Crea un ZIP y abre el diálogo nativo para elegir dónde guardarlo."""
        from qagent.almacenamiento import ErrorAlmacen

        try:
            nombre, contenido = AlmacenProyecto(ruta).crear_zip_specs(modulo)
        except ErrorAlmacen as error:
            return {"ok": False, "motivo": str(error)}
        return self._guardar_zip(nombre, contenido)

    def descargar_pruebas_zip(self, ruta: str) -> dict:
        """Crea un ZIP con las pruebas guardadas y abre el diálogo para guardarlo."""
        from qagent.almacenamiento import ErrorAlmacen

        try:
            nombre, contenido = AlmacenProyecto(ruta).crear_zip_pruebas()
        except ErrorAlmacen as error:
            return {"ok": False, "motivo": str(error)}
        return self._guardar_zip(nombre, contenido)

    def _guardar_zip(self, nombre: str, contenido: bytes) -> dict:
        """Pide dónde guardar un ZIP con el diálogo nativo y lo escribe."""
        if self._window is None:
            return {"ok": False, "motivo": "La ventana de QAgent no está disponible."}

        seleccion = self._window.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename=nombre,
            file_types=("Archivos ZIP (*.zip)",),
        )
        if not seleccion:
            return {"ok": False, "cancelado": True}

        destino = Path(seleccion[0])
        if destino.suffix.lower() != ".zip":
            destino = destino.with_suffix(".zip")
        try:
            destino.write_bytes(contenido)
        except OSError as error:
            return {"ok": False, "motivo": f"No se pudo guardar el ZIP: {error}"}
        return {
            "ok": True,
            "nombre": destino.name,
            "ruta": str(destino),
        }

    def start_run(
        self,
        folder_path: str,
        profile: str = "deep",
        seleccion: list[dict[str, Any]] | None = None,
        inferir: bool | None = None,
        revisar_inferidos: bool = False,
    ) -> dict:
        """Inicia la corrida del sistema sobre el proyecto seleccionado.

        ``inferir`` (#275, ADR-016) decide si se infiere el contrato de las funciones
        sin docstring (None usa ``[inferencia] activa``); con ``revisar_inferidos`` la
        corrida se detiene a que la persona acepte o descarte cada contrato inferido
        (evento ``revision_inferidos`` y ``responder_revision_inferidos``).

        Primero verifica que Docker responde (HU-13) y luego que el entorno completo
        esté listo: config.toml, claves de .env, Docker y Git (EN-06). Con la IA
        simulada (QAGENT_FAKE_LLM=1, en el sistema o en el .env) Docker es opcional.

        Si todo está listo, la corrida real (análisis → Planner → Generator → Reviewer
        en Docker → log.json/results.json) corre en un hilo y envía a la interfaz los
        eventos `corrida_evento` (una fila del Monitor) y, al terminar, `corrida_fin`
        (resumen). Con la IA simulada y sin Docker listo no hay dónde ejecutar las
        pruebas: la corrida queda en modo demostración y la pantalla usa sus datos de
        ejemplo.

        Returns:
            dict: ``{"status": "started", ..., "run_id", "modo"}`` con ``modo`` igual
            a ``"real"`` o ``"demostracion"`` (``run_id`` es None si el proyecto no
            tiene ``.qagent/``); si Docker no está disponible,
            ``{"status": "docker_no_disponible", "mensaje": str}``; si falta otra cosa
            del entorno, ``{"status": "blocked", "motivo": str, "problemas": list}``;
            si ya hay una corrida en curso, ``{"status": "en_curso", "mensaje": str}``.
            Una selección que no coincida con el AST devuelve
            ``{"status": "seleccion_invalida", "mensaje": str}``. Un proyecto de un
            lenguaje que aún no se soporta devuelve
            ``{"status": "lenguaje_no_soportado", "mensaje": str}`` (#168).
        """
        from qagent.config import modo_simulado
        from qagent.lenguajes import LenguajeNoSoportado, adaptador_del_proyecto
        from qagent.proyectos.seleccion import filtrar_modulos
        from qagent.sandbox import DockerNoDisponible, verificar_docker

        try:
            adaptador = adaptador_del_proyecto(folder_path)
        except LenguajeNoSoportado as exc:
            return {"status": "lenguaje_no_soportado", "mensaje": str(exc)}
        except OSError as exc:
            if seleccion is not None:
                return {"status": "seleccion_invalida", "mensaje": str(exc)}
            adaptador = None  # la corrida informa que la carpeta no existe
        if seleccion is not None and adaptador is not None:
            try:
                filtrar_modulos(adaptador.analizar(folder_path)["modulos"], seleccion)
            except (OSError, ValueError) as exc:
                return {"status": "seleccion_invalida", "mensaje": str(exc)}

        if profile == PERFIL_REGRESION_PROFUNDA:
            from qagent.orchestrator.regresion import funciones_criticas_repetibles

            if not funciones_criticas_repetibles(folder_path, seleccion):
                return {
                    "status": "perfil_no_disponible",
                    "mensaje": (
                        "La regresión profunda requiere al menos una función crítica "
                        "seleccionada con una prueba guardada válida."
                    ),
                }

        simulado = modo_simulado()
        es_regresion = profile in PERFILES_REGRESION  # reg y reg_deep (#70): sin IA
        if es_regresion or not simulado:
            try:
                verificar_docker()
            except DockerNoDisponible as exc:
                bitacora.registro.warning("Corrida no iniciada: %s", exc)
                return {"status": "docker_no_disponible", "mensaje": str(exc)}

        if es_regresion:
            from qagent.config import carga as config_carga
            from qagent.config import verificar_entorno

            entorno = verificar_entorno(
                config_carga.RUTA_CONFIG,
                config_carga.RUTA_ENV,
                simulado=True,
                ruta_local=config_carga.RUTA_CONFIG_LOCAL,
            )
        else:
            entorno = self.verificar_entorno()
        if not entorno["listo"]:
            bitacora.registro.warning("Corrida no iniciada: %s", entorno["mensaje"])
            return {
                "status": "blocked",
                "motivo": entorno["mensaje"],
                "problemas": entorno["problemas"],
            }

        if self._corrida is not None and self._corrida.is_alive():
            return {
                "status": "en_curso",
                "mensaje": "Ya hay una corrida en curso: espera a que termine.",
            }

        modo = (
            "real"
            if es_regresion or not simulado or self._sandbox_listo()
            else "demostracion"
        )
        bitacora.registro.info(
            "Corrida iniciada en '%s' con perfil '%s' (%s)",
            folder_path,
            profile,
            "IA simulada" if simulado else "IA real",
        )
        if modo == "demostracion":
            bitacora.registro.info(
                "Docker no está listo: la pantalla muestra la demostración y no se "
                "ejecuta el pipeline."
            )
        self._cancelar_corrida.clear()
        run_id = _registrar_run(folder_path, usa_docker=modo == "real")
        # Emite un evento hacia la interfaz JS, con el nombre del perfil para personas (#133)
        self.emit_event(
            "log", {"message": f"Corrida iniciada: {nombre_perfil(profile)}"}
        )
        if modo == "real":
            # Solo viajan las opciones de #275 que la persona cambió.
            extra: dict[str, Any] = {}
            if inferir is not None:
                extra["inferir"] = inferir
            if revisar_inferidos:
                extra["revisar_inferidos"] = True
            self._lanzar_corrida(
                folder_path, profile, run_id, simulado, seleccion, **extra
            )
        return {
            "status": "started",
            "folder": folder_path,
            "profile": profile,
            "run_id": run_id,
            "modo": modo,
        }

    def _sandbox_listo(self) -> bool:
        """True si Docker responde y la imagen base existe (se pueden ejecutar pruebas)."""
        try:
            from qagent.sandbox.estado import estado_docker
        except ImportError:
            return False
        return estado_docker()["estado"] == "ok"

    def _lanzar_corrida(
        self,
        ruta: str,
        perfil: str,
        run_id: str | None,
        simulado: bool,
        seleccion: list[dict[str, Any]] | None,
        *,
        inferir: bool | None = None,
        revisar_inferidos: bool = False,
    ) -> None:
        """Ejecuta la corrida en un hilo para no congelar la ventana.

        #139: antes toma el bloqueo de la corrida, que dice a otras ventanas (y a la
        próxima apertura del proyecto) que sigue viva; si la app se cierra, el sistema
        lo libera solo. El hilo lo suelta al terminar.
        """
        bloqueo = _tomar_bloqueo(ruta, run_id)
        self._corrida = threading.Thread(
            target=self._correr_y_liberar,
            args=(ruta, perfil, run_id, simulado, seleccion, bloqueo),
            kwargs={
                clave: valor
                for clave, valor in (
                    ("inferir", inferir),
                    ("revisar_inferidos", revisar_inferidos),
                )
                if valor is not None and valor is not False
            },
            name="qagent-corrida",
            daemon=True,
        )
        self._corrida.start()

    def _correr_y_liberar(
        self,
        ruta: str,
        perfil: str,
        run_id: str | None,
        simulado: bool,
        seleccion: list[dict[str, Any]] | None,
        bloqueo: BloqueoCorrida | None,
        *,
        inferir: bool | None = None,
        revisar_inferidos: bool = False,
    ) -> None:
        """Corre la corrida y suelta su bloqueo al terminar, pase lo que pase (#139)."""
        try:
            if inferir is None and not revisar_inferidos:
                self._correr(ruta, perfil, run_id, simulado, seleccion)
            else:
                self._correr(
                    ruta,
                    perfil,
                    run_id,
                    simulado,
                    seleccion,
                    inferir=inferir,
                    revisar_inferidos=revisar_inferidos,
                )
        finally:
            if bloqueo is not None:
                bloqueo.liberar()
            _limpiar_sandbox_tras_corrida()

    def _correr(
        self,
        ruta: str,
        perfil: str,
        run_id: str | None,
        simulado: bool,
        seleccion: list[dict[str, Any]] | None = None,
        *,
        inferir: bool | None = None,
        revisar_inferidos: bool = False,
    ) -> None:
        """Cuerpo del hilo: lee la configuración, corre el pipeline y avisa el final."""
        from qagent.config import carga as config_carga
        from qagent.config import cargar_configuracion
        from qagent.orchestrator.corrida import ResumenCorrida, ejecutar_corrida

        carga = cargar_configuracion(
            simulado=simulado, ruta_local=config_carga.RUTA_CONFIG_LOCAL
        )
        if carga.config is None:
            resumen = ResumenCorrida(
                run_id=run_id,
                estado="fallo_controlado",
                motivo="config.toml no es válido: " + "; ".join(carga.avisos),
                total_funciones=0,
            )
        else:
            import inspect

            opciones_corrida: dict[str, Any] = {
                "simulado": simulado,
                "al_evento": self._reenviar_evento,
                "run_id": run_id,
            }
            try:
                sig = inspect.signature(ejecutar_corrida)
                if "cancelado" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                ):
                    opciones_corrida["cancelado"] = self._cancelar_corrida.is_set
            except (ValueError, TypeError):
                opciones_corrida["cancelado"] = self._cancelar_corrida.is_set

            if seleccion is not None:
                opciones_corrida["seleccion"] = seleccion
            if inferir is not None:
                opciones_corrida["inferir"] = inferir
            if revisar_inferidos:
                opciones_corrida["revisor_inferidos"] = self._revisar_inferidos
            resumen = ejecutar_corrida(
                ruta,
                perfil,
                carga.config,
                carga.claves,
                **opciones_corrida,
            )
        nivel = logging.INFO if resumen.estado == "fin" else logging.WARNING
        bitacora.registro.log(
            nivel,
            "Corrida %s terminada (%s): %d aceptadas, %d bugs, %d estancadas, "
            "%d tokens, US$ %.4f%s",
            resumen.run_id or "sin registro",
            resumen.estado,
            resumen.aceptadas,
            resumen.bugs_detectados,
            resumen.estancadas,
            resumen.tokens,
            resumen.costo_usd,
            f" · {resumen.motivo}" if resumen.motivo else "",
        )
        if ruta:
            try:
                recientes.registrar_corrida(ruta)
            except OSError as exc:
                bitacora.registro.warning(
                    "No se pudo registrar la última corrida en recientes: %s", exc
                )
        self.emit_event("corrida_fin", resumen.a_dict())

    def _reenviar_evento(self, evento: dict) -> None:
        """Un evento del orquestador -> fila del Monitor y línea de la consola."""
        fila = a_fila_monitor(evento)
        if fila is None:
            return
        bitacora.registrar_evento(a_evento_bitacora(fila))
        self.emit_event("corrida_evento", fila)

    def estado_sandbox(self) -> dict:
        """Devuelve el estado del sandbox Docker para el indicador de la barra lateral.

        Returns:
            dict: `{"estado": "ok" | "sin_imagen" | "no_iniciado" | "no_instalado",
            "mensaje": str, "simulado": bool}`. `simulado` indica que la IA es simulada
            (QAGENT_FAKE_LLM=1): ahí no se ejecuta nada en el sandbox y Docker es
            opcional, así que la interfaz no debe presentar su ausencia como un fallo.
        """
        from qagent.config import modo_simulado

        try:
            from qagent.sandbox.estado import estado_docker
        except ImportError:
            estado = {
                "estado": "no_instalado",
                "mensaje": "Falta el SDK de Docker para Python: pip install -r requirements.txt",
            }
        else:
            estado = estado_docker()
        # La interfaz consulta esto cada 15 s y al volver a la ventana (#251).
        self._refrescar_estado_local(
            docker_responde=estado.get("estado") in DOCKER_RESPONDE
        )
        return {**estado, "simulado": modo_simulado()}

    def _corrida_en_curso(self) -> bool:
        """True si hay una corrida real ejecutándose en su hilo."""
        return self._corrida is not None and self._corrida.is_alive()

    def _refrescar_estado_local(self, docker_responde: bool = False) -> None:
        """Pone al día lo que el programa leyó una sola vez al abrir (#251).

        - `QAGENT_FAKE_LLM` del `.env` (caso 6), salvo durante una corrida.
        - Las claves que oculta la bitácora, si el `.env` cambió (caso 10).
        - La limpieza del sandbox que no pudo hacerse al abrir porque Docker no
          respondía (caso 11), solo si ahora responde y no hay una corrida.

        Solo actúa con la app abierta (`main` activa el seguimiento): las pruebas no
        tocan el entorno del proceso ni el Docker real.
        """
        if not SEGUIMIENTO.activo:
            return
        from qagent.config import carga as config_carga
        from qagent.config import refrescar_simulacion_desde_env

        corrida = self._corrida_en_curso()
        if not corrida:
            refrescar_simulacion_desde_env(config_carga.RUTA_ENV)
        _refrescar_claves_si_cambio()
        if docker_responde and not corrida:
            _reintentar_limpieza()

    def registrar_evento(self, evento: dict) -> None:
        """Imprime en la consola de Python un paso de la corrida, con hora.

        La pantalla lo llama con cada evento del Monitor, de modo que la corrida se pueda
        seguir desde la terminal donde se abrió la aplicación. Nunca muestra claves.

        Args:
            evento: `{"tipo", "agente", "archivo", "funcion", "mensaje", "progreso"}`
                (todos opcionales; ver `qagent.app.bitacora.registrar_evento`).
        """
        bitacora.registrar_evento(evento)

    def emit_event(self, event_type: str, data: dict) -> None:
        """Envía un evento desde Python hacia la interfaz JavaScript.

        Args:
            event_type: Nombre del evento ('log', 'progress', etc.).
            data: Carga útil con la información del evento.
        """
        if self._window:
            # Invoca la función receptora definida en el window de JavaScript
            import json

            payload = json.dumps({"type": event_type, "data": data})
            self._window.evaluate_js(
                f"window.onQAgentEvent && window.onQAgentEvent({payload});"
            )


def _resolver_ruta_proyecto(ruta: str, run_id: str | None = None) -> Path:
    """Devuelve la carpeta real del proyecto; en modo demo, `~/.qagent/demo/` si la ruta no existe."""
    from qagent.storage.corrida_demo import CORRIDA_DEMO_ID

    candidata = Path(ruta) if ruta else Path()
    try:
        if ruta and candidata.is_dir():
            return candidata
    except OSError:
        pass
    if run_id == CORRIDA_DEMO_ID or not ruta:
        from qagent.usuario import carpeta_usuario

        # Nunca la carpeta del programa: instalado puede ser de solo lectura (TA-06).
        return carpeta_usuario() / "demo"
    return candidata


def _mostrar_en_explorador(objetivo: Path, seleccionar_archivo: bool = True) -> None:
    """Abre el explorador del sistema mostrando el archivo o carpeta exportada."""
    import os
    import subprocess
    import sys

    try:
        ruta_resuelta = objetivo.resolve()
        if sys.platform == "win32":
            if seleccionar_archivo and ruta_resuelta.is_file():
                subprocess.Popen(
                    ["explorer.exe", f"/select,{ruta_resuelta}"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            elif hasattr(os, "startfile"):
                os.startfile(
                    str(
                        ruta_resuelta
                        if ruta_resuelta.is_dir()
                        else ruta_resuelta.parent
                    )
                )
        elif sys.platform == "darwin":
            cmd = (
                ["open", "-R", str(ruta_resuelta)]
                if seleccionar_archivo
                else ["open", str(ruta_resuelta)]
            )
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except OSError as exc:
        bitacora.registro.warning("No se pudo abrir el explorador: %s", exc)


def _preparar_almacen(ruta: str) -> None:
    """Crea `.qagent/` en el proyecto abierto (EN-07) sin impedir que se abra.

    Si la carpeta es de solo lectura, el proyecto se abre igual y queda un aviso.
    """
    try:
        AlmacenProyecto(ruta).inicializar()
    except OSError as exc:
        bitacora.registro.warning("No se pudo crear .qagent/ en '%s': %s", ruta, exc)


def _registrar_run(ruta: str, usa_docker: bool) -> str | None:
    """Crea `.qagent/runs/<run_id>/run.json` de la corrida que empieza (EN-07).

    Solo en proyectos abiertos (con `.qagent/` ya creado al abrirlos). Un fallo al
    escribir no impide la corrida: queda un aviso y se devuelve None. `usa_docker` es
    False en modo demostración: ahí no se ejecuta nada en el sandbox.
    """
    from qagent.almacenamiento import ErrorAlmacen
    from qagent.sandbox.modelos import IMAGEN_BASE

    almacen = AlmacenProyecto(ruta)
    if not almacen.existe():
        return None
    try:
        run = almacen.crear_run(
            tipos_prueba=["funcion"], imagen_docker=IMAGEN_BASE if usa_docker else None
        )
    except (OSError, ErrorAlmacen) as exc:
        bitacora.registro.warning(
            "No se pudo registrar la corrida en '%s': %s", ruta, exc
        )
        return None
    bitacora.registro.info("Corrida registrada: %s", almacen.carpeta_run(run["run_id"]))
    return run["run_id"]


def _tomar_bloqueo(ruta: str, run_id: str | None) -> BloqueoCorrida | None:
    """Bloquea la corrida que empieza (#139). Si no se puede, la corrida sigue igual."""
    if run_id is None:
        return None
    try:
        return BloqueoCorrida.tomar(AlmacenProyecto(ruta).carpeta_run(run_id))
    except OSError as exc:
        bitacora.registro.warning(
            "No se pudo bloquear la corrida %s (si la app se cierra, podría verse "
            "como interrumpida aunque siga en otra ventana): %s",
            run_id,
            exc,
        )
        return None


def _corridas_al_abrir(almacen: AlmacenProyecto) -> bool:
    """Cierra las corridas interrumpidas y dice si alguna dejó resultados (#139)."""
    try:
        marcadas = almacen.cerrar_interrumpidas()
    except OSError as exc:
        bitacora.registro.warning("No se revisaron las corridas interrumpidas: %s", exc)
        marcadas = []
    if marcadas:
        bitacora.registro.info(
            "Corridas interrumpidas (la app se cerró a mitad): %s", ", ".join(marcadas)
        )
    return almacen.tiene_corridas_con_resultados()


def _ocultar_claves_en_bitacora() -> None:
    """Vuelve a leer `.env` para que la bitácora oculte también una clave recién guardada.

    Actualiza los dos filtros: el de la bitácora de la corrida y el del logger raíz.
    """
    from qagent.config import Claves, instalar_filtro_logs, leer_env
    from qagent.config import carga as config_carga

    SEGUIMIENTO.firma_env = _firma_env()
    try:
        claves = Claves(leer_env(config_carga.RUTA_ENV))
    except (OSError, UnicodeDecodeError):
        return
    if SEGUIMIENTO.activo:  # el filtro raíz lo instaló main(); en las pruebas no existe
        instalar_filtro_logs(claves)
    bitacora.configurar_registro(claves)


#: Una sola «Liberar espacio» a la vez (#267).
_LIBERANDO_ESPACIO = threading.Lock()

#: Estados de Docker en los que el servicio responde (aunque falte la imagen).
DOCKER_RESPONDE = ("ok", "sin_imagen")


class _Seguimiento:
    """Lo que la app abierta vigila para no quedarse con lo que leyó al iniciar (#251).

    Atributos:
        activo: lo enciende `main`; apagado en las pruebas.
        firma_env: fecha y tamaño del `.env` la última vez que se leyeron sus claves.
        limpieza: "sin_programar", "pendiente" (Docker no respondió), "en_curso" o "hecha".
    """

    def __init__(self) -> None:
        self.activo = False
        self.firma_env: tuple[int, int] | None = None
        self.limpieza = "sin_programar"
        self.candado = threading.Lock()


SEGUIMIENTO = _Seguimiento()


def _firma_env() -> tuple[int, int] | None:
    """Fecha de modificación y tamaño del `.env`, o None si no existe."""
    from qagent.config import carga as config_carga

    try:
        datos = Path(config_carga.RUTA_ENV).stat()
    except OSError:
        return None
    return datos.st_mtime_ns, datos.st_size


def _refrescar_claves_si_cambio() -> bool:
    """Si el `.env` cambió (por ejemplo, editado a mano), la bitácora oculta sus claves nuevas.

    Returns:
        True si se volvieron a leer las claves.
    """
    if _firma_env() == SEGUIMIENTO.firma_env:
        return False
    _ocultar_claves_en_bitacora()
    return True


def _reintentar_limpieza() -> bool:
    """Lanza la limpieza del sandbox si quedó pendiente porque Docker no respondía.

    Returns:
        True si se lanzó (una sola a la vez).
    """
    with SEGUIMIENTO.candado:
        if SEGUIMIENTO.limpieza != "pendiente":
            return False
        SEGUIMIENTO.limpieza = "en_curso"
    threading.Thread(
        target=_limpiar_sandbox, name="limpieza-sandbox", daemon=True
    ).start()
    return True


def _limpiar_sandbox_tras_corrida() -> bool:
    """Lanza la limpieza del sandbox en segundo plano al terminar una corrida (#267).

    Una construcción cortada o una corrida interrumpida deja contenedores y capas en
    Docker; limpiar solo al abrir la app deja que se acumulen mientras está abierta. Va en
    un hilo aparte para no retrasar el fin de la corrida ni mantenerla «en curso». Una
    sola limpieza a la vez, y solo con la app abierta de verdad (no en las pruebas).

    Returns:
        True si se lanzó.
    """
    if not SEGUIMIENTO.activo:
        return False
    with SEGUIMIENTO.candado:
        if SEGUIMIENTO.limpieza == "en_curso":
            return False
        SEGUIMIENTO.limpieza = "en_curso"
    threading.Thread(
        target=_limpiar_sandbox, name="limpieza-sandbox", daemon=True
    ).start()
    return True


def _registrar_estado_configuracion() -> None:
    """Lee config.toml y .env al iniciar y deja en consola un resumen sin claves (EN-06)."""
    from qagent.config import (
        aplicar_simulacion_desde_env,
        cargar_configuracion,
        instalar_filtro_logs,
    )

    # QAGENT_FAKE_LLM=1 en el .env también activa la IA simulada para todo el programa.
    aplicar_simulacion_desde_env()
    from qagent.config import carga as config_carga

    carga = cargar_configuracion(ruta_local=config_carga.RUTA_CONFIG_LOCAL)
    instalar_filtro_logs(carga.claves)
    bitacora.configurar_registro(carga.claves)  # bitácora de la corrida en la consola
    if carga.simulado:
        bitacora.registro.info(
            "IA simulada activa (QAGENT_FAKE_LLM=1): 0 tokens, no se usan claves."
        )
    if carga.ok:
        bitacora.registro.info("Configuración cargada: config.toml y claves en orden.")
    else:
        bitacora.registro.warning(
            "Configuración incompleta: no se podrán iniciar corridas."
        )
        for aviso in carga.avisos:
            bitacora.registro.warning("  - %s", aviso)


def ejecutar(argv: list[str] | None = None) -> None:
    """Comando `qagent` (y `python -m qagent`): atiende `--version` y abre la app."""
    import argparse

    from qagent import __version__

    parser = argparse.ArgumentParser(
        prog="qagent", description="Abre la aplicación de escritorio de QAgent."
    )
    parser.add_argument("--version", action="version", version=f"QAgent {__version__}")
    parser.parse_args(argv)
    main()


def _limpiar_sandbox() -> None:
    """Limpia lo que el sandbox dejó en Docker (en segundo plano): al abrir y al terminar cada corrida.

    Borra contenedores huérfanos y de construcciones cortadas, capas sin etiqueta, imágenes
    sin uso o fuera del tope de espacio (#267). La caché de compilación no se toca aquí.

    Si Docker no respondió, la limpieza queda pendiente y se reintenta cuando el motor
    pase a estar activo (#251).
    """
    from qagent.sandbox.limpieza import limpiar_al_iniciar

    resultado = limpiar_al_iniciar()
    with SEGUIMIENTO.candado:
        SEGUIMIENTO.limpieza = "hecha" if resultado else "pendiente"
    if resultado.get("contenedores"):
        bitacora.registro.info(
            "Sandbox: se borraron %d contenedores de corridas interrumpidas.",
            resultado["contenedores"],
        )
    if resultado.get("construcciones"):
        bitacora.registro.info(
            "Sandbox: se borraron %d contenedores de construcciones interrumpidas.",
            resultado["construcciones"],
        )
    if resultado.get("capas"):
        bitacora.registro.info(
            "Sandbox: se borraron %d capas sin etiqueta (%s).",
            resultado["capas"],
            _texto_tamano(resultado.get("capas_bytes", 0)),
        )
    if resultado.get("imagenes"):
        bitacora.registro.info(
            "Sandbox: se borraron imágenes derivadas sin uso o fuera del tope de "
            "espacio: %s.",
            ", ".join(resultado["imagenes"]),
        )


def _texto_tamano(bytes_: float) -> str:
    """«1,2 GB» o «350 MB» para la bitácora."""
    gb = bytes_ / 1024**3
    if gb >= 1:
        return f"{gb:.1f} GB".replace(".", ",")
    return f"{bytes_ / 1024**2:.0f} MB"


def main() -> None:
    """Abre la aplicación de escritorio."""
    from qagent.config.carga import migrar_desde_repositorio

    # Orden importante: ~/.pyagent/ solo se renombra si ~/.qagent/ aún no existe, y
    # mover el .env la crearía. La configuración se lee después de las dos migraciones.
    if recientes.migrar_carpeta_anterior():
        bitacora.registro.info(
            "Se migró ~/.pyagent/ a ~/.qagent/ (proyectos recientes)."
        )
    for nombre in migrar_desde_repositorio():
        bitacora.registro.info(
            "Se movió %s de la carpeta del código a ~/.qagent/.", nombre
        )
    _registrar_estado_configuracion()
    # #251: desde aquí la app vigila el .env y reintenta la limpieza si Docker no estaba.
    SEGUIMIENTO.activo = True
    SEGUIMIENTO.firma_env = _firma_env()
    SEGUIMIENTO.limpieza = "pendiente"
    _reintentar_limpieza()
    # Se carga como file:// y no como ruta: con una ruta, pywebview sirve la carpeta con un servidor
    # HTTP interno cuya cola admite 5 conexiones, y al abrir la ventana (decenas de CSS, JS y fuentes
    # a la vez) rechaza algunas peticiones al azar y la interfaz queda sin estilos o sin scripts.
    url = (FRONTEND_DIR / "index.html").as_uri()

    api = DesktopAPI()

    window = webview.create_window(
        title="QAgent — Autonomous Test Engine",
        url=url,
        js_api=api,
        width=1400,
        height=900,
        min_size=(960, 600),
    )

    api.set_window(window)
    # Herramientas de desarrollo solo al programar, nunca en el ejecutable (TA-06).
    webview.start(debug=not getattr(sys, "frozen", False))


if __name__ == "__main__":
    main()
