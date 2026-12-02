"""Explica en palabras simples por qué un objetivo terminó como terminó (#322).

Lee `planificacion.json` de la corrida y traduce sus códigos cerrados a frases para
la tarjeta «¿Por qué?» de Resultados y para el informe. No calcula ni decide nada:
solo traduce lo que la corrida ya guardó. Las corridas anteriores a #322 no tienen el
archivo y se ven igual que antes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from qagent.storage.registro import ARCHIVO_PLANIFICACION, CARPETA_RUNS

#: Por qué quedó fuera del plan, en palabras simples.
TEXTO_OMISION = {
    "no_ejecutable": "El proyecto o la función no se pueden ejecutar en el entorno aislado.",
    "sin_docstring": (
        "No tiene docstring y su firma y sus tipos no determinan un resultado "
        "que se pueda verificar."
    ),
    "sin_resultado_verificable": (
        "Su documentación no describe un resultado que se pueda verificar."
    ),
    "casos_triviales": (
        "Los casos propuestos no correspondían a su firma, así que no la probaban."
    ),
    "sin_oraculo": "Sus props no tienen tipos ni JSDoc que digan qué debe mostrar.",
    "ruta_sin_resolver": (
        "Su ruta final no se conoce sin ejecutar la aplicación, así que no se planificó."
    ),
    "rechazada_en_revision": "Los casos inferidos se rechazaron en la revisión.",
    "raiz_sin_contrato": (
        "La función que inicia la cadena no tiene un resultado verificable."
    ),
    "error_planner": "El Planner falló al planificarla.",
}

#: Por qué se descartó un caso, en pocas palabras.
TEXTO_DESCARTE = {
    "formato_invalido": "formato inválido",
    "objetivo_desconocido": "nombra algo que no está en el módulo",
    "objetivo_repetido": "objetivo repetido",
    "caso_repetido": "caso repetido",
    "caso_trivial": "no corresponde a la firma",
    "limite_sin_especificacion": "límite que la documentación no describe",
    "oraculo_no_respaldado": "su resultado no sale de la documentación ni de la evidencia",
    "sin_casos_validos": "no quedó ningún caso válido",
    "contrato_invalido": "el contrato no cumple su formato",
}


def leer_planificacion(raiz_proyecto: str | Path, run_id: str) -> dict[str, Any] | None:
    """planificacion.json de la corrida, o None si no existe o no se puede leer."""
    ruta = (
        Path(raiz_proyecto) / CARPETA_RUNS / Path(run_id).name / ARCHIVO_PLANIFICACION
    )
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return datos if isinstance(datos, dict) else None


def por_objetivo(
    planificacion: dict[str, Any] | None,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Registros de planificacion.json indexados por (módulo, objetivo)."""
    if not planificacion:
        return {}
    return {
        (o.get("modulo"), o.get("objetivo")): o
        for o in planificacion.get("objetivos") or []
        if isinstance(o, dict)
    }


def _cantidad(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _frase_evidencia(inferencia: dict[str, Any]) -> list[str]:
    """Qué evidencia recibió la inferencia y si faltó algo."""
    resultado = inferencia.get("resultado")
    tope = inferencia.get("tope")
    if resultado == "tope_funciones":
        return [
            (
                "No se intentó deducir su comportamiento: ya se había inferido el máximo "
                "de funciones por módulo."
            )
        ]
    if resultado == "sin_contexto":
        return [
            "No se pudo reunir su evidencia"
            + (f": se alcanzó un tope ({tope})." if tope else ".")
        ]
    if resultado == "respuesta_invalida":
        return ["La respuesta de la IA al deducir su comportamiento no se pudo leer."]
    referencias = inferencia.get("referencias") or []
    tests = sum(r.startswith("test_existente:") for r in referencias)
    llamadores = sum(r.startswith("llamador:") for r in referencias)
    dependencias = sum(r.startswith("dependencia:") for r in referencias)
    # Solo se nombra lo que hubo: «su código y 2 tests existentes».
    extras = [
        _cantidad(n, singular, plural)
        for n, singular, plural in (
            (llamadores, "función que la usa", "funciones que la usan"),
            (dependencias, "dependencia", "dependencias"),
            (tests, "test existente", "tests existentes"),
        )
        if n
    ]
    leido = ", ".join(["su código", *extras[:-1]]) + (
        f" y {extras[-1]}" if extras else ""
    )
    frases = [
        f"Para deducir su comportamiento se leyó {leido}."
        if extras
        else "Para deducir su comportamiento solo se leyó su código."
    ]
    if not tests:
        frases.append(
            "No llegó ningún test existente"
            + (f": se alcanzó un tope al buscarlos ({tope})." if tope else ".")
        )
    elif tope:
        frases.append(f"La evidencia quedó incompleta: se alcanzó un tope ({tope}).")
    if resultado == "sin_evidencia":
        propuestos = inferencia.get("casos_propuestos") or 0
        frases.append(
            "Con esa evidencia no se pudo respaldar ningún caso"
            + (
                f" ({_cantidad(propuestos, 'propuesto', 'propuestos')})."
                if propuestos
                else "."
            )
        )
    return frases


def explicar(registro: dict[str, Any] | None) -> dict[str, Any] | None:
    """Puntos en palabras simples, descartes y evidencia de un objetivo.

    Devuelve None si no hay nada que explicar más allá del motivo de siempre.
    """
    if not registro:
        return None
    puntos: list[str] = []
    omision = registro.get("omision") or {}
    if omision.get("codigo") in TEXTO_OMISION:
        puntos.append(TEXTO_OMISION[omision["codigo"]])
    inferencia = registro.get("inferencia")
    if inferencia:
        puntos.extend(_frase_evidencia(inferencia))
    descartes = [
        {
            "caso": d.get("caso"),
            "motivo": TEXTO_DESCARTE.get(d.get("codigo"), d.get("codigo") or ""),
            "detalle": d.get("motivo"),
        }
        for d in registro.get("descartes") or []
    ]
    if descartes:
        puntos.append(
            ("Se descartó " if len(descartes) == 1 else "Se descartaron ")
            + _cantidad(len(descartes), "caso propuesto", "casos propuestos")
            + "."
        )
    avisos = list(registro.get("avisos") or [])
    evidencia = list((inferencia or {}).get("referencias") or [])
    if not (puntos or avisos):
        return None
    return {
        "puntos": puntos,
        "descartes": descartes,
        "avisos": avisos,
        "evidencia": evidencia,
    }


def resumen_topes(planificacion: dict[str, Any] | None) -> str | None:
    """Frase para el informe: cuántas funciones tuvieron evidencia incompleta."""
    if not planificacion:
        return None
    topes = (planificacion.get("resumen") or {}).get("topes_inferencia") or 0
    if not topes:
        return None
    return (
        f"{_cantidad(topes, 'función', 'funciones')} sin docstring "
        f"{'tuvo' if topes == 1 else 'tuvieron'} evidencia incompleta al deducir "
        "su comportamiento porque se alcanzó un tope de lectura del proyecto."
    )
