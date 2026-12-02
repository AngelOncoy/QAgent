"""Corrida completa sobre un proyecto: análisis → agentes → registro (EN-04, EN-05, EN-07).

Une las piezas que ya existían por separado:

1. Analiza el proyecto con el adaptador y tree-sitter y cuenta los objetivos a revisar.
2. Crea el cliente LLM de cada agente desde `config.toml` y `.env` (o la IA simulada).
3. Ejecuta el orquestador módulo por módulo; cada `Evento` llega a `al_evento` con el
   progreso (`hechos` / `total`), para el Monitor en vivo (HU-09).
4. Corta antes del siguiente módulo si se alcanzó el tope de gasto de `config.toml`.
5. En el perfil Profundo, aplica el motor del adaptador a las funciones críticas aprobadas.
6. Reutiliza la spec modular si su huella sigue vigente, solo para los objetivos
   elegidos en la Vista previa; si cambió o le falta alguno, llama al Planner. La
   spec guardada conserva los contratos de los objetivos que no se eligieron.
   Cada spec recuerda el perfil con que se creó (#75): una de Humo (un solo caso) no
   se reutiliza en Estándar ni Profundo, y una Estándar en Humo usa su primer caso
   normal.
7. Escribe `log.json` y `results.json` (EN-05) en la carpeta de la corrida, guarda las
   specs y las pruebas aprobadas en `.qagent/` y cierra el `run.json` (EN-07).

No depende de la interfaz: la app la llama en un hilo y le pasa una función para los
eventos. Nunca lanza excepciones: cualquier problema termina en `fallo_controlado` con
el motivo en el resumen.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as EsperaAgotada
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from qagent import contracts
from qagent.agents import GeneratorAgent, PlannerAgent, ReviewerAgent
from qagent.agents.explicador import RedactorIA, explicar_corrida
from qagent.agents.planner import contrato_humo, contrato_sin_triviales
from qagent.agents.reviewer import Ejecutor
from qagent.almacenamiento import (
    AlmacenProyecto,
    ErrorAlmacen,
    id_de_spec,
    nombre_prueba,
)
from qagent.config.carga import Mutacion
from qagent.lenguajes import (
    LenguajeNoSoportado,
    VersionPythonNoSoportada,
    adaptador_del_proyecto,
    fuera_de_la_corrida,
)
from qagent.lenguajes.base import ResultadoConstruccion
from qagent.llm import TokenTracker, crear_cliente
from qagent.llm.fabrica import ConfiguracionLLMIncompleta, FuenteClaves
from qagent.orchestrator.eventos import BusEventos, Evento
from qagent.orchestrator.mutacion import PERFIL_PROFUNDO, Mutador, mutar_modulo
from qagent.orchestrator.orquestador import (
    LIMITE_TOKENS,
    FalloControlado,
    Orquestador,
    PlanModulo,
    ResultadoCorrida,
    es_error_global,
    timeout_paso_para,
)
from qagent.orchestrator.regresion import huellas_de_objetivos
from qagent.orchestrator.tiempos import iso_utc, segundos
from qagent.proyectos.proyecto_local import detectar_rama
from qagent.sandbox import (
    LIMITES_POR_DEFECTO,
    ConstruccionCancelada,
    LimitesSandbox,
    ejecutar_pruebas,
)
from qagent.storage import escribir_corrida
from qagent.storage.registro import (
    PERFIL_HUMO,
    PERFILES_REGRESION,
    RutasCorrida,
    actualizar_consumo,
    escribir_explicaciones,
)

AlEvento = Callable[[dict[str, Any]], None]
PrepararImagen = Callable[[Path], str]
ValidarConstruccion = Callable[..., ResultadoConstruccion]

FIN = "fin"
#: Clave de `datos` y estados del entorno aislado para el Monitor (#148).
ENTORNO = "entorno"
ENTORNO_PREPARANDO = "preparando"
ENTORNO_AVANCE = "avance"
ENTORNO_LISTO = "listo"
ENTORNO_FALLO = "fallo"
ENTORNO_CANCELADO = "cancelado"
_registro = logging.getLogger("qagent.corrida")
FALLO = "fallo_controlado"


@dataclass
class ResumenCorrida:
    """Lo que la interfaz necesita saber cuando la corrida termina."""

    run_id: str | None
    estado: str
    motivo: str | None
    total_funciones: int
    aceptadas: int = 0
    bugs_detectados: int = 0
    estancadas: int = 0
    sin_veredicto: int = 0
    tokens: int = 0
    tokens_reales: int = 0
    tokens_estimados: int = 0
    costo_usd: float = 0.0
    carpeta: str | None = None
    duracion_s: float = 0.0
    requieren_corrida_nueva: int = 0
    inicio: str | None = None
    fin: str | None = None
    duracion_etapas: dict[str, float] = field(default_factory=dict)
    cancelada: bool = False
    total_seleccionados: int = 0
    total_elegibles: int = 0
    total_procesados: int = 0
    total_pendientes: int = 0
    tipo_terminacion: str = "completada"
    objetivos_omitidos: int = 0
    construccion: dict[str, Any] | None = None
    recursos: dict[str, Any] | None = None

    def a_dict(self) -> dict[str, Any]:
        """Versión serializable a JSON (evento `corrida_fin` de la interfaz)."""
        return asdict(self)


def ejecutar_corrida(
    ruta_proyecto: str | Path,
    perfil: str,
    configuracion: Any,
    claves: FuenteClaves | None,
    *,
    simulado: bool,
    al_evento: AlEvento | None = None,
    run_id: str | None = None,
    preparar_imagen: PrepararImagen | None = None,
    ejecutor: Ejecutor = ejecutar_pruebas,
    timeout_paso_s: float | None = None,
    seleccion: list[dict[str, Any]] | None = None,
    mutador: Mutador | None = None,
    reloj: Callable[[], float] = time.monotonic,
    ahora: Callable[[], str] = iso_utc,
    cancelado: Callable[[], bool] | None = None,
    inferir: bool | None = None,
    revisor_inferidos: Callable[[list[dict[str, Any]]], set[str]] | None = None,
    validar_construccion: ValidarConstruccion | None = None,
) -> ResumenCorrida:
    """Ejecuta la corrida completa de un proyecto y devuelve su resumen.

    Args:
        ruta_proyecto: carpeta del proyecto abierto.
        perfil: perfil elegido en la interfaz (se registra en log.json). Con `humo`
            el Planner pide un solo caso normal por objetivo (#75).
        configuracion: `Configuracion` de `cargar_configuracion()` (agentes, tope de
            gasto y reintentos).
        claves: claves de `.env`; no se usan con la IA simulada.
        simulado: True con `QAGENT_FAKE_LLM=1` (0 tokens).
        al_evento: recibe cada evento como dict (`Evento.a_dict()` + `progreso`).
        run_id: corrida creada al pulsar «Iniciar» (`run.json`); si es None se crea una
            si el proyecto tiene `.qagent/`.
        preparar_imagen: devuelve la imagen Docker del sandbox para el proyecto; por
            defecto `sandbox.preparar_imagen` (construye la base si falta).
        ejecutor: cómo ejecuta el Reviewer las pruebas (Docker; reemplazable en pruebas).
        timeout_paso_s: tiempo máximo por paso de un agente; por defecto el del
            orquestador, alargado si `[sandbox] timeout_s` lo pide.
        seleccion: módulos, funciones y endpoints elegidos en la Vista previa. Si es
            ``None``, se conservan todos los objetivos analizables.
        mutador: motor de mutación sustituible en pruebas. None selecciona el del
            adaptador del contrato (mutmut para Python, PIT para Java).
        reloj: reloj monotónico inyectable para medir duraciones (#115).
        ahora: marca UTC ISO inyectable para inicio y fin (#115).
        cancelado: consulta inyectable para detener la corrida de forma controlada.
        inferir: si se infiere el contrato de las funciones sin docstring (#275,
            ADR-016). None usa `[inferencia] activa` de la configuración.
        revisor_inferidos: revisión humana opcional de esos contratos: recibe las
            propuestas y devuelve los objetivos aceptados.
        validar_construccion: comprobación previa del adaptador, sustituible en
            tests. La IA simulada no la omite; Java la exige antes de planificar.
    """
    if perfil in PERFILES_REGRESION:
        from qagent.orchestrator.regresion import ejecutar_regresion

        return ejecutar_regresion(
            ruta_proyecto,
            perfil,
            configuracion,
            al_evento=al_evento,
            run_id=run_id,
            preparar_imagen=preparar_imagen,
            ejecutor=ejecutor,
            seleccion=seleccion,
            mutador=mutador,
            reloj=reloj,
            ahora=ahora,
            cancelado=cancelado,
        )

    inicio = reloj()
    inicio_utc = ahora()
    ruta = Path(ruta_proyecto)
    progreso = {"hechos": 0, "total": 0}
    objetivos_procesados: set[tuple[str | None, str | None]] = set()

    # #148: la construcción del entorno aislado avisa desde otro hilo.
    candado = threading.RLock()

    def emitir(evento: Evento) -> None:
        with candado:
            _emitir(evento)

    def _emitir(evento: Evento) -> None:
        if evento.tipo == "veredicto":
            objetivos_procesados.add((evento.archivo, evento.funcion))
            progreso["hechos"] = len(objetivos_procesados)
        if al_evento is not None:
            datos_evento = dict(evento.datos or {})
            if "tracker" in locals():
                datos_evento.setdefault("tokens_acumulados", tracker.total_tokens)
                datos_evento.setdefault("tokens_reales", tracker.total_tokens_reales)
                datos_evento.setdefault(
                    "tokens_estimados", tracker.total_tokens_estimados
                )
            if "tope_tokens" in locals() and tope_tokens:
                datos_evento.setdefault("limite_tokens", tope_tokens)
            al_evento(
                {
                    **evento.a_dict(),
                    "datos": datos_evento,
                    "progreso": dict(progreso),
                    "tokens_acumulados": tracker.total_tokens
                    if "tracker" in locals()
                    else 0,
                    "tokens_reales": tracker.total_tokens_reales
                    if "tracker" in locals()
                    else 0,
                    "tokens_estimados": tracker.total_tokens_estimados
                    if "tracker" in locals()
                    else 0,
                    "limite_tokens": tope_tokens if "tope_tokens" in locals() else None,
                    "inicio_corrida": inicio_utc,
                    "transcurrido_s": segundos(inicio, reloj()),
                    "etapas_s": dict(resumen.duracion_etapas),
                }
            )

    def avisar(
        mensaje: str,
        tipo: str = "agente",
        archivo: str | None = None,
        datos: dict[str, Any] | None = None,
    ) -> None:
        emitir(
            Evento(
                "orquestador", archivo, None, mensaje, "preparacion", tipo, datos=datos
            )
        )

    def avisar_entorno(mensaje: str, estado: str, tipo: str = "agente") -> None:
        # #148: el Monitor muestra el entorno aparte de la etapa de los agentes.
        avisar(mensaje, tipo, datos={ENTORNO: estado})

    almacen = AlmacenProyecto(ruta)
    sesiones = ExitStack()
    registro_recursos = None
    reutilizacion = None
    resumen = ResumenCorrida(
        run_id=run_id,
        estado=FIN,
        motivo=None,
        total_funciones=0,
        inicio=inicio_utc,
    )
    resultados: list[ResultadoCorrida] = []
    tipos: list[str] = ["funcion"]
    #: Segundos construyendo el entorno aislado y los que la corrida lo esperó (#148).
    etapas_entorno: dict[str, float] = {}
    try:
        if not ruta.is_dir():
            raise ErrorCorrida(f"La carpeta del proyecto no existe: {ruta}")
        if cancelado is not None and cancelado():
            resumen.estado = FALLO
            resumen.cancelada = True
            resumen.tipo_terminacion = "cancelada"
            resumen.motivo = "Corrida cancelada por el usuario."
            avisar(resumen.motivo, "fallo")
            _cerrar_run(almacen, resumen, tipos)
            return resumen
        if resumen.run_id is None and almacen.existe():
            resumen.run_id = almacen.crear_run(tipos_prueba=["funcion"])["run_id"]

        from qagent.proyectos.seleccion import filtrar_modulos

        # #168: el adaptador del lenguaje del proyecto analiza y planifica. Un
        # lenguaje todavía en desarrollo se avisa aquí, antes de gastar nada.
        try:
            adaptador = adaptador_del_proyecto(ruta)
        except LenguajeNoSoportado as error:
            raise ErrorCorrida(str(error)) from error
        registro_recursos = sesiones.enter_context(
            adaptador.recursos_corrida(ruta, cancelado)
        )
        preparacion_proyecto = adaptador.comprobar_preparacion(ruta)
        if motivo := adaptador.motivo_perfil_no_admitido(ruta, perfil):
            preparacion_proyecto = {"compatible": False, "mensaje": motivo}
        if not preparacion_proyecto["compatible"]:
            resumen.estado = FALLO
            resumen.tipo_terminacion = "detenida_error"
            resumen.motivo = preparacion_proyecto["mensaje"]
            avisar(resumen.motivo, "fallo")
            avisar_entorno(resumen.motivo, ENTORNO_FALLO, "fallo")
            _cerrar_run(almacen, resumen, tipos)
            return resumen
        version_python = None
        if adaptador.lenguaje == "python" and hasattr(
            adaptador, "resolver_version_python"
        ):
            try:
                version_python = adaptador.resolver_version_python(ruta)
            except VersionPythonNoSoportada as error:
                resumen.estado = FALLO
                resumen.tipo_terminacion = "detenida_error"
                resumen.motivo = str(error)
                avisar(resumen.motivo, "fallo")
                avisar_entorno(resumen.motivo, ENTORNO_FALLO, "fallo")
                _cerrar_run(almacen, resumen, tipos)
                return resumen
        # #267: si hay que construir o descargar una imagen y el disco de Docker está
        # justo, la corrida no empieza (antes de gastar tokens planificando).
        sin_espacio = (
            _motivo_sin_espacio(ruta, adaptador) if preparar_imagen is None else None
        )
        if sin_espacio is not None:
            resumen.estado = FALLO
            resumen.tipo_terminacion = "detenida_error"
            resumen.motivo = sin_espacio
            avisar(resumen.motivo, "fallo")
            avisar_entorno(resumen.motivo, ENTORNO_FALLO, "fallo")
            _cerrar_run(almacen, resumen, tipos)
            return resumen
        analisis = adaptador.analizar(ruta)
        if registro_recursos is not None:
            registro_recursos.fijar("archivos_analizados", len(analisis["modulos"]))
        modulos = [
            _con_fuente(ruta, m)
            for m in filtrar_modulos(analisis["modulos"], seleccion)
        ]
        n_funciones = sum(
            1 for m in modulos for f in m["funciones"] if not f.get("solo_integracion")
        )
        n_integraciones = sum(len(m.get("integraciones") or []) for m in modulos)
        n_endpoints = sum(len(m.get("endpoints") or []) for m in modulos)
        n_componentes = sum(len(m.get("componentes") or []) for m in modulos)
        if registro_recursos is not None:
            registro_recursos.fijar(
                "objetivos_seleccionados",
                n_funciones + n_integraciones + n_endpoints + n_componentes,
            )
        resumen.total_seleccionados = (
            n_funciones + n_endpoints + n_componentes + n_integraciones
        )
        no_soportados = omitidos_de_interfaz(analisis)
        if no_soportados:
            avisar(no_soportados[0]["motivo"])
        # EP-11: los archivos del lenguaje hermano (JS o TS) no elegido no se prueban;
        # se avisan en el Monitor y quedan en results.json para el informe.
        fuera = fuera_de_la_corrida(ruta, adaptador)
        for aviso in fuera:
            avisar(aviso["mensaje"], "aviso")
        progreso["total"] = resumen.total_funciones = resumen.total_seleccionados
        if n_endpoints:
            tipos = ["funcion", "endpoint"] if n_funciones else ["endpoint"]
            avisar(
                f"Análisis estático: {len(modulos)} módulo(s) con {n_funciones} "
                f"función(es) pública(s) y {n_endpoints} endpoint(s)"
            )
        else:
            avisar(
                f"Análisis estático: {len(modulos)} módulo(s) con "
                f"{n_funciones} función(es) pública(s)"
            )
        if n_integraciones:
            tipos = [*tipos, "integracion"]
            avisar(f"Integración interna: {n_integraciones} cadena(s) de funciones")
        if not modulos:
            raise ErrorCorrida(
                "El proyecto no tiene funciones públicas ni endpoints que revisar."
            )

        if adaptador.requiere_construccion_previa and resumen.run_id is None:
            # También se conserva el diagnóstico si falla la descarga/preparación
            # antes de llegar a la comprobación offline (#305).
            resumen.run_id = almacen.crear_run(tipos_prueba=tipos)["run_id"]

        tracker = TokenTracker(configuracion.agentes)
        # El Explicador crea su cliente al final (`_redactor_ia`): sin su clave la
        # corrida no se detiene, usa la plantilla (ADR-008).
        clientes = {
            agente: crear_cliente(precio, claves, simulado=simulado)
            for agente, precio in configuracion.agentes.items()
            if agente != "explicador"
        }
        avisar_entorno(
            (
                f"Preparando el entorno aislado (Docker) con Python {version_python} para ejecutar las pruebas"
                if version_python
                else "Preparando el entorno aislado (Docker) para ejecutar las pruebas"
            ),
            ENTORNO_PREPARANDO,
        )
        # #148: construir la imagen puede tardar minutos (APP-RF: 11 de 13). Se
        # construye en segundo plano mientras el Planner, que no necesita Docker,
        # planifica los módulos; su avance va al Monitor.
        if preparar_imagen is not None:
            preparar = preparar_imagen
        else:

            def preparar(ruta_imagen: Path) -> str:
                return _preparar_imagen(
                    ruta_imagen,
                    imagen_base=adaptador.entorno_sandbox(ruta).imagen,
                    comprobar_librerias=adaptador.comprobar_librerias_sistema,
                    avanzar=avance_limitado(
                        lambda texto: avisar_entorno(texto, ENTORNO_AVANCE),
                        cancelado=cancelado,
                    ),
                    # La librería faltante se destaca aparte como alerta (issue 142).
                    avisar_faltante=lambda mensaje: avisar(mensaje, "aviso"),
                )

        entorno = EntornoEnPreparacion(lambda: preparar(ruta), reloj)

        bus = BusEventos()
        bus.suscribir(emitir)
        # #168: memoria y tiempo del lenguaje (`[sandbox.<lenguaje>]`, #169); Python
        # usa `[sandbox]` como siempre.
        limites = limites_del_lenguaje(configuracion, adaptador.lenguaje)
        tope_tokens = getattr(configuracion.presupuesto, "max_tokens_por_corrida", None)
        opciones: dict[str, Any] = {
            "max_intentos": configuracion.max_intentos,
            "timeout_paso_s": timeout_paso_s
            if timeout_paso_s is not None
            else timeout_paso_para(limites.timeout_s),
            "reloj": reloj,
            "ahora": ahora,
            "limite_tokens": tope_tokens,
            "cancelado": cancelado,
            "revisor_inferidos": revisor_inferidos,
        }
        # #275 (ADR-016): contexto estático para inferir las funciones sin docstring.
        inferencia = getattr(configuracion, "inferencia", None)
        crear_proveedor = getattr(adaptador, "proveedor_inferencia", None)
        proveedor_inferencia = (
            crear_proveedor(
                ruta, analisis, getattr(inferencia, "max_caracteres_contexto", 6000)
            )
            if crear_proveedor is not None
            and (
                inferir if inferir is not None else getattr(inferencia, "activa", True)
            )
            else None
        )
        orquestador = Orquestador(
            PlannerAgent(
                clientes["planner"],
                tracker,
                es_simulado=simulado,
                perfil=perfil,
                adaptador=adaptador,
                proveedor_inferencia=proveedor_inferencia,
                max_inferidas=getattr(inferencia, "max_funciones_por_modulo", 20),
            ),
            GeneratorAgent(
                clientes["generator"], tracker, es_simulado=simulado, ruta_proyecto=ruta
            ),
            # El Reviewer necesita la imagen: se asigna cuando el entorno está listo.
            _ReviewerSinEntorno(),
            bus=bus,
            tracker=tracker,
            **opciones,
        )

        planes_specs: list[dict[str, Any]] = []
        # #70: con las huellas, el Mutation Score de esta corrida queda guardado para
        # reutilizarlo al repetir las pruebas sin cambios.
        huellas = huellas_de_objetivos(ruta) if perfil == PERFIL_PROFUNDO else None
        tope = configuracion.presupuesto.tope_por_corrida_usd

        def preparar_modulo(modulo: dict[str, Any]) -> _ModuloPreparado:
            """Decide si se reutiliza la spec vigente y planifica el módulo."""
            plan_guardado = almacen.buscar_plan_vigente(
                modulo["ruta"],
                modulo["huella"],
                **(
                    {
                        "reutilizacion": {
                            o: v
                            for (r, o), v in reutilizacion.items()
                            if r == modulo["ruta"]
                        }
                    }
                    if reutilizacion is not None
                    else {}
                ),
            )
            habia_spec = _existe_plan_modulo(almacen, modulo["ruta"])
            perfiles: dict[str, str] = dict((plan_guardado or {}).get("perfiles") or {})
            # La spec vigente se usa solo para los objetivos elegidos en la Vista
            # previa; si le falta alguno, se vuelve a planificar el módulo.
            elegidos: list[dict[str, Any]] = []
            completos: dict[str, dict[str, Any]] = {}
            faltan: set[str] = set()
            de_humo: set[str] = set()
            if plan_guardado is not None:
                objetivos = _objetivos_de(modulo, adaptador)
                elegidos = [
                    c for c in plan_guardado["contratos"] if c["objetivo"] in objetivos
                ]
                # #138: una spec anterior puede traer casos triviales de TypeError; sin
                # ellos, la que queda vacía se vuelve a planificar.
                elegidos = [h for h in map(contrato_sin_triviales, elegidos) if h]
                if perfil == PERFIL_HUMO:
                    # #75: de una spec completa, Humo toma el primer caso normal.
                    completos = {c["objetivo"]: c for c in elegidos}
                    elegidos = [h for h in map(contrato_humo, elegidos) if h]
                else:
                    # #75: una spec de Humo tiene un solo caso; no sirve aquí.
                    de_humo = {
                        c["objetivo"]
                        for c in elegidos
                        if perfiles.get(c["objetivo"]) == PERFIL_HUMO
                    }
                    elegidos = [c for c in elegidos if c["objetivo"] not in de_humo]
                faltan = objetivos - {c["objetivo"] for c in elegidos}
            if plan_guardado is not None and elegidos and not faltan:
                accion = "reutilizado"
                avisar(
                    "Spec vigente: se omite el Planner (0 tokens)",
                    archivo=modulo["ruta"],
                )
                plan = orquestador.planificar(modulo, plan_reutilizado=elegidos)
            else:
                accion = "regenerado" if habia_spec else "generado"
                if de_humo:
                    avisar(
                        f"La spec vigente de {len(de_humo)} objetivo(s) se creó con "
                        "Humo (un solo caso): regenerando spec",
                        archivo=modulo["ruta"],
                    )
                elif plan_guardado is not None:
                    avisar(
                        f"La spec vigente no incluye {len(faltan)} objetivo(s) "
                        "seleccionado(s): regenerando spec",
                        archivo=modulo["ruta"],
                    )
                elif accion == "regenerado":
                    avisar(
                        "El código o docstring cambió: regenerando spec"
                        if reutilizacion is None
                        else "El código, las dependencias, la evidencia o la configuración cambió: regenerando spec",
                        archivo=modulo["ruta"],
                    )
                if reutilizacion is not None and elegidos and faltan:
                    parcial = {
                        **modulo,
                        "funciones": [
                            f
                            for f in modulo.get("funciones", [])
                            if f["nombre"] in faltan
                        ],
                        "endpoints": [
                            e
                            for e in modulo.get("endpoints", [])
                            if e.get("objetivo") in faltan
                        ],
                    }
                    plan = orquestador.planificar(parcial)
                    plan.contratos = [*elegidos, *plan.contratos]
                else:
                    plan = orquestador.planificar(modulo)
            return _ModuloPreparado(plan, accion, plan_guardado, perfiles, completos)

        def sin_recursos() -> bool:
            return tracker.total_costo_usd >= tope or (
                tope_tokens is not None and tracker.total_tokens >= tope_tokens
            )

        # #148: mientras se construye el entorno se planifican los módulos en orden.
        # Los cortes por cancelación o presupuesto se avisan después, en el bucle de
        # ejecución, al llegar a ese módulo.
        preparados: dict[str, _ModuloPreparado] = {}
        for modulo in modulos:
            if adaptador.requiere_construccion_previa:
                break  # #305: primero imagen y construcción, después cualquier IA.
            if (
                entorno.listo()
                or (cancelado is not None and cancelado())
                or sin_recursos()
            ):
                break
            preparado = preparar_modulo(modulo)
            preparados[modulo["ruta"]] = preparado
            # Solo un error de la cuenta (FIX-02) se repetiría en los demás módulos; un
            # fallo de red de un módulo no frena la planificación de los siguientes.
            if preparado.plan.error is not None and es_error_global(
                preparado.plan.error
            ):
                break

        inicio_espera = reloj()
        try:
            imagen = entorno.esperar(cancelado)
        except ConstruccionCancelada:
            imagen = None  # el usuario canceló mientras se construía
            avisar_entorno(
                "Se detuvo la preparación del entorno aislado", ENTORNO_CANCELADO
            )
        except Exception as error:  # noqa: BLE001 — lo planificado no se pierde
            imagen = None
            resumen.estado = FALLO
            resumen.tipo_terminacion = "detenida_error"
            resumen.motivo = (
                f"No se pudo preparar el entorno aislado: {_texto_error(error)}"
            )
            from qagent.storage.diagnostico_entorno import guardar_diagnostico

            detalle = guardar_diagnostico(ruta, resumen.run_id, error)
            if detalle:
                resumen.motivo += f" Detalle técnico: {detalle}"
            avisar_entorno(resumen.motivo, ENTORNO_FALLO, "fallo")
        finally:
            etapas_entorno.update(
                {
                    "entorno": entorno.duracion_s,
                    "espera_entorno": segundos(inicio_espera, reloj()),
                }
            )
        if imagen is not None and adaptador.requiere_construccion_previa:
            from qagent.storage.construccion import guardar_construccion

            avisar_entorno(
                "Comprobando la construcción del proyecto antes de usar IA",
                ENTORNO_AVANCE,
            )
            if resumen.run_id is None:
                resumen.run_id = almacen.crear_run(tipos_prueba=tipos)["run_id"]
            comprobacion = (validar_construccion or adaptador.comprobar_construccion)(
                ruta, imagen, [m["ruta"] for m in modulos], limites, cancelado=cancelado
            )
            resumen.construccion = guardar_construccion(
                ruta, resumen.run_id, comprobacion
            )
            resumen.carpeta = str(almacen.carpeta_run(resumen.run_id))
            etapas_entorno["construccion"] = comprobacion.duracion_s
            if comprobacion.aprobado:
                # Ejecutar después con la misma imagen que se comprobó, aunque
                # otra construcción cambie la etiqueta durante la corrida.
                imagen = comprobacion.imagen_id or imagen
                avisar_entorno(comprobacion.mensaje, ENTORNO_AVANCE)
            else:
                imagen = None
                resumen.estado = FALLO
                resumen.cancelada = comprobacion.estado == "cancelado"
                resumen.tipo_terminacion = (
                    "cancelada" if resumen.cancelada else "detenida_error"
                )
                resumen.motivo = (
                    comprobacion.mensaje
                    + " Detalle técnico: "
                    + resumen.construccion["log"]
                )
                avisar_entorno(
                    resumen.motivo,
                    ENTORNO_CANCELADO if resumen.cancelada else ENTORNO_FALLO,
                    "fallo",
                )
        a_ejecutar = modulos
        if imagen is None:
            # #148: sin entorno no se ejecuta nada, pero las specs ya planificadas se
            # guardan para reutilizarlas en la próxima corrida (0 tokens).
            a_ejecutar = []
            if resumen.motivo is None:
                resumen.estado = FALLO
                resumen.cancelada = True
                resumen.tipo_terminacion = "cancelada"
                resumen.motivo = "Corrida cancelada por el usuario."
                avisar_entorno(resumen.motivo, ENTORNO_CANCELADO, "fallo")
            for modulo in modulos:
                preparado = preparados.get(modulo["ruta"])
                # Una spec reutilizada ya está guardada tal cual.
                if (
                    preparado is None
                    or preparado.plan.error is not None
                    or preparado.accion == "reutilizado"
                ):
                    continue
                spec = _spec_de_modulo(
                    modulo, preparado.plan.contratos, preparado, perfil
                )
                if spec is not None:
                    planes_specs.append(spec)
        else:
            avisar_entorno(
                (
                    f"Entorno aislado listo con Python {version_python}: se escriben y verifican las pruebas"
                    if version_python
                    else "Entorno aislado listo: se escriben y verifican las pruebas"
                ),
                ENTORNO_LISTO,
            )
            orquestador.reviewer = ReviewerAgent(
                tracker,
                ruta,
                imagen,
                cliente=clientes["reviewer"],
                ejecutor=ejecutor,
                es_simulado=simulado,
                limites=limites,
            )

        for modulo in a_ejecutar:
            if cancelado is not None and cancelado():
                resumen.estado = FALLO
                resumen.cancelada = True
                resumen.tipo_terminacion = "cancelada"
                resumen.motivo = "Corrida cancelada por el usuario."
                avisar(resumen.motivo, "fallo")
                break
            if tracker.total_costo_usd >= tope:
                resumen.estado = FALLO
                resumen.tipo_terminacion = "limitada_recursos"
                resumen.motivo = (
                    f"Se alcanzó el tope de gasto por corrida (US$ {tope:.2f}); "
                    "los módulos restantes no se revisaron."
                )
                avisar(resumen.motivo, "fallo")
                break
            if tope_tokens is not None and tracker.total_tokens >= tope_tokens:
                resumen.estado = FALLO
                resumen.tipo_terminacion = "limitada_recursos"
                resumen.motivo = (
                    f"Se alcanzó el presupuesto de tokens por corrida ({tope_tokens} tokens); "
                    "los módulos restantes no se revisaron."
                )
                avisar(resumen.motivo, "fallo")
                break
            if reutilizacion is None:
                reutilizacion = adaptador.claves_reutilizacion(
                    ruta, analisis["modulos"], configuracion, imagen, inferir=inferir
                )
                if reutilizacion is not None and not reutilizacion:
                    avisar(
                        "No se pudo comprobar todo el contexto estático: se continúa sin reutilizar contratos ni scores guardados.",
                        "aviso",
                    )
            preparado = preparados.pop(modulo["ruta"], None) or preparar_modulo(modulo)
            resultado = orquestador.ejecutar(modulo, plan_previo=preparado.plan)
            if perfil == PERFIL_PROFUNDO:
                mutar_modulo(
                    ruta,
                    imagen,
                    modulo,
                    resultado,
                    getattr(
                        configuracion, "mutacion", Mutacion()
                    ).tiempo_maximo_por_funcion_s,
                    mutador,
                    lambda mensaje, archivo=modulo["ruta"]: avisar(
                        mensaje, archivo=archivo
                    ),
                    almacen=almacen if almacen.existe() else None,
                    run_id=resumen.run_id,
                    huellas=huellas,
                    limites=limites,
                    **(
                        {"reutilizacion": reutilizacion}
                        if reutilizacion is not None
                        else {}
                    ),
                )
            resultados.append(resultado)
            spec = _spec_de_modulo(modulo, resultado.plan_completo, preparado, perfil)
            if spec is not None:
                planes_specs.append(spec)
            if resultado.estado_final.value == FALLO and resumen.motivo is None:
                resumen.estado = FALLO
                resumen.motivo = f"{resultado.modulo}: {resultado.motivo_fallo}"
                if (cancelado is not None and cancelado()) or any(
                    p in (resultado.motivo_fallo or "").lower()
                    for p in ("cancelad", "por el usuario")
                ):
                    resumen.cancelada = True
                    resumen.tipo_terminacion = "cancelada"
            if resultado.error_global:
                # FIX-02: falta de crédito o clave rechazada; los demás módulos
                # fallarían igual, así que no se sigue.
                resumen.tipo_terminacion = "detenida_error"
                avisar(
                    "Error de la cuenta del proveedor de IA: no se procesarán más "
                    "módulos.",
                    "fallo",
                )
                break
            if _registrar_limite_tokens(resumen, resultado, tope_tokens):
                avisar(resumen.motivo, "fallo")
                break

        if cancelado is not None and cancelado():
            resumen.estado = FALLO
            resumen.cancelada = True
            resumen.tipo_terminacion = "cancelada"
            resumen.motivo = "Corrida cancelada por el usuario."
        _contar(resumen, resultados, tracker)
        resumen.duracion_etapas.update(etapas_entorno)
        if (
            resumen.estado == FIN
            and resumen.sin_veredicto > 0
            and resumen.motivo is None
        ):
            resumen.motivo = (
                f"Corrida completada con errores: {resumen.sin_veredicto} objetivo(s) "
                "quedaron sin veredicto."
            )
        if not resumen.tipo_terminacion or resumen.tipo_terminacion == "completada":
            resumen.tipo_terminacion = tipo_terminacion(resumen)
            if resumen.tipo_terminacion == "cancelada":
                resumen.cancelada = True
        progreso["total"] = resumen.total_seleccionados or resumen.total_funciones
        resumen.duracion_s = segundos(inicio, reloj())
        resumen.fin = ahora()
        _registrar(
            ruta,
            almacen,
            resumen,
            resultados,
            tracker,
            configuracion,
            perfil,
            planes_specs,
            tipos,
            ia=_ContextoIA(claves, simulado, cancelado, _docstrings(modulos)),
            no_soportados=no_soportados,
            fuera_de_la_corrida=fuera,
            al_aviso=lambda mensaje: avisar(mensaje, "aviso"),
            reutilizacion=reutilizacion,
        )
    except Exception as error:  # noqa: BLE001 — la corrida nunca debe tumbar la app
        if "tracker" in locals():
            _contar(resumen, resultados, tracker)
            resumen.duracion_etapas.update(etapas_entorno)
        else:
            resumen.total_elegibles = max(
                0, resumen.total_seleccionados - resumen.objetivos_omitidos
            )
            resumen.total_pendientes = max(
                0, resumen.total_elegibles - resumen.total_procesados
            )
        resumen.estado = FALLO
        resumen.tipo_terminacion = "detenida_error"
        resumen.motivo = resumen.motivo or _texto_error(error)
        resumen.duracion_s = segundos(inicio, reloj())
        resumen.fin = ahora()
        avisar(f"Corrida detenida: {resumen.motivo}", "fallo")
        _cerrar_run(almacen, resumen, tipos)
    finally:
        sesiones.close()
        if registro_recursos is not None:
            resumen.recursos = registro_recursos.resumen()
            if resumen.recursos["datos"].get(
                "contenedores_propios_pendientes_al_cierre"
            ):
                avisar(
                    "No se pudo confirmar la limpieza de todos los contenedores de esta corrida; consulta recursos.json.",
                    "aviso",
                )
            if resumen.run_id is not None and almacen.existe():
                try:
                    from qagent.almacenamiento.disco import escribir_json_atomico

                    escribir_json_atomico(
                        almacen.carpeta_run(resumen.run_id) / "recursos.json",
                        resumen.recursos,
                    )
                except (OSError, ErrorAlmacen) as error:
                    _registro.warning(
                        "No se pudieron guardar las mediciones de recursos: %s", error
                    )
    resumen.duracion_s = resumen.duracion_s or segundos(inicio, reloj())
    resumen.fin = resumen.fin or ahora()
    partes_terminacion = [
        f"{resumen.aceptadas} aceptada(s)",
        f"{resumen.bugs_detectados} bug(s) detectado(s)",
        f"{resumen.estancadas} estancada(s)",
    ]
    if resumen.sin_veredicto:
        partes_terminacion.append(f"{resumen.sin_veredicto} sin veredicto")
    if resumen.objetivos_omitidos:
        partes_terminacion.append(f"{resumen.objetivos_omitidos} sin probar")
    texto_resumen = ", ".join(partes_terminacion)

    if resumen.cancelada or (resumen.motivo and "cancelad" in resumen.motivo.lower()):
        titulo_fin = "Corrida cancelada"
    elif resumen.estado == FIN:
        titulo_fin = (
            "Corrida completada con errores"
            if resumen.sin_veredicto
            else "Corrida terminada"
        )
    else:
        titulo_fin = "Corrida detenida"

    avisar(f"{titulo_fin}: {texto_resumen}", "fin")
    return resumen


def limites_del_lenguaje(configuracion: Any, lenguaje: str) -> LimitesSandbox:
    """Límites del sandbox de `lenguaje` (#169); `[sandbox]` si no tiene propios."""
    por_lenguaje = getattr(configuracion, "limites_sandbox", None)
    if callable(por_lenguaje):
        return por_lenguaje(lenguaje)
    return getattr(configuracion, "sandbox", LIMITES_POR_DEFECTO)


class ErrorCorrida(RuntimeError):
    """La corrida no puede seguir (motivo legible para la interfaz)."""


#: Cada cuánto se revisa la cancelación mientras se espera el entorno aislado (#148).
INTERVALO_ESPERA_ENTORNO_S = 0.2


class EntornoEnPreparacion:
    """Construye la imagen del sandbox en segundo plano mientras se planifica (#148).

    Usa un hilo daemon: si el usuario cancela o cierra la app mientras `docker build`
    sigue, el proceso no queda esperando a que termine.
    """

    def __init__(
        self,
        preparar: Callable[[], str],
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self._reloj = reloj
        #: Segundos que tomó preparar la imagen (etapa `entorno`).
        self.duracion_s = 0.0
        self._futuro: Future[str] = Future()
        threading.Thread(
            target=self._preparar, args=(preparar,), name="qagent-entorno", daemon=True
        ).start()

    def _preparar(self, preparar: Callable[[], str]) -> None:
        inicio = self._reloj()
        try:
            imagen = preparar()
        except BaseException as error:  # noqa: BLE001 — se relanza en `esperar`
            self.duracion_s = segundos(inicio, self._reloj())
            self._futuro.set_exception(error)
        else:
            self.duracion_s = segundos(inicio, self._reloj())
            self._futuro.set_result(imagen)

    def listo(self) -> bool:
        """True cuando la imagen está lista o su preparación falló."""
        return self._futuro.done()

    def esperar(self, cancelado: Callable[[], bool] | None = None) -> str | None:
        """Espera la imagen; None si el usuario cancela mientras tanto.

        Si la preparación falló, relanza su error.
        """
        while True:
            try:
                return self._futuro.result(timeout=INTERVALO_ESPERA_ENTORNO_S)
            except EsperaAgotada:
                if cancelado is not None and cancelado():
                    return None


class _ReviewerSinEntorno:
    """Reviewer provisional mientras se construye el entorno aislado (#148).

    La corrida lo reemplaza por el `ReviewerAgent` real antes de ejecutar un módulo;
    si se llegara a usar, el módulo termina en fallo controlado.
    """

    def revisar(self, *_args: Any) -> dict[str, Any]:
        raise FalloControlado("El entorno aislado todavía no está listo")


@dataclass
class _ModuloPreparado:
    """Plan de un módulo y lo que la corrida necesita para guardar su spec (#148)."""

    plan: PlanModulo
    accion: str
    plan_guardado: dict[str, Any] | None
    perfiles: dict[str, str]
    completos: dict[str, dict[str, Any]]


def tipo_terminacion(resumen: ResumenCorrida) -> str:
    """Cómo terminó una corrida, a partir de su resumen ya contado.

    Los objetivos omitidos (sin resultado esperado verificable o con ruta sin
    resolver) no la vuelven «detenida»: solo los pendientes, que son lo que una
    detención dejó sin revisar (`_contar`).
    """
    motivo = (resumen.motivo or "").lower()
    if resumen.cancelada or any(p in motivo for p in ("cancelad", "por el usuario")):
        return "cancelada"
    if any(p in motivo for p in ("token", "presupuesto", "gasto", "tiempo")):
        return "limitada_recursos"
    if resumen.estado == FALLO:
        return "detenida_error"
    if resumen.sin_veredicto > 0 or resumen.estancadas > 0:
        return "completada_con_errores"
    if resumen.total_pendientes > 0:
        return "detenida_error"
    return "completada"


def _registrar_limite_tokens(
    resumen: ResumenCorrida,
    resultado: ResultadoCorrida,
    limite_tokens: int | None,
) -> bool:
    """Marca como detenida una corrida cuyo objetivo agotó el presupuesto."""
    if not any(
        objetivo.motivo_estancado == LIMITE_TOKENS for objetivo in resultado.objetivos
    ):
        return False
    resumen.estado = FALLO
    resumen.tipo_terminacion = "limitada_recursos"
    resumen.motivo = (
        f"Se alcanzó el presupuesto de tokens por corrida ({limite_tokens} tokens); "
        "no se procesarán más objetivos."
    )
    return True


# --- Partes de la corrida ---------------------------------------------------------


def _motivo_sin_espacio(ruta: Path, adaptador: Any) -> str | None:
    """Mensaje en lenguaje simple si falta espacio para construir la imagen; None si no.

    Solo se comprueba cuando de verdad hay que construir o descargar (falta la imagen
    base o la de las dependencias del proyecto). Si no se puede saber (Docker cerrado,
    sin imagen que construir…), devuelve None: ese caso ya lo atiende el flujo normal.
    """
    from qagent.sandbox import EspacioInsuficiente
    from qagent.sandbox.cliente import obtener_cliente
    from qagent.sandbox.espacio import verificar_espacio_libre
    from qagent.sandbox.imagen import construccion_pendiente

    try:
        imagen = adaptador.entorno_sandbox(ruta).imagen
        if not construccion_pendiente(ruta, obtener_cliente(), imagen):
            return None
        verificar_espacio_libre()
    except EspacioInsuficiente as error:
        return str(error)
    except Exception as error:  # noqa: BLE001 — comprobar el espacio nunca frena la corrida
        _registro.warning("No se comprobó el espacio libre: %s", error)
    return None


def _preparar_imagen(
    ruta: Path,
    avanzar: Callable[[str], None] | None = None,
    avisar_faltante: Callable[[str], None] | None = None,
    *,
    imagen_base: str | None = None,
    comprobar_librerias: bool = True,
) -> str:
    """Imagen del sandbox del proyecto; construye la imagen base si todavía no existe.

    Sobre la imagen de dependencias se comprueba el entorno e instala las librerías del
    sistema que faltan (issue 142). Las que no se pudieron resolver se avisan.

    Args:
        ruta: carpeta del proyecto.
        avanzar: recibe el avance de la construcción en textos para personas.
        avisar_faltante: recibe un aviso por cada librería del sistema sin resolver.
        imagen_base: imagen indicada por el adaptador; None conserva el valor del sandbox.
        comprobar_librerias: habilita la comprobación específica del entorno Python.
    """
    from qagent.sandbox import (
        ImagenNoEncontrada,
        construir_imagen_base,
        preparar_imagen,
    )
    from qagent.sandbox.cliente import obtener_cliente
    from qagent.sandbox.librerias import asegurar_librerias_sistema
    from qagent.sandbox.limpieza import registrar_uso

    opciones = {"imagen": imagen_base} if imagen_base is not None else {}
    try:
        imagen = preparar_imagen(ruta, avanzar=avanzar, **opciones)
    except ImagenNoEncontrada:
        construir_imagen_base(avanzar=avanzar, **opciones)
        imagen = preparar_imagen(ruta, avanzar=avanzar, **opciones)
    # Las imágenes req- sin uso se borran al abrir la app. Se anota también la de
    # dependencias: la final se construye encima y reinstalar pip puede tardar minutos.
    registrar_uso(imagen)
    if not comprobar_librerias:
        return imagen
    try:
        entorno = asegurar_librerias_sistema(imagen, obtener_cliente(), avanzar)
    except ConstruccionCancelada:
        raise
    except Exception as error:  # noqa: BLE001 — comprobar el entorno nunca frena la corrida
        _registro.warning("No se comprobaron las librerías del sistema: %s", error)
        return imagen
    if entorno.imagen != imagen:
        registrar_uso(entorno.imagen)
    for faltante in entorno.faltantes:
        if avisar_faltante is not None:
            avisar_faltante(faltante["mensaje"])
    return entorno.imagen


#: Segundos mínimos entre dos avisos de avance de la construcción de la imagen.
INTERVALO_AVANCE_S = 2.0


def avance_limitado(
    avisar: Callable[[str], None],
    intervalo_s: float = INTERVALO_AVANCE_S,
    reloj: Callable[[], float] = time.monotonic,
    cancelado: Callable[[], bool] | None = None,
) -> Callable[[str], None]:
    """Reenvía el avance de la construcción a `avisar`, sin saturar el Monitor.

    Las fases (empezar a instalar, terminar, comprobar las librerías del sistema)
    siempre pasan; los pasos de pip («Descargando torch…») como mucho uno cada
    `intervalo_s`. Un texto igual al anterior no se repite. Si el usuario canceló,
    lanza `ConstruccionCancelada` para cortar la construcción (#148).
    """
    from qagent.sandbox.imagen import (
        AVISO_BASE,
        AVISO_CONSTRUYENDO,
        AVISO_DEPENDENCIAS,
        AVISO_DEPENDENCIAS_LISTAS,
        AVISO_GUARDANDO,
        AVISO_LISTO,
    )
    from qagent.sandbox.librerias import (
        AVISO_COMPROBANDO,
        AVISO_INSTALANDO,
        AVISO_LISTAS,
    )

    fases = {
        AVISO_BASE,
        AVISO_CONSTRUYENDO,
        AVISO_DEPENDENCIAS,
        AVISO_DEPENDENCIAS_LISTAS,
        AVISO_GUARDANDO,
        AVISO_LISTO,
        AVISO_COMPROBANDO,
        AVISO_LISTAS,
    }
    estado: dict[str, Any] = {"ultimo": None, "momento": None}

    def avanzar(texto: str) -> None:
        if cancelado is not None and cancelado():
            raise ConstruccionCancelada("Corrida cancelada por el usuario.")
        if texto == estado["ultimo"]:
            return
        ahora = reloj()
        reciente = (
            estado["momento"] is not None and ahora - estado["momento"] < intervalo_s
        )
        es_fase = texto in fases or texto.startswith(AVISO_INSTALANDO)  # issue 142
        if reciente and not es_fase:
            return
        estado["ultimo"], estado["momento"] = texto, ahora
        avisar(texto)

    return avanzar


#: Motivo de los componentes de un framework de interfaz sin soporte (#171, CA6).
MOTIVO_COMPONENTES_NO_SOPORTADOS = (
    "Componentes no soportados ({framework}): QAgent prueba solo los archivos de "
    "lógica .ts/.js de este proyecto."
)


def omitidos_de_interfaz(analisis: dict[str, Any]) -> list[dict[str, str]]:
    """Componentes que no se prueban porque su framework no tiene soporte (#171).

    El adaptador deja en ``framework_ui`` el framework detectado en ``package.json``.
    Si no es React, cada componente JSX analizado aparece como omitido; si no hay
    ninguno (Vue, Astro… viven en archivos que no se analizan), una sola entrada
    avisa para todo el proyecto. Así el informe dice «componentes no soportados».
    """
    framework = analisis.get("framework_ui") or {}
    if framework.get("soportado", True):
        return []
    motivo = MOTIVO_COMPONENTES_NO_SOPORTADOS.format(framework=framework["nombre"])
    omitidos = [
        {
            "modulo": modulo["ruta"],
            "objetivo": componente["nombre"],
            "tipo": "componente",
            "motivo": motivo,
        }
        for modulo in analisis.get("modulos", [])
        for componente in modulo.get("componentes_no_soportados") or []
    ]
    return omitidos or [
        {
            "modulo": "package.json",
            "objetivo": f"Componentes de {framework['nombre']}",
            "tipo": "componente",
            "motivo": motivo,
        }
    ]


def _contar(
    resumen: ResumenCorrida,
    resultados: list[ResultadoCorrida],
    tracker: TokenTracker,
) -> None:
    decisiones = [o.decision for r in resultados for o in r.objetivos]
    resumen.total_procesados = len(decisiones)
    # Omitido (sin resultado esperado verificable o ruta sin resolver) no es pendiente:
    # pendiente es solo lo que una detención dejó sin revisar.
    resumen.objetivos_omitidos = sum(len(r.omitidos) for r in resultados)
    resumen.total_elegibles = max(
        0, resumen.total_seleccionados - resumen.objetivos_omitidos
    )
    resumen.total_pendientes = max(
        0,
        resumen.total_elegibles - resumen.total_procesados,
    )
    resumen.total_funciones = len(decisiones)
    resumen.aceptadas = decisiones.count("accept")
    resumen.bugs_detectados = decisiones.count("bug_detectado")
    resumen.estancadas = decisiones.count("stalled")
    resumen.sin_veredicto = decisiones.count(None)
    resumen.tokens = tracker.total_tokens
    resumen.tokens_reales = tracker.total_tokens_reales
    resumen.tokens_estimados = tracker.total_tokens_estimados
    resumen.costo_usd = round(tracker.total_costo_usd, 8)
    etapas = {
        "planner": 0.0,
        "generator": 0.0,
        "reviewer": 0.0,
        "sandbox": 0.0,
        "pytest": 0.0,
    }
    for resultado in resultados:
        for etapa, segundos_etapa in (resultado.duracion_etapas or {}).items():
            etapas[etapa] = round(etapas.get(etapa, 0.0) + segundos_etapa, 3)
    resumen.duracion_etapas = etapas


def _registrar(
    ruta: Path,
    almacen: AlmacenProyecto,
    resumen: ResumenCorrida,
    resultados: list[ResultadoCorrida],
    tracker: TokenTracker,
    configuracion: Any,
    perfil: str,
    planes_specs: list[dict[str, Any]],
    tipos: list[str] | None = None,
    ia: _ContextoIA | None = None,
    no_soportados: list[dict[str, str]] | None = None,
    fuera_de_la_corrida: list[dict[str, Any]] | None = None,
    al_aviso: Callable[[str], None] | None = None,
    reutilizacion: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> None:
    """log.json y results.json, specs y pruebas aprobadas, y cierre del run.json.

    ``no_soportados`` son los componentes de un framework sin soporte (#171): van a
    ``omitidos`` para que el informe diga «componentes no soportados».
    ``fuera_de_la_corrida`` son los archivos JS o TS que no se prueban (EP-11): van
    aparte, sin cambiar los conteos, para que el informe lo avise.
    """
    if resultados:
        rutas = escribir_corrida(
            ruta,
            resultados,
            tracker,
            configuracion.agentes,
            perfil,
            run_id=resumen.run_id,
            metas=metas_de(configuracion),
            rama=detectar_rama(ruta),
            inicio=resumen.inicio,
            fin=resumen.fin,
            duracion_s=resumen.duracion_s,
            duracion_etapas=resumen.duracion_etapas,
            total_seleccionados=resumen.total_seleccionados,
            total_elegibles=resumen.total_elegibles,
            total_procesados=resumen.total_procesados,
            total_pendientes=resumen.total_pendientes,
            tipo_terminacion=resumen.tipo_terminacion,
            objetivos_omitidos=resumen.objetivos_omitidos,
            omitidos=[
                *(
                    {"modulo": r.modulo, **omitido}
                    for r in resultados
                    for omitido in r.omitidos
                ),
                *(no_soportados or []),
            ],
            fuera_de_la_corrida=fuera_de_la_corrida,
        )
        resumen.run_id = rutas.run_id
        resumen.carpeta = str(rutas.carpeta)
        _explicar(rutas, resumen, perfil, configuracion, tracker, ia)

    if resumen.run_id is not None and almacen.existe():
        huellas_objetivos = huellas_de_objetivos(ruta)
        # La spec de cada objetivo es la del plan del módulo (completa aunque en Humo se
        # haya probado un solo caso) con el perfil con que se creó (#75).
        guardadas = {
            (plan["modulo"], contrato["objetivo"]): (
                contrato,
                plan["perfiles"].get(contrato["objetivo"]),
            )
            for plan in planes_specs
            for contrato in plan["contratos"]
        }
        for resultado in resultados:
            for objetivo in resultado.objetivos:
                if objetivo.contrato is None:
                    continue
                archivo = None
                if objetivo.decision == "accept" and objetivo.codigo:
                    spec_id = id_de_spec(resultado.modulo, objetivo.objetivo)
                    archivo = nombre_prueba(spec_id)
                    almacen.guardar_prueba_aprobada(archivo, objetivo.codigo)
                elif objetivo.decision == "bug_detectado" and objetivo.codigo:
                    try:
                        almacen.guardar_evidencia_bug(
                            objetivo.contrato, objetivo.codigo, resumen.run_id
                        )
                    except (OSError, ErrorAlmacen) as error:
                        mensaje = (
                            f"Se detectó un bug en {objetivo.objetivo}, pero no se pudo "
                            "guardar su evidencia. El resultado se conserva y la "
                            "corrida continúa; revisa el espacio y los permisos de la carpeta."
                        )
                        _registro.warning("%s (%s)", mensaje, error)
                        if al_aviso is not None:
                            al_aviso(mensaje)
                huella = huellas_objetivos.get((resultado.modulo, objetivo.objetivo))
                contrato, perfil_spec = guardadas.get(
                    (resultado.modulo, objetivo.objetivo), (objetivo.contrato, None)
                )
                if contrato is not None and contracts.es_planner_valido(contrato):
                    almacen.guardar_spec(
                        contrato,
                        resumen.run_id,
                        archivo,
                        huella_objetivo=huella,
                        perfil=perfil_spec,
                        reutilizacion=(reutilizacion or {}).get(
                            (resultado.modulo, objetivo.objetivo)
                        ),
                    )
        registros = []
        for plan in planes_specs:
            guardado = almacen.guardar_plan_modulo(
                plan["modulo"],
                plan["huella"],
                plan["contratos"],
                resumen.run_id,
                plan["accion"],
                perfiles=plan["perfiles"],
                reutilizacion={
                    c["objetivo"]: reutilizacion[(plan["modulo"], c["objetivo"])]
                    for c in plan["contratos"]
                    if (plan["modulo"], c["objetivo"]) in reutilizacion
                }
                if reutilizacion is not None
                else None,
            )
            registros.append(
                {
                    "modulo": guardado["modulo"],
                    "huella": guardado["huella"],
                    "run_origen": guardado["run_origen"],
                    "estado": guardado["ultima_accion"],
                }
            )
        if registros:
            try:
                almacen.registrar_specs_run(resumen.run_id, registros)
            except ErrorAlmacen as error:
                _registro.warning(
                    "No se pudo registrar las specs en la corrida %s: %s",
                    resumen.run_id,
                    error,
                )
    _cerrar_run(almacen, resumen, tipos)


def _spec_de_modulo(
    modulo: dict[str, Any],
    contratos: list[dict[str, Any]],
    preparado: _ModuloPreparado,
    perfil: str,
) -> dict[str, Any] | None:
    """Spec del módulo a guardar con los contratos de esta corrida, o None si no hay.

    Conserva los contratos guardados de los objetivos que no se eligieron y el perfil
    con que se creó cada uno (#75).
    """
    perfiles = preparado.perfiles
    if preparado.accion == "reutilizado":
        # En Humo se probó un solo caso, pero la spec guardada sigue completa; solo se
        # actualiza la marca Profundizar de esta corrida.
        contratos = [
            {**preparado.completos.get(c["objetivo"], c), "critical": c["critical"]}
            for c in contratos
        ]
    else:
        perfiles.update({c["objetivo"]: perfil for c in contratos})
    if contratos and preparado.plan_guardado is not None:
        contratos = _combinar_plan(preparado.plan_guardado["contratos"], contratos)
    validos = [c for c in contratos if contracts.es_planner_valido(c)]
    if not validos:
        return None
    return {
        "modulo": modulo["ruta"],
        "huella": modulo["huella"],
        "contratos": validos,
        "accion": preparado.accion,
        "perfiles": {
            c["objetivo"]: perfiles[c["objetivo"]]
            for c in validos
            if c["objetivo"] in perfiles
        },
    }


def _objetivos_de(modulo: dict[str, Any], adaptador: Any = None) -> set[str]:
    """Funciones y endpoints planificables que la selección dejó en el módulo.

    Un endpoint sin ruta resuelta no se planifica (el Planner lo omite), así que no
    cuenta como faltante en la spec. Tampoco una función que el adaptador declara no
    ejecutable (#301): no fuerza replanificar y una spec antigua no la reutiliza.
    """
    funciones = {
        f["nombre"]
        for f in modulo.get("funciones") or []
        if not f.get("solo_integracion")  # #245: solo sirve para derivar la integración
        and not (adaptador and adaptador.motivo_funcion_no_planificable(f))
    }
    endpoints = {
        e["objetivo"]
        for e in modulo.get("endpoints") or []
        if e.get("objetivo") and e.get("resuelta", True)
    }
    integraciones = {i["objetivo"] for i in modulo.get("integraciones") or []}
    return funciones | endpoints | integraciones


def _combinar_plan(
    guardados: list[dict[str, Any]], nuevos: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Plan a guardar cuando la huella no cambió.

    Los contratos de esta corrida reemplazan a los guardados del mismo objetivo; los
    de objetivos que no se eligieron se conservan para reutilizarlos más adelante.
    """
    por_objetivo = {c["objetivo"]: c for c in nuevos}
    combinado = [por_objetivo.pop(c["objetivo"], c) for c in guardados]
    return [*combinado, *por_objetivo.values()]


def _existe_plan_modulo(almacen: AlmacenProyecto, modulo: str) -> bool:
    """Distingue la primera generación de una regeneración por cambio de huella."""
    try:
        almacen.leer_plan_modulo(modulo)
    except ErrorAlmacen:
        return False
    return True


def metas_de(configuracion: Any) -> dict[str, Any]:
    """Metas de la carta (`[umbrales]`) y tope de gasto por corrida de config.toml."""
    umbrales = configuracion.umbrales
    metas: dict[str, Any] = {
        "pass_rate_min": umbrales.pass_rate_min,
        "cobertura_lineas_min": umbrales.cobertura_lineas_min,
        "iteraciones_promedio_max": umbrales.iteraciones_promedio_max,
        "tope_por_corrida_usd": configuracion.presupuesto.tope_por_corrida_usd,
    }
    tope_tokens = getattr(configuracion.presupuesto, "max_tokens_por_corrida", None)
    if tope_tokens is not None:
        metas["tope_tokens_por_corrida"] = tope_tokens
    return metas


def _con_fuente(ruta: Path, modulo: dict[str, Any]) -> dict[str, Any]:
    """Agrega el código del módulo si tiene endpoints: el Planner recorta sus rutas."""
    if not modulo.get("endpoints"):
        return modulo
    try:
        fuente = (ruta / modulo["ruta"]).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return modulo
    return {**modulo, "fuente": fuente}


@dataclass(frozen=True)
class _ContextoIA:
    """Lo que el Explicador con IA (#166) necesita de la corrida además de la config."""

    claves: FuenteClaves | None
    simulado: bool
    cancelado: Callable[[], bool] | None = None
    #: Docstring de cada objetivo por `(modulo, objetivo)`, del análisis estático.
    docstrings: dict[tuple[str, str], str | None] = field(default_factory=dict)


def _docstrings(
    modulos: list[dict[str, Any]],
) -> dict[tuple[str, str], str | None]:
    """Docstring de cada función y endpoint analizado, por `(modulo, objetivo)`."""
    docstrings: dict[tuple[str, str], str | None] = {}
    for modulo in modulos:
        for funcion in modulo.get("funciones") or []:
            docstrings[(modulo["ruta"], funcion["nombre"])] = funcion.get("docstring")
        for endpoint in modulo.get("endpoints") or []:
            docstrings[(modulo["ruta"], endpoint["objetivo"])] = endpoint.get(
                "docstring"
            )
    return docstrings


def _explicar(
    rutas: RutasCorrida,
    resumen: ResumenCorrida,
    perfil: str,
    configuracion: Any,
    tracker: TokenTracker | None = None,
    ia: _ContextoIA | None = None,
) -> None:
    """Explicaciones de los hallazgos en `explicaciones.json` (HU-32, ADR-008).

    Lee los results.json y detalle.json ya escritos y no toca nada más: si el
    Explicador falla, se registra en el log y la corrida termina igual. Se omite en
    una corrida cancelada, en el perfil Humo o si está desactivado en `config.toml`.
    Con `modo = "ia"` (#166) cada explicación la redacta el LLM, la plantilla queda
    de respaldo y sus tokens se suman a log.json, results.json y el resumen.
    """
    explicador = getattr(configuracion, "explicador", None)
    if (
        resumen.cancelada
        or perfil == PERFIL_HUMO
        or (explicador is not None and not explicador.activo)
    ):
        return
    try:
        results = json.loads(rutas.results.read_text(encoding="utf-8"))
        detalle = None
        if rutas.detalle is not None and rutas.detalle.is_file():
            detalle = json.loads(rutas.detalle.read_text(encoding="utf-8"))
        llamadas_antes = len(tracker.llamadas) if tracker is not None else 0
        redactor = _redactor_ia(explicador, configuracion, tracker, ia, resumen)
        resultado = explicar_corrida(
            results, detalle, redactor, ia.docstrings if ia is not None else None
        )
        for motivo in resultado.respaldos:
            _registro.warning(
                "Explicación con plantilla en la corrida %s: %s", resumen.run_id, motivo
            )
        for motivo in resultado.descartadas:
            _registro.warning(
                "Explicación descartada en la corrida %s: %s", resumen.run_id, motivo
            )
        escribir_explicaciones(rutas.carpeta, resultado.datos)
        if tracker is not None and len(tracker.llamadas) > llamadas_antes:
            actualizar_consumo(rutas, tracker)
            resumen.tokens = tracker.total_tokens
            resumen.tokens_reales = tracker.total_tokens_reales
            resumen.tokens_estimados = tracker.total_tokens_estimados
            resumen.costo_usd = round(tracker.total_costo_usd, 8)
    except Exception as error:  # noqa: BLE001 — el Explicador nunca tumba la corrida
        _registro.warning(
            "El Explicador falló en la corrida %s: %s", resumen.run_id, error
        )


def _redactor_ia(
    explicador: Any,
    configuracion: Any,
    tracker: TokenTracker | None,
    ia: _ContextoIA | None,
    resumen: ResumenCorrida,
) -> RedactorIA | None:
    """El redactor con IA si `modo = "ia"`; None (plantillas) si no se puede usar.

    Sin clave o sin URL del proveedor se usa la plantilla y el motivo va al log.
    """
    if (
        explicador is None
        or explicador.modo != "ia"
        or explicador.precio is None
        or tracker is None
        or ia is None
    ):
        return None
    try:
        cliente = crear_cliente(
            explicador.precio,
            ia.claves,
            simulado=ia.simulado,
            timeout_s=explicador.tiempo_maximo_s,
        )
    except ConfiguracionLLMIncompleta as error:
        _registro.warning(
            "El Explicador usa la plantilla en la corrida %s: %s",
            resumen.run_id,
            error,
        )
        return None
    presupuesto = configuracion.presupuesto
    return RedactorIA(
        cliente,
        tracker,
        explicador.precio,
        tiempo_maximo_s=explicador.tiempo_maximo_s,
        max_tokens=getattr(presupuesto, "max_tokens_por_corrida", None),
        tope_usd=getattr(presupuesto, "tope_por_corrida_usd", None),
        es_simulado=ia.simulado,
        cancelado=ia.cancelado,
    )


def _cerrar_run(
    almacen: AlmacenProyecto,
    resumen: ResumenCorrida,
    tipos: list[str] | None = None,
) -> None:
    """Marca el `run.json` como terminado. Si no se puede, la corrida no se pierde."""
    if resumen.run_id is None or not almacen.existe():
        return
    try:
        almacen.finalizar_run(
            resumen.run_id,
            resumen.estado,
            pasaron=resumen.aceptadas,
            fallaron=resumen.bugs_detectados
            + resumen.estancadas
            + resumen.sin_veredicto
            + resumen.requieren_corrida_nueva,
            tipos_prueba=tipos or ["funcion"],
            duracion_s=resumen.duracion_s,
            total_seleccionados=resumen.total_seleccionados,
            total_elegibles=resumen.total_elegibles,
            total_procesados=resumen.total_procesados,
            total_pendientes=resumen.total_pendientes,
            objetivos_omitidos=resumen.objetivos_omitidos,
            tipo_terminacion=resumen.tipo_terminacion,
            motivo=resumen.motivo,
        )
    except Exception as error:  # noqa: BLE001 — run.json dañado: no es motivo de fallo
        _registro.warning(
            "No se pudo cerrar el run.json de %s: %s", resumen.run_id, error
        )


def _texto_error(error: Exception) -> str:
    if isinstance(error, ErrorCorrida):
        return str(error)
    return f"{type(error).__name__}: {error}"
