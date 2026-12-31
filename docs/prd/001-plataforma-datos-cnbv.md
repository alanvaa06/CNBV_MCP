# 001 · Plataforma de datos de la CNBV

**Estado:** implementado · **Entregables:** paquete Python `cnbv`, API REST, servidor MCP

## Problema

La CNBV publica información muy rica, pero repartida en ocho sistemas que no se hablan entre sí: archivos ZIP
con cientos de millones de renglones, un SharePoint, una aplicación WebForms de 2012, un padrón, un JSON de
sanciones y PDF de regulación. Cada uno usa claves, codificaciones y unidades distintas, y ninguno explica sus
trampas (un estado de resultados acumulado se lee como si fuera del mes; un índice viene en por ciento en un
archivo y en proporción en otro). Un analista tarda días; un modelo de lenguaje, sin ayuda, se equivoca.

## Usuarios

1. **Analista o científico de datos**: quiere `import cnbv` y un `DataFrame` correcto.
2. **Aplicación**: quiere HTTP con esquema estable, paginación y errores tipados.
3. **Modelo de lenguaje**: quiere pocas herramientas, respuestas acotadas y errores que digan qué intentar.

## Alcance

| Superficie | Contenido | Fuente |
|---|---|---|
| **Datos** | Situación financiera, resultados, capital, morosidad, reservas, operación y crédito a detalle de 13 sectores | Archivos masivos `minfo` |
| **Publicaciones** | Catálogo de boletines y series en Excel/PDF desde 1997, con lectura de hojas | Portafolio de Información |
| **Emisoras** | Emisoras, envíos al público, adjuntos, estados financieros XBRL y valores inscritos | STIV |
| **Fondos** | Prospectos y documentos de información clave de los fondos de inversión | STIV |
| **Normatividad** | Leyes, disposiciones, circulares, anexos y resoluciones; búsqueda y lectura por artículo | www.cnbv.gob.mx |
| **Registro** | Padrón de entidades supervisadas, sanciones y glosario | PES, Sanciones, Portafolio |

**Fuera de alcance:** servicios con autenticación, captcha o control antirrobots; tableros Power BI como fuente
de datos; datos de personas (teléfonos, directivos) que aparecen en fichas de emisoras; consejo de inversión.

## Requisitos

- **R1 Procedencia.** Toda cifra sale con fuente, URL y fecha de corte. Todo fragmento de norma, con documento,
  página y fecha del DOF.
- **R2 Faltantes explícitos.** Un dato no reportado es `null`; una combinación sin datos se lista aparte. Nada se
  rellena ni se interpola.
- **R3 Semántica visible.** Cada concepto declara unidad y naturaleza (saldo, flujo acumulado del ejercicio,
  indicador). Lo que la fuente no declara y se dedujo se documenta como tal.
- **R4 Contradicciones visibles.** Si la fuente publica dos valores para la misma clave y no son un desglose, no se
  elige uno: se devuelve `null` y los valores publicados.
- **R5 Respuestas acotadas.** Toda operación tiene un máximo documentado y dice cómo seguir.
- **R6 Errores accionables.** Código estable, mensaje y sugerencia, iguales en las tres interfaces.
- **R7 Seguridad.** TLS siempre verificado; solo dominios `*.cnbv.gob.mx`; sin SQL ni rutas del usuario; límites de
  tamaño en toda descarga.
- **R8 Buen ciudadano.** Ritmo limitado por servidor, caché, descargas condicionales y agente identificado.

## Criterios de aceptación

1. Una rueda (`wheel`) instalada en un entorno limpio permite usar paquete, API y MCP.
2. Pruebas unitarias y de contrato con muestras reales, sin red.
3. Pruebas en vivo contra cada fuente de la CNBV.
4. Un cliente HTTP y un cliente MCP reales completan los recorridos principales de punta a punta.
5. Los totales publicados cuadran: activo de BBVA igual en dos fuentes; suma de bancos igual al total del sistema.
