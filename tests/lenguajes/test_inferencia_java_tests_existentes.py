"""Los tests existentes llegan como evidencia aunque el repositorio sea grande.

Casos tomados de TheAlgorithms/Java: `MathBuilder.Builder.addIf` no recibía su test
(`MathBuilderTest`) porque la búsqueda se cortaba en 300 archivos, no reconocía clases
anidadas ni llamadas encadenadas (`new X.Builder(1).add(2).build().get()`).
"""

from pathlib import Path

import pytest

from qagent.lenguajes import JavaAdapter
from qagent.lenguajes.java_inferencia import ProveedorInferenciaJava

CALC = "src/main/java/demo/Calc.java"
FUENTE = """package demo;
public final class Calc {
    private final int total;
    private Calc(Builder b) { total = b.n; }
    public int valor() { return total; }
    public static class Builder {
        private int n;
        public Builder() { n = 0; }
        public Builder(int n) { this.n = n; }
        public Builder sumar(int x) { n += x; return this; }
        public Calc build() { return new Calc(this); }
    }
}
"""


def escribir(raiz: Path, ruta: str, codigo: str) -> None:
    archivo = raiz / ruta
    archivo.parent.mkdir(parents=True, exist_ok=True)
    archivo.write_text(codigo, encoding="utf-8")


def un_test(paquete: str, cuerpo: str, imports: str = "", clase: str = "CalcTest"):
    return (
        f"package {paquete}; {imports} import org.junit.jupiter.api.Test; "
        f"class {clase} {{ @Test void prueba() {{ {cuerpo} }} }}"
    )


def contexto(raiz: Path, objetivo: str, modulo: str = CALC):
    analisis = JavaAdapter().analizar(raiz)
    assert not analisis["errores"]
    return ProveedorInferenciaJava(raiz, analisis["modulos"]).contexto(modulo, objetivo)


def rutas_de_tests(raiz: Path, objetivo: str) -> list[str]:
    return [ruta for ruta, _ in contexto(raiz, objetivo).tests]


@pytest.fixture
def proyecto(tmp_path):
    escribir(tmp_path, CALC, FUENTE)
    return tmp_path


@pytest.mark.parametrize(
    "cuerpo",
    [
        "new Calc.Builder(1).sumar(2);",
        "Calc.Builder b = new Calc.Builder(); b.sumar(2);",
        "var b = new Calc.Builder(); b.sumar(2);",
        "new Calc.Builder(1).sumar(2).sumar(3);",
        "int r = new Calc.Builder().sumar(1).build().valor();",
    ],
)
def test_metodo_de_clase_anidada_recibe_su_test(proyecto, cuerpo):
    escribir(proyecto, "src/test/java/demo/CalcTest.java", un_test("demo", cuerpo))
    assert rutas_de_tests(proyecto, "Calc.Builder.sumar") == [
        "src/test/java/demo/CalcTest.java::CalcTest.prueba"
    ]


def test_llamada_encadenada_resuelve_el_retorno_de_la_clase(proyecto):
    escribir(
        proyecto,
        "src/test/java/demo/CalcTest.java",
        un_test("demo", "int r = new Calc.Builder(9).build().valor();"),
    )
    assert rutas_de_tests(proyecto, "Calc.valor") == [
        "src/test/java/demo/CalcTest.java::CalcTest.prueba"
    ]


def test_clase_anidada_importada_por_su_nombre_simple(proyecto):
    escribir(
        proyecto,
        "src/test/java/otro/UsoTest.java",
        un_test(
            "otro", "new Builder().sumar(4);", "import demo.Calc.Builder;", "UsoTest"
        ),
    )
    assert rutas_de_tests(proyecto, "Calc.Builder.sumar") == [
        "src/test/java/otro/UsoTest.java::UsoTest.prueba"
    ]


@pytest.mark.parametrize(
    "cuerpo,imports",
    [
        # Otra clase con el mismo nombre importada: no es la del proyecto.
        ("new Calc.Builder().sumar(1);", "import ajeno.Calc;"),
        # Receptor desconocido: no se adivina su tipo.
        ("fabrica().sumar(1);", ""),
        # Un método de otra clase con el mismo nombre no cuenta.
        ("new StringBuilder().sumar(1);", ""),
    ],
)
def test_no_atribuye_llamadas_que_no_son_del_metodo(proyecto, cuerpo, imports):
    escribir(
        proyecto, "src/test/java/demo/CalcTest.java", un_test("demo", cuerpo, imports)
    )
    assert rutas_de_tests(proyecto, "Calc.Builder.sumar") == []


def test_el_tope_de_archivos_no_oculta_el_test_de_la_clase(proyecto, monkeypatch):
    monkeypatch.setattr("qagent.lenguajes.java_inferencia.MAX_ARCHIVOS", 5)
    for i in range(20):
        escribir(
            proyecto,
            f"src/test/java/aaa/Relleno{i:02d}Test.java",
            un_test("aaa", "int x = 1;", clase=f"Relleno{i:02d}Test"),
        )
    escribir(
        proyecto,
        "src/test/java/demo/zz/CalcTest.java",
        un_test("demo.zz", "new Calc.Builder(1).sumar(2);", "import demo.Calc;"),
    )
    assert rutas_de_tests(proyecto, "Calc.Builder.sumar") == [
        "src/test/java/demo/zz/CalcTest.java::CalcTest.prueba"
    ]


def test_el_tope_de_archivos_no_impide_leer_otros_modulos(proyecto, monkeypatch):
    monkeypatch.setattr("qagent.lenguajes.java_inferencia.MAX_ARCHIVOS", 5)
    escribir(
        proyecto,
        "src/main/java/demo/Otra.java",
        "package demo; public class Otra { public static int tres() { return 3; } }",
    )
    for i in range(20):
        escribir(
            proyecto,
            f"src/test/java/aaa/Relleno{i:02d}Test.java",
            un_test("aaa", "int x = 1;", clase=f"Relleno{i:02d}Test"),
        )
    analisis = JavaAdapter().analizar(proyecto)
    p = ProveedorInferenciaJava(proyecto, analisis["modulos"])
    assert p.contexto(CALC, "Calc.Builder.sumar") is not None
    assert p.contexto("src/main/java/demo/Otra.java", "Otra.tres") is not None
