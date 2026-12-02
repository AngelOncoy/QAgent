"""Traza de las decisiones del Planner por objetivo (#322).

Deja constancia de **por qué** cada objetivo terminó como terminó: qué casos se
descartaron y con qué motivo, qué avisos hubo, qué evidencia recibió la inferencia y
si se alcanzó algún tope. Es observabilidad para las personas: no decide nada, no
cambia el plan y nunca vuelve al Planner como contexto ni como evidencia (ADR-016).

Solo guarda motivos y referencias, nunca el código del usuario ni respuestas crudas de
la IA. Los motivos son códigos cerrados (`DESCARTES`, `OMISIONES`,
`RESULTADOS_INFERENCIA`) para que la interfaz y el informe los traduzcan y los cuenten.
"""

from __future__ import annotations

import copy
from typing import Any

#: Por qué se descartó un caso u objetivo propuesto por la IA.
DESCARTES = frozenset(
    {
        "formato_invalido",  # no es un objeto JSON o no cumple el schema
        "objetivo_desconocido",  # la IA nombró algo que no está en el módulo
        "objetivo_repetido",
        "caso_repetido",
        "caso_trivial",  # no corresponde a la firma: no prueba nada (#138)
        "limite_sin_especificacion",  # límite que la especificación no describe (#76)
        "oraculo_no_respaldado",  # el resultado no sale de la fuente declarada
        "sin_casos_validos",
        "contrato_invalido",
    }
)

#: Por qué un objetivo quedó fuera del plan.
OMISIONES = frozenset(
    {
        "no_ejecutable",  # el adaptador demuestra que no se puede ejecutar (#301)
        "sin_docstring",  # sin docstring/Javadoc y sin resultado deducible
        "sin_resultado_verificable",  # documentado, pero sin resultado verificable
        "casos_triviales",  # solo hubo casos que no corresponden a la firma
        "sin_oraculo",  # componente sin props tipadas ni JSDoc (#171)
        "ruta_sin_resolver",
        "rechazada_en_revision",  # la persona no aceptó el contrato inferido
        "raiz_sin_contrato",  # integración cuya raíz no tiene contrato (#245)
        "error_planner",  # error recuperable del Planner (FIX-02)
    }
)

#: Cómo terminó la inferencia de una función sin docstring (#275, #292).
RESULTADOS_INFERENCIA = frozenset(
    {
        "inferida",  # se aceptaron casos inferidos
        "sin_evidencia",  # la IA no pudo respaldar ningún caso con la evidencia
        "sin_contexto",  # no se pudo armar el contexto (tope, sin cuerpo, no determinista)
        "tope_funciones",  # ya se infirió el máximo de funciones del módulo
        "respuesta_invalida",  # la respuesta de la IA no se pudo leer
    }
)

#: Topes de tamaño: un repositorio grande no debe producir un archivo enorme.
MAX_DESCARTES_POR_OBJETIVO = 20
MAX_AVISOS_POR_OBJETIVO = 10
MAX_REFERENCIAS = 20
MAX_TEXTO = 300


def recortar(texto: Any) -> str:
    """Texto de un motivo, acotado a `MAX_TEXTO` caracteres."""
    texto = str(texto)
    return texto if len(texto) <= MAX_TEXTO else texto[: MAX_TEXTO - 1] + "…"


class TrazaPlanificacion:
    """Registros por objetivo de una llamada al Planner."""

    def __init__(self) -> None:
        self._registros: dict[str, dict[str, Any]] = {}
        #: Descartes que no se pueden atribuir a un objetivo (p. ej. JSON suelto).
        self.generales: list[dict[str, Any]] = []

    def _registro(self, objetivo: str) -> dict[str, Any]:
        return self._registros.setdefault(
            objetivo, {"objetivo": objetivo, "descartes": [], "avisos": []}
        )

    def descarte(
        self,
        objetivo: Any,
        codigo: str,
        motivo: Any,
        caso: Any = None,
    ) -> None:
        """Anota un caso u objetivo descartado con su código cerrado y su motivo."""
        if codigo not in DESCARTES:
            raise ValueError(f"código de descarte desconocido: {codigo!r}")
        entrada: dict[str, Any] = {"codigo": codigo, "motivo": recortar(motivo)}
        if caso is not None:
            entrada["caso"] = recortar(caso)
        if not isinstance(objetivo, str) or not objetivo:
            if len(self.generales) < MAX_DESCARTES_POR_OBJETIVO:
                self.generales.append(entrada)
            return
        descartes = self._registro(objetivo)["descartes"]
        if len(descartes) < MAX_DESCARTES_POR_OBJETIVO:
            descartes.append(entrada)

    def aviso(self, objetivo: Any, texto: Any) -> None:
        """Anota un aviso del Planner sobre un objetivo."""
        if not isinstance(objetivo, str) or not objetivo:
            return
        avisos = self._registro(objetivo)["avisos"]
        if len(avisos) < MAX_AVISOS_POR_OBJETIVO:
            avisos.append(recortar(texto))

    def omision(self, objetivo: str, codigo: str) -> None:
        """Anota por qué el objetivo quedó fuera del plan (el texto se fija al final)."""
        if codigo not in OMISIONES:
            raise ValueError(f"código de omisión desconocido: {codigo!r}")
        self._registro(objetivo)["omision"] = {"codigo": codigo}

    def inferencia(self, objetivo: str, resultado: str, **datos: Any) -> None:
        """Anota cómo terminó la inferencia y qué evidencia recibió.

        Datos admitidos: `referencias` (lista de referencias citables), `tope`
        (texto del tope alcanzado), `casos_propuestos` y `casos_aceptados`.
        """
        if resultado not in RESULTADOS_INFERENCIA:
            raise ValueError(f"resultado de inferencia desconocido: {resultado!r}")
        registro = self._registro(objetivo).setdefault("inferencia", {})
        registro["resultado"] = resultado
        if "referencias" in datos:
            registro["referencias"] = sorted(recortar(r) for r in datos["referencias"])[
                :MAX_REFERENCIAS
            ]
        if datos.get("tope"):
            registro["tope"] = recortar(datos["tope"])
        for clave in ("casos_propuestos", "casos_aceptados"):
            if clave in datos:
                registro[clave] = int(datos[clave])

    def registros(self, omitidas: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """Copia de los registros, con el motivo final de cada objetivo omitido.

        `omitidas` es `PlannerAgent.omitidas` (objetivo -> motivo final): el texto se
        toma al final porque la inferencia lo completa después de la omisión.
        """
        resultado = []
        omitidas = omitidas or {}
        for objetivo, motivo in omitidas.items():
            self._registro(objetivo).setdefault(
                "omision", {"codigo": "sin_resultado_verificable"}
            )["motivo"] = recortar(motivo)
        for objetivo, registro in self._registros.items():
            copia = copy.deepcopy(registro)
            if objetivo not in omitidas:
                copia.pop("omision", None)  # luego se infirió: ya no está omitido
            resultado.append(copia)
        return resultado
