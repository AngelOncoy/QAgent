"""Contexto Java estático y acotado para regresión inferida (#292, ADR-018)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from tree_sitter import Node

from qagent.analysis.inferencia import ContextoInferencia, indice_llamadores
from qagent.lenguajes.treesitter import obtener_parser
from qagent.recursos import recursos_actuales

MAX_ARCHIVOS = 300
MAX_BYTES_ARCHIVO = 200_000
MAX_BYTES_TOTAL = 4_000_000
MAX_FUENTES = 3
MAX_RUTAS_TESTS = 20_000
_SUFIJOS_TEST = ("Test", "Tests", "IT", "TestCase")
_CLASES = {
    "class_declaration",
    "interface_declaration",
    "record_declaration",
    "enum_declaration",
}
_IGNORADOS = {"target", "build", "dist", "node_modules", "venv", "env", "__pycache__"}
_NO_DETERMINISTAS = {
    "System.currentTimeMillis",
    "System.nanoTime",
    "System.getenv",
    "System.getProperty",
    "Math.random",
    "Instant.now",
    "LocalDate.now",
    "LocalDateTime.now",
    "OffsetDateTime.now",
    "ZonedDateTime.now",
    "UUID.randomUUID",
}


def _texto(nodo: Node | None) -> str:
    return nodo.text.decode("utf-8") if nodo else ""


def _recorrer(nodo: Node):
    yield nodo
    for hijo in nodo.named_children:
        yield from _recorrer(hijo)


def _metodos(raiz: Node, prefijo: str = "") -> dict[str, Node]:
    """Identifica métodos por clase y firma, sin entrar en cuerpos locales."""
    from qagent.lenguajes.java_firmas import indexar_metodos

    return {prefijo + n: m for n, m in indexar_metodos(raiz).items()}


class ProveedorInferenciaJava:
    """Lee fuentes y pruebas con índices perezosos, sin compilar ni ejecutar Java."""

    def __init__(
        self,
        raiz: str | os.PathLike[str],
        modulos: list[dict[str, Any]],
        max_caracteres: int = 6000,
    ) -> None:
        self.raiz = Path(raiz).resolve()
        self.max_caracteres = max(0, max_caracteres)
        self.funciones = {
            (m["ruta"], f["nombre"]): f for m in modulos for f in m.get("funciones", [])
        }
        self.llamadores = indice_llamadores(modulos)
        self._archivos: dict[str, Node | None] = {}
        self._bytes = 0
        self._tests: list[tuple[str, Node]] | None = None
        self._rutas: list[str] | None = None
        self._indices: dict[str, dict[str, Node]] = {}
        self.ultimo_limite: str | None = None

    def _limite(self, mensaje: str) -> None:
        self.ultimo_limite = mensaje
        if (registro := recursos_actuales()) is not None:
            registro.registrar("limites_inferencia_alcanzados")
            registro.fijar("ultimo_limite_inferencia", mensaje)

    def _leer(self, relativa: str, prioritario: bool = False) -> Node | None:
        """Lee y analiza un archivo; el tope de cantidad solo frena el barrido general.

        `prioritario` es para lo que se pide por nombre (el módulo objetivo, sus
        llamadores y el test homónimo de su clase): son pocos y no deben quedar fuera
        porque el barrido de tests ya agotó el tope de archivos. El tope de bytes vale
        para todos.
        """
        if relativa in self._archivos:
            return self._archivos[relativa]
        if (
            not prioritario and len(self._archivos) >= MAX_ARCHIVOS
        ) or self._bytes >= MAX_BYTES_TOTAL:
            self._limite("tope de archivos o bytes totales de evidencia estática Java")
            return None
        self._archivos[relativa] = None
        try:
            ruta = self.raiz / relativa
            if ruta.suffix != ".java" or not ruta.resolve().is_relative_to(self.raiz):
                return None
            if any(p.is_symlink() for p in (ruta, *ruta.parents) if p != self.raiz):
                return None
            disponible = min(MAX_BYTES_ARCHIVO, MAX_BYTES_TOTAL - self._bytes)
            with ruta.open("rb") as archivo:
                contenido = archivo.read(disponible + 1)
            self._bytes += len(contenido)
            if len(contenido) > disponible:
                self._limite(
                    "tope de bytes por archivo o bytes totales de evidencia estática Java"
                )
                return None
            fuente = (
                contenido.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            )
            raiz = obtener_parser("java").parse(fuente.encode("utf-8")).root_node
            if raiz.has_error:
                return None
            self._archivos[relativa] = raiz
            return raiz
        except (OSError, ValueError, UnicodeError, RecursionError):
            return None

    def _metodo(self, modulo: str, nombre: str) -> Node | None:
        raiz = self._leer(modulo, prioritario=True)
        if raiz is None:
            return None
        if modulo not in self._indices:
            self._indices[modulo] = _metodos(raiz)
        return self._indices[modulo].get(nombre)

    def contexto(self, modulo: str, nombre: str) -> ContextoInferencia | None:
        """Entrega evidencia de un objetivo analizado; omite cuerpos ausentes o excesivos."""
        self.ultimo_limite = None
        try:
            return self._contexto(modulo, nombre)
        except (OSError, ValueError, RecursionError):
            return None

    def _contexto(self, modulo: str, nombre: str) -> ContextoInferencia | None:
        funcion = self.funciones.get((modulo, nombre))
        if not funcion or funcion.get("docstring"):
            return None
        metodo = self._metodo(modulo, nombre)
        if metodo is None or metodo.child_by_field_name("body") is None:
            return None
        codigo = _texto(metodo)
        if len(codigo) > self.max_caracteres:
            self._limite("tope de caracteres del contexto de inferencia Java")
            return None
        raiz = self._leer(modulo, prioritario=True)
        imports_estaticos = {
            _texto(n).removeprefix("import static ").removesuffix(";").strip()
            for n in raiz.named_children
            if n.type == "import_declaration" and _texto(n).startswith("import static ")
        }
        for nodo in _recorrer(metodo):
            if nodo.type == "method_invocation":
                objeto = _texto(nodo.child_by_field_name("object"))
                nombre_llamada = _texto(nodo.child_by_field_name("name"))
                llamada = objeto + "." + nombre_llamada
                importada_no_determinista = not objeto and any(
                    (
                        i.endswith("." + c)
                        or (
                            i.endswith(".*")
                            and i[:-1].endswith(c.rsplit(".", 1)[0] + ".")
                        )
                    )
                    and nombre_llamada == c.rsplit(".", 1)[1]
                    for i in imports_estaticos
                    for c in _NO_DETERMINISTAS
                )
                if (
                    llamada in _NO_DETERMINISTAS
                    or any(llamada.endswith("." + c) for c in _NO_DETERMINISTAS)
                    or importada_no_determinista
                ):
                    return None
            if nodo.type == "object_creation_expression" and _texto(
                nodo.child_by_field_name("type")
            ).rsplit(".", 1)[-1] in {
                "Random",
                "SecureRandom",
                "Socket",
                "URL",
                "FileInputStream",
                "FileOutputStream",
                "ProcessBuilder",
            }:
                return None
        dependencias, simbolos = [], []
        for referencia in (funcion.get("llama_a") or [])[:8]:
            ruta, _, objetivo = referencia.partition("::")
            destino = self.funciones.get((ruta, objetivo))
            if destino:
                resumen = f"{referencia}: {destino.get('firma', '')} {destino.get('docstring') or ''}"
                if len(resumen) <= 1000:
                    dependencias.append(resumen)
                    simbolos.append(referencia)
        llamadores = []
        for referencia in self.llamadores.get(f"{modulo}::{nombre}", [])[:MAX_FUENTES]:
            ruta, _, objetivo = referencia.partition("::")
            nodo = self._metodo(ruta, objetivo)
            if nodo is not None and len(_texto(nodo)) <= 1500:
                llamadores.append((referencia, _texto(nodo)))
        tests = self._tests_de(modulo, nombre)
        while True:
            contexto = ContextoInferencia(
                modulo,
                nombre,
                codigo,
                tuple(dependencias),
                tuple(llamadores),
                tuple(tests),
                tuple(simbolos),
            )
            if (
                len(json.dumps(contexto.a_dict(), ensure_ascii=False))
                <= self.max_caracteres
            ):
                return contexto
            if tests:
                tests.pop()
            elif llamadores:
                llamadores.pop()
            elif dependencias:
                dependencias.pop()
                simbolos.pop()
            else:
                self._limite("tope de caracteres del contexto de inferencia Java")
                return None

    def _rutas_tests(self) -> list[str]:
        """Lista, sin leerlos, los `.java` bajo `src/test/java/` en orden estable."""
        if self._rutas is not None:
            return self._rutas
        self._rutas = []
        for carpeta, subcarpetas, archivos in os.walk(self.raiz, followlinks=False):
            subcarpetas[:] = sorted(
                d
                for d in subcarpetas
                if not d.startswith(".")
                and d not in _IGNORADOS
                and not (Path(carpeta) / d).is_symlink()
            )
            for nombre in sorted(archivos):
                if not nombre.endswith(".java"):
                    continue
                relativa = (Path(carpeta) / nombre).relative_to(self.raiz).as_posix()
                if "/src/test/java/" not in "/" + relativa:
                    continue
                if len(self._rutas) >= MAX_RUTAS_TESTS:
                    self._limite(
                        "tope de archivos de pruebas listados (evidencia Java)"
                    )
                    return self._rutas
                self._rutas.append(relativa)
        return self._rutas

    def _cargar_tests(self) -> list[tuple[str, Node]]:
        """Barrido general, acotado por MAX_ARCHIVOS, para tests con otro nombre."""
        if self._tests is not None:
            return self._tests
        self._tests = []
        for examinados, relativa in enumerate(self._rutas_tests(), start=1):
            if examinados > MAX_ARCHIVOS or self._bytes >= MAX_BYTES_TOTAL:
                self._limite(
                    "tope de archivos de pruebas o bytes totales de evidencia estática Java"
                )
                break
            raiz = self._leer(relativa)
            if raiz is not None:
                self._tests.append((relativa, raiz))
        return self._tests

    def _tests_homonimos(self, clase_raiz: str) -> list[tuple[str, Node]]:
        """Tests con el nombre de la clase (`XTest`, `XTests`, `XIT`, `TestX`).

        Se buscan por nombre antes del barrido general: en repositorios con cientos
        de tests, el de la propia clase puede quedar más allá del tope alfabético.
        """
        nombres = {clase_raiz + s + ".java" for s in _SUFIJOS_TEST}
        nombres.add("Test" + clase_raiz + ".java")
        encontrados = []
        for relativa in self._rutas_tests():
            if relativa.rsplit("/", 1)[-1] not in nombres:
                continue
            raiz = self._leer(relativa, prioritario=True)
            if raiz is not None:
                encontrados.append((relativa, raiz))
            if len(encontrados) >= MAX_FUENTES:
                break
        return encontrados

    def _candidatos(self, clase_raiz: str):
        """Primero los tests homónimos; el barrido general solo si hace falta."""
        vistos = set()
        for ruta, raiz in self._tests_homonimos(clase_raiz):
            vistos.add(ruta)
            yield ruta, raiz
        for ruta, raiz in self._cargar_tests():
            if ruta not in vistos:
                yield ruta, raiz

    def _tests_de(self, modulo: str, objetivo: str) -> list[tuple[str, str]]:
        fuente = self._leer(modulo, prioritario=True)
        paquete = _paquete(fuente)
        clase, metodo = objetivo.partition("(")[0].rsplit(".", 1)
        completo = paquete + "." + clase if paquete else clase
        if modulo not in self._indices:
            self._indices[modulo] = _metodos(fuente)
        modelo = _ModeloModulo(paquete, _clases(fuente), self._indices[modulo])
        resultado = []
        for ruta, raiz in self._candidatos(clase.split(".")[0]):
            imports = [
                _texto(n).removeprefix("import ").removesuffix(";").strip()
                for n in raiz.named_children
                if n.type == "import_declaration"
            ]
            metodos_test = _metodos(raiz)
            estatico = any(
                i in {f"static {completo}.{metodo}", f"static {completo}.*"}
                for i in imports
            ) and not any(n.rsplit(".", 1)[-1] == metodo for n in metodos_test)
            tipos = _TiposEnTest(modelo, _paquete(raiz), imports)
            campos = tipos.variables(_campos(raiz))
            for nombre, nodo in metodos_test.items():
                if not _es_test(nodo):
                    continue
                variables = tipos.variables(
                    [
                        n
                        for n in _recorrer(nodo)
                        if n.type == "local_variable_declaration"
                    ],
                    campos,
                )
                invoca = False
                for llamada in _recorrer(nodo):
                    if (
                        llamada.type != "method_invocation"
                        or _texto(llamada.child_by_field_name("name")) != metodo
                    ):
                        continue
                    objeto = llamada.child_by_field_name("object")
                    if (objeto is None and estatico) or (
                        objeto is not None and tipos.de(objeto, variables) == clase
                    ):
                        invoca = True
                        break
                if invoca and len(_texto(nodo)) <= 1500:
                    resultado.append((f"{ruta}::{nombre}", _texto(nodo)))
                    if len(resultado) >= MAX_FUENTES:
                        return resultado
        return resultado


def _paquete(raiz: Node | None) -> str:
    if raiz is None:
        return ""
    return next(
        (
            _texto(n.named_children[-1])
            for n in raiz.named_children
            if n.type == "package_declaration"
        ),
        "",
    )


def _clases(raiz: Node) -> frozenset[str]:
    """Clases declaradas en el archivo con su nombre relativo (`A`, `A.B`)."""
    nombres = []

    def visitar(contenedor: Node, prefijo: str = "") -> None:
        for clase in contenedor.named_children:
            if clase.type not in _CLASES:
                continue
            nombre = prefijo + _texto(clase.child_by_field_name("name"))
            nombres.append(nombre)
            cuerpo = clase.child_by_field_name("body")
            if cuerpo is not None:
                visitar(cuerpo, nombre + ".")

    visitar(raiz)
    return frozenset(nombres)


def _campos(raiz: Node) -> list[Node]:
    """Declaraciones de campos de las clases del archivo, sin entrar en métodos."""
    encontrados = []

    def visitar(contenedor: Node) -> None:
        for clase in contenedor.named_children:
            if clase.type not in _CLASES:
                continue
            cuerpo = clase.child_by_field_name("body")
            if cuerpo is None:
                continue
            encontrados.extend(
                n for n in cuerpo.named_children if n.type == "field_declaration"
            )
            visitar(cuerpo)

    visitar(raiz)
    return encontrados


def _es_test(metodo: Node) -> bool:
    modificadores = next(
        (n for n in metodo.named_children if n.type == "modifiers"), None
    )
    return modificadores is not None and any(
        _texto(n.child_by_field_name("name")).rsplit(".", 1)[-1]
        in {"Test", "ParameterizedTest", "RepeatedTest"}
        for n in modificadores.named_children
        if n.type in {"annotation", "marker_annotation"}
    )


def _sin_genericos(tipo: str) -> str:
    return re.sub(r"<.*>", "", tipo).replace(" ", "")


class _ModeloModulo:
    """Clases del módulo objetivo y el tipo que devuelve cada uno de sus métodos."""

    def __init__(self, paquete: str, clases: frozenset[str], indice: dict) -> None:
        self.paquete = paquete
        self.clases = clases
        self.retornos: dict[tuple[str, str], set[str]] = {}
        for clave, nodo in indice.items():
            dueno, _, nombre = clave.partition("(")[0].rpartition(".")
            tipo = _sin_genericos(_texto(nodo.child_by_field_name("type")))
            self.retornos.setdefault((dueno, nombre), set()).add(tipo)

    def retorno(self, dueno: str, metodo: str) -> str | None:
        """Clase del módulo que devuelve `dueno.metodo`, si es única y conocida."""
        tipos = self.retornos.get((dueno, metodo))
        if not tipos or len(tipos) != 1:
            return None  # sobrecargas con retornos distintos: no se adivina
        tipo = next(iter(tipos))
        if self.paquete and tipo.startswith(self.paquete + "."):
            tipo = tipo[len(self.paquete) + 1 :]
        partes = dueno.split(".")
        for i in range(len(partes), -1, -1):  # ámbito léxico: de adentro hacia afuera
            candidato = ".".join([*partes[:i], tipo])
            if candidato in self.clases:
                return candidato
        return None


class _TiposEnTest:
    """Resuelve, en un archivo de test, qué expresiones son de una clase del módulo.

    Solo reconoce lo que se ve sin compilar: nombres visibles por paquete o import,
    variables y campos con tipo declarado (o `var` con `new`), `new X()`, casts y
    llamadas encadenadas cuyo retorno es una clase del mismo módulo. Lo demás queda
    sin tipo y no se atribuye.
    """

    def __init__(self, modelo: _ModeloModulo, paquete_test: str, imports: list[str]):
        self.modelo = modelo
        normales = [i for i in imports if not i.startswith("static ")]
        prefijo = modelo.paquete + "." if modelo.paquete else ""
        self.visibles: dict[str, str] = {}
        for clase in modelo.clases:
            if "." not in clase:
                ajenas = [
                    i
                    for i in normales
                    if i.rsplit(".", 1)[-1] == clase and i != prefijo + clase
                ]
                if prefijo + clase in normales or (
                    paquete_test == modelo.paquete and not ajenas
                ):
                    self.visibles[clase] = clase
            else:
                padre, _, simple = clase.rpartition(".")
                if prefijo + clase in normales or prefijo + padre + ".*" in normales:
                    self.visibles.setdefault(simple, clase)

    def clase(self, texto: str) -> str | None:
        """Clase del módulo nombrada por un tipo escrito en el test."""
        texto = _sin_genericos(texto)
        prefijo = self.modelo.paquete + "." if self.modelo.paquete else ""
        if prefijo and texto.startswith(prefijo):
            relativa = texto[len(prefijo) :]
        else:
            primera, punto, resto = texto.partition(".")
            base = self.visibles.get(primera)
            if base is None:
                return None
            relativa = base + punto + resto
        return relativa if relativa in self.modelo.clases else None

    def variables(
        self, declaraciones: list[Node], base: dict[str, str | None] | None = None
    ) -> dict[str, str | None]:
        """Tipo (clase del módulo o None) de cada nombre declarado; repetidos, None."""
        tipos = dict(base or {})
        locales: set[str] = set()
        for declaracion in declaraciones:
            escrito = _texto(declaracion.child_by_field_name("type"))
            for variable in declaracion.named_children:
                if variable.type != "variable_declarator":
                    continue
                nombre = _texto(variable.child_by_field_name("name"))
                if escrito == "var":
                    tipo = self.de(variable.child_by_field_name("value"), tipos)
                else:
                    tipo = self.clase(escrito)
                tipos[nombre] = None if nombre in locales else tipo
                locales.add(nombre)
        return tipos

    def de(
        self, expresion: Node | None, variables: dict[str, str | None]
    ) -> str | None:
        """Clase del módulo de una expresión, o None si no se puede saber."""
        if expresion is None:
            return None
        tipo = expresion.type
        if tipo == "identifier":
            nombre = _texto(expresion)
            return variables[nombre] if nombre in variables else self.clase(nombre)
        if tipo in {"field_access", "scoped_identifier", "type_identifier"}:
            return self.clase(_texto(expresion))
        if tipo == "object_creation_expression":
            if expresion.child_by_field_name("object") is not None:
                return None  # externo.new Interna(): no se resuelve
            return self.clase(_texto(expresion.child_by_field_name("type")))
        if tipo == "cast_expression":
            return self.clase(_texto(expresion.child_by_field_name("type")))
        if tipo == "parenthesized_expression" and expresion.named_children:
            return self.de(expresion.named_children[0], variables)
        if tipo == "method_invocation":
            dueno = self.de(expresion.child_by_field_name("object"), variables)
            if dueno is None:
                return None
            return self.modelo.retorno(
                dueno, _texto(expresion.child_by_field_name("name"))
            )
        return None
