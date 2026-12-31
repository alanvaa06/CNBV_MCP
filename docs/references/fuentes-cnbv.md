# Fuentes de la CNBV

Qué publica la CNBV, dónde y con qué trampas. Todo se comprobó contra los servidores en diciembre de 2026, salvo lo
marcado como **supuesto**.

## Acceso

- `*.cnbv.gob.mx` no envía su certificado intermedio (GlobalSign). Los navegadores lo completan solos; Python no. El
  paquete lo incluye y lo suma a los certificados del sistema: la verificación nunca se apaga. Si la CNBV cambia de
  autoridad, `CNBV_CERTIFICADOS` acepta otro archivo PEM.
- El cortafuegos de `www.cnbv.gob.mx` responde 403 a varios parámetros normales de SharePoint (`$select`, `$orderby`).
  Se piden las listas completas y se ordenan aquí.
- La primera visita a STIV tarda cerca de 8 s; las siguientes, décimas de segundo.

## Archivos masivos

`https://portafolioinfdoctos.cnbv.gob.mx/Documentacion/minfo/`: ZIP y CSV de los que se alimentan los tableros del
Portafolio. No hay índice público; las rutas están en `datos/catalogo.py` y `datos/tablas.py`.

| Familia | Contenido | Conjuntos |
|---|---|---|
| `analisis` | Estados financieros, indicadores y operación; catálogo de cuentas vigente | 15 |
| `series` | Historia larga, homologada entre cambios de criterio contable | 6 |
| `reporte` | Reportes regulatorios R04, R06, R10, R12, R13 | 44 |
| `credito` | Cartera comercial, de consumo y de vivienda, por acreditado y crédito | 12 |
| `genero`, `reclamaciones` | Productos por sexo; reclamaciones | 9 |

**Unidades.** Los archivos no las declaran. Los montos están en pesos: el activo de BBVA de octubre de 2026
(3,995,477,017,349.58) es idéntico en `banca_multiple.series` y `banca_multiple.analisis`, y los reportes R04 llaman
`importe_pesos` a su columna. Las razones vienen **en por ciento** en `analisis` y **en proporción** (1 = 100 %) en `series`.
La unidad de cada concepto se deduce de su clave, su tema y su nombre (`datos/lectura.py`): es una **inferencia**.

**Naturaleza.** El estado de resultados se acumula desde enero. Se comprobó en los 57 conjuntos: lo marcado como
acumulado vale en enero 1/12 de lo de diciembre, se duplica en febrero y va a la mitad en junio; los saldos no. `flujo_mensual` lo convierte a lo de cada mes, y deja
nulo el mes cuyo anterior falta.

**Claves.** CASFIM de seis dígitos; los tres primeros son el sector (`040012`: banca múltiple, BBVA). Las claves de una
a tres cifras son agregados que calcula la CNBV y nunca se mezclan con instituciones.

**Codificación.** Unos archivos vienen en UTF-8 y otros en Latin-1, a veces dentro del mismo ZIP.

**Repetidos.** Algunas llaves aparecen varias veces:

| Conjunto | Llaves repetidas | Trato |
|---|---|---|
| `banca_multiple.analisis`, `.capitalizacion`; `banca_desarrollo.analisis`; `fondos_fomento.analisis`; `grupos.analisis`; `itf.analisis`, `.r10` | desgloses de un mismo total | se suman, si son montos o conteos |
| `uniones_credito.analisis` (1,578), `socap.analisis` (58), `banca_multiple.r06a_611` (24) | cifras que se contradicen | valor nulo, y ambas cifras en `publicados` |

**Otras rarezas**

- Enero de 2022 (IFRS 9) cambia el catálogo de cuentas de `analisis`; `series` ya viene homologado.
- Hay conceptos en los catálogos que nunca traen valores; el paquete dice hasta cuándo tiene datos cada uno.
- `banca_multiple.capitalizacion` trae 8 valores sin institución: se conservan, pero no se atribuyen a nadie.
- Los archivos por municipio suman menos que los demás: el comercial, 4.6 % en octubre de 2026; el de consumo, 10 % en
  agosto. La CNBV no explica la diferencia. El de vivienda sí cuadra.
- `acreditados` no se suma entre bancos ni productos: una persona cuenta en cada uno.
- Los datos de instituciones de tecnología financiera terminan en diciembre de 2023.
- La captación de SOFIPOS de junio de 2026 en `genero.ahorro_popular_captacion` parece errónea en el origen; se
  entrega como viene.

## Emisoras: STIV

`https://stivconsultasexternas.cnbv.gob.mx/`: aplicación ASP.NET WebForms con controles DevExpress. Se consulta como lo
haría el navegador, con el estado de la página y sus llamadas parciales (`emisoras/formularios.py`).

- `ConsultaInformacionEmisoras.aspx`: envíos al público, de 20 en 20. `Detalle.aspx`: ficha y adjuntos.
- Reportes trimestrales y anuales de la mayoría de las emisoras: ZIP con XBRL. Bancos y grupos financieros entregan PDF.
- Las taxonomías están en `https://taxonomiasxbrl.cnbv.gob.mx`. Se compilan y guardan en el primer uso; no se
  redistribuyen, por la licencia de la Fundación IFRS.
- `ConsultaSolicitudes.aspx` tiene un control contra robots. No se usa.
- Las fichas traen domicilios, teléfonos y directivos. No se leen.

## Normatividad

Bibliotecas de SharePoint de `https://www.cnbv.gob.mx`: `Normatividad` (116 documentos vigentes), `Resoluciones
Modificatorias` (623) y `Anexos` (501), en PDF.

- El texto compilado marca con números al inicio de cada párrafo las reformas que lo tocaron; la lista está al final,
  bajo «Referencias». El paquete convierte cada marca en su resolución y su fecha.
- La fecha de versión es la de la reforma más reciente que cita el documento. Es una **inferencia**: la CNBV no la
  publica como dato.

## Registro

- Padrón `https://pes.cnbv.gob.mx`: 5,414 entidades en una sola página, y una ficha por entidad.
  Las claves de las instituciones coinciden con las de los datos, salvo cuatro SOFOMES con datos vigentes que no están en
  el padrón (068025, 068069, 068074 y 068078).
- Sanciones `https://sanciones.cnbv.gob.mx/data/sanciones.json`: 8,325, de mayo de 2017 a junio de 2025. 179 no
  declaran monto y 209 no dicen a quién; se reportan así.

## Publicaciones y glosario

Portafolio de Información, `https://portafolioinfo.cnbv.gob.mx`: 3,961 archivos (7.9 GB) en Excel y PDF, y un glosario
de 749 renglones que se reducen a 400 términos distintos.

Solo se leen las bibliotecas de publicaciones. El sitio también deja ver listas internas de contactos y solicitudes que
podrían tener datos personales: el paquete no las consulta.

## Cuadres comprobados

- **Contra el archivo original.** Un lector distinto al del paquete (PyArrow) contó los renglones y sumó los valores de
  cada uno de los 86 conjuntos. Coinciden con lo guardado, salvo los subtotales que el paquete descarta a propósito
  para no sumar dos veces.
- **Contra los totales de la CNBV.** La suma de instituciones es igual al total del sector en todos los meses de banca
  múltiple (311), banca de desarrollo (189), SOFOMES (176), casas de bolsa (130) y SOFIPOS (118).
- **Entre archivos.** El crédito comercial de octubre de 2026 suma 7,221.8 mil millones por tipo de cartera y crédito a
  crédito; el de vivienda, 1,605.9 en los tres archivos que lo publican; el de consumo de agosto, 2,401.7 en los dos
  que no desglosan municipio.
