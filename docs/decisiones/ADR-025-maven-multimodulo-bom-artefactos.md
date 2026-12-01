# ADR-025: Ampliación Maven multimódulo para BOM y artefactos internos adicionales

- Fecha: 2026-11-30.
- Estado: Propuesta implementada para revisión mediante PR.
- Issue: #303. Épica histórica EP-12 (#174), sin reabrirla.
- Relacionados: ADR-007, ADR-008, ADR-009, ADR-017 (#290) y ADR-020 (#305).

## Contexto

La base de ADR-017 (#290) admite padres públicos o locales y reactores Maven
con dependencias internas `jar` sin `classifier`. Para evitar descargas imposibles
de artefactos que todavía no existen durante la preparación de la imagen Docker,
`contexto_dependencias` omitía esas dependencias internas en la copia usada para
`mvn dependency:go-offline`, pero rechazaba expresamente los BOM internos
(`type=pom`, `scope=import`) y cualquier dependencia interna con `classifier` o
`type` distinto de `jar`.

En proyectos Maven multimódulo reales es habitual declarar un BOM interno para
centralizar versiones, usar módulos agrupadores `pom` o compartir utilidades entre
módulos mediante `test-jar` (`classifier=tests`) o artefactos JAR clasificados
producidos en la fase `package`.

## Alcance de tipos y classifiers admitidos

Esta regla aplica exclusivamente a dependencias **internas** cuyas coordenadas
completas `(groupId, artifactId, version)` coinciden con un módulo del proyecto.
Las dependencias externas (incluidos BOM externos y artefactos nativos con
`classifier`) y otras versiones publicadas del mismo `groupId:artifactId` se
conservan intactas.

| Configuración de dependencia interna | Decisión | Requisito sobre el módulo destino | Tratamiento |
|---|---|---|---|
| `type=jar` (o por defecto), sin `classifier` | **Admitido** (ADR-017) | `packaging != pom` | Omitido solo en copia de descarga; compilado en el reactor offline. |
| `type=pom`, `scope=import` en `dependencyManagement`, sin `classifier` | **Admitido** | `packaging == pom` | Conservado en `<dependencyManagement>`; instalado en `/opt/qagent/m2` en orden topológico antes de `go-offline`. |
| `type=pom` en `dependencies` (`scope != import`), sin `classifier` | **Admitido** | `packaging == pom` | Conservado en `<dependencies>` tras instalar los `pom` en `/opt/qagent/m2`, para descargar sus dependencias externas transitivas. |
| `type=test-jar` (con `classifier` vacío o `tests`) | **Admitido** | `packaging != pom` | Omitido en copia de descarga; el productor conserva su `src/test/java` para compilar y empaquetar su `test-jar` con Surefire desactivado (`skip=true`). |
| `type=jar` (o por defecto) con `classifier` de empaquetado (`[A-Za-z0-9_.-]+`, excepto `sources`, `javadoc`, `test-sources`, `test-javadoc`) | **Admitido** | `packaging != pom` | Omitido en copia de descarga; los módulos previos requeridos se empaquetan e instalan en el repositorio local efímero del contenedor antes de probar el módulo elegido. |
| `sources`, `javadoc`, `test-sources`, `test-javadoc`, `war`, `ear`, `rar`, `ejb`, `ejb-client`, `zip`, `tar.gz`, `aar`, `apk` u otros tipos/classifiers | **No admitido** | — | Rechazo temprano y específico en inspección/preparación estática. |

## Decisión

### 1. Resolución estática y orden topológico

- `maven.py` resuelve coordenadas completas `(groupId, artifactId, version)`,
  herencia de `<parent>` local, perfiles activos, propiedades `-D` admitidas en
  `.mvn/maven.config` e importaciones de BOM internos en `<dependencyManagement>`.
- Se preservan intactos los descriptores originales en el proyecto y nunca se
  eliminan entradas de `<dependencyManagement>` en la copia de descarga, de modo
  que los BOM conservan todas sus versiones gestionadas para la etapa offline.
- Se rechazan de forma temprana y específica:
  - tipos o `classifier` internos fuera de la tabla admitida;
  - `scope=import` fuera de `dependencyManagement`, con `classifier` o con
    `type != pom`;
  - desajuste entre `type=pom`/`jar`/`test-jar` y el `<packaging>` del módulo
    interno;
  - ciclos entre padres locales, importaciones de BOM internos o dependencias
    entre módulos;
  - módulos declarados ausentes o coordenadas internas duplicadas.

### 2. Preparación de imagen Docker (paso 1, con red)

- Antes de `mvn dependency:go-offline dependency:resolve`, cuando el proyecto
  contiene BOM internos o dependencias internas `type=pom`, los descriptores con
  `packaging=pom` necesarios (padres locales, BOMs y agrupadores) se instalan en
  `/opt/qagent/m2` en orden topológico (padres y BOMs importados antes que sus
  consumidores) usando `mvn -f <pom> -N -DskipTests=true -Dmaven.test.skip=true -DskipITs=true install`.
- La etiqueta de caché de la imagen derivada (`etiqueta_para_dependencias`) usa
  los bytes originales de todos los `pom.xml` y `.mvn/maven.config` y actualiza la
  versión de la receta Maven (`v10`), invalidando imágenes previas al cambiar
  cualquier BOM o descriptor.

### 3. Construcción previa a IA y ejecución offline (paso 2, sin red)

- La comprobación de construcción previa a IA (ADR-020) mantiene `clean compile`
  con `-Dmaven.test.skip=true` cuando no hay artefactos internos clasificados ni
  `test-jar` requeridos en compilación de producción; cuando existen, ejecuta
  `clean package` sin ejecutar tests (`-DskipTests=true -DskipITs=true`),
  conservando `-Dmaven.test.skip=true` salvo que un `test-jar` participe en
  alcance no-`test`.
- En la ejecución de pruebas (`preparar_java` y `comando_java`) y mutación
  (`preparar_pit` y `ejecutar_pit`):
  - Solo los módulos previos productores de un `test-jar` requerido conservan su
    `src/test/java` en `.qagent-maven/` para compilar sus utilidades compartidas,
    manteniendo Surefire con `skip=true` y `failIfNoTests=false` para no
    ejecutar sus tests existentes.
  - Cuando el módulo seleccionado depende de un `test-jar` o de un artefacto
    interno con `classifier`, los módulos previos requeridos se empaquetan e
    instalan dentro de la copia desechable en `/work/proyecto/.qagent-m2`
    usando el repositorio encadenado de Maven 3.9
    (`-Dmaven.repo.local=/work/proyecto/.qagent-m2 -Dmaven.repo.local.tail=/opt/qagent/m2`),
    sin modificar `/opt/qagent/m2` ni el proyecto original y sin ejecutar los
    tests de otros módulos.
- Se añade `maven-install-plugin` a la receta base de Java (`calentamiento/pom.xml`)
  para garantizar su disponibilidad sin red en todos los entornos del sandbox.

## Límites

- No habilita Gradle ni credenciales para repositorios privados.
- No extiende la inferencia de esperados (ADR-018) a endpoints Spring.
- No certifica plugins de empaquetado ajenos incompatibles con JDK 25 o con
  requisitos fuera de la red bloqueada del paso 2.
