# Recursos de prueba

Recortes de archivos reales de la CNBV, descargados en diciembre de 2026. Conservan su codificación, sus saltos de
línea y sus errores, porque eso es lo que se prueba. Se quitaron renglones y columnas de más, nunca se cambiaron valores.

| Carpeta | Origen | Qué se quitó |
|---|---|---|
| `series/`, `analisis/`, `tablas/` | Archivos masivos del Portafolio de Información | Casi todas las instituciones, conceptos y periodos |
| `stiv/` | Páginas de STIV sobre WALMEX, el fondo +TASA y los listados generales | Estado de la página, domicilios, teléfonos y nombres de funcionarios |
| `sitios/` | Bibliotecas de SharePoint, padrón y sanciones | Autores de los documentos y sanciones a personas físicas |

`xbrl/` es la excepción: es una taxonomía hecha a mano, con un reporte inventado. Las taxonomías reales no se
incluyen porque la Fundación IFRS limita su redistribución; el paquete las descarga del sitio de la CNBV.
