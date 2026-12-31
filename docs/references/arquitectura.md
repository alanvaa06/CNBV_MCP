# Arquitectura

```
            ┌───────────┐  ┌────────────┐  ┌─────────────┐
            │  Python   │  │  API REST  │  │ Servidor MCP│     interfaces: solo traducen
            └─────┬─────┘  └─────┬──────┘  └──────┬──────┘
                  └──────────────┼────────────────┘
                          ┌──────┴──────┐
                          │ cnbv.CNBV   │                        fachada: una sola lógica
                          └──────┬──────┘
   ┌──────────┬───────────┬──────┴─────┬─────────────┬──────────┐
 datos    publicaciones  emisoras   normatividad  registro   glosario      dominios
   │            │           │            │            │          │
 DuckDB +    SharePoint   STIV +      SQLite       PES,       SharePoint
 Parquet       + hojas    XBRL       FTS5/BM25   sanciones
   └──────────┴───────────┴──────┬─────┴─────────────┴──────────┘
                          ┌──────┴──────┐
                          │ transporte  │  TLS, ritmo, reintentos, caché, dominios permitidos
                          └─────────────┘
```

## Dos superficies, dos diseños de recuperación

**Datos numéricos.** La pregunta tiene respuesta exacta: concepto × institución × periodo. El modelo primero
resuelve claves (`buscar_conceptos`, `buscar_instituciones`) y después consulta. No hay búsqueda difusa sobre
cifras. Se guarda en Parquet ordenado y se consulta con DuckDB.

**Regulación.** La pregunta es textual y la respuesta es un pasaje. Cada documento se parte en artículos, se indexa
con BM25 sobre texto sin acentos y con raíces en español, y se devuelve un extracto con cita. Leer el artículo
completo es otra llamada.

## Decisiones

| Decisión | Por qué | Costo aceptado |
|---|---|---|
| Archivos masivos oficiales, no tableros ni Excel | Son la base de los tableros, con claves estables e historia completa | Descargar antes de consultar |
| Almacén local DuckDB + Parquet | 14 millones de renglones se consultan en milisegundos, sin servidor | Disco: de MB a pocos GB, según lo sincronizado |
| Leer ZIP por rangos HTTP | Varios ZIP traen un Excel redundante de cientos de MB; se baja solo el CSV necesario | Más solicitudes por archivo |
| BM25 en vez de vectores | Los términos regulatorios son literales, funciona sin modelo ni red y se explica solo | Peor con preguntas muy parafraseadas |
| Fachada síncrona | DuckDB, SQLite y los parsers son síncronos; FastAPI y el SDK de MCP la corren en hilos | No escala a miles de conexiones simultáneas |
| Nombres en español | El dominio, sus claves y sus usuarios lo están | Curva para quien no lo habla |
