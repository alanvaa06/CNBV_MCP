<p align="center">
  <img src="assets/banner.svg" alt="CNBV MCP: datos financieros y regulación de México, como herramientas para modelos de IA" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licencia-MIT-1FA878" alt="Licencia MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%20a%203.13-12343A?logo=python&logoColor=white" alt="Python 3.11 a 3.13">
  <a href="https://modelcontextprotocol.io/"><img src="https://img.shields.io/badge/Model%20Context%20Protocol-servidor-12343A" alt="Servidor Model Context Protocol"></a>
</p>

La información pública de la [CNBV](https://www.gob.mx/cnbv) (Comisión Nacional Bancaria y de Valores) en un paquete de
Python, una API REST y un servidor [MCP](https://modelcontextprotocol.io/) para asistentes de IA. Los tres usan la misma
lógica y dan la misma respuesta.

*Public data from Mexico's banking and securities regulator as a Python package, a REST API and an MCP server.*

## Qué incluye

| | Contenido |
|---|---|
| **Datos financieros** | 86 conjuntos de 13 sectores, 196 millones de renglones: balances, resultados, capital, morosidad, reservas y crédito comercial, de consumo y de vivienda a detalle |
| **Emisoras** | Ficha, valores inscritos y envíos al público de más de mil emisoras; estados financieros y notas completos, leídos del XBRL |
| **Fondos de inversión** | 6,811 prospectos y documentos de información clave de unos 730 fondos |
| **Normatividad** | 116 leyes, disposiciones y circulares, por artículo, con sus 623 resoluciones y 501 anexos |
| **Registro** | 5,414 entidades supervisadas y 8,325 sanciones |
| **Publicaciones** | 3,961 boletines y reportes en Excel y PDF, y el glosario oficial |

Cada cifra trae su fuente, su unidad y su fecha. Lo que falta se reporta como faltante. Si la CNBV publica dos valores
distintos para lo mismo, el valor sale nulo y se muestran ambos.

## Instalar

Todavía no está en PyPI:

```bash
pip install "cnbv-mcp[todo] @ git+https://github.com/alanvaa06/CNBV_MCP"
```

Los extras son `api`, `mcp` y `pandas`; `todo` los incluye. Sin extras quedan el paquete y la línea de comandos.

## Usar

### Python

```python
from cnbv import CNBV

with CNBV() as cnbv:
    # Morosidad de dos bancos y del sistema, como DataFrame
    cnbv.datos.sincronizar("banca_multiple.series")
    serie = cnbv.datos.serie("banca_multiple.series", ["40200017"], ["BBVA", "Banorte", "sistema"], ultimos=12)
    serie.a_pandas()

    # Balance de Walmart de México, del XBRL que entregó a la CNBV
    cnbv.emisoras.reporte("WALMEX", trimestre="2026-2", estados=["210000"])

    # Un artículo, con las reformas que lo tocaron
    cnbv.normatividad.leer("CUB", "2 Bis 5")
```

### Línea de comandos

```bash
cnbv datos comparar banca_multiple.capitalizacion ICAP
```

```bash
cnbv normas buscar "coeficiente de cobertura de liquidez"
```

`cnbv --help` muestra todo. Con `--json` cada comando devuelve la respuesta completa.

### API REST

```bash
cnbv api
```

Documentación interactiva en `http://127.0.0.1:8000/docs`. Los errores siguen el RFC 9457.

### Servidor MCP

Para un cliente que arranca el servidor por su cuenta:

```json
{
  "mcpServers": {
    "cnbv": { "command": "cnbv", "args": ["mcp"] }
  }
}
```

Por HTTP: `cnbv mcp --transporte http`, en `http://127.0.0.1:8001/mcp`. Son 23 herramientas; para exponer menos,
`--superficies datos,normatividad`.

La API y el servidor MCP no piden contraseña. Por eso solo escuchan en el propio equipo; para publicarlos, ponles
delante un proxy con autenticación.

## Descargas y disco

Los datos se guardan en `~/.cnbv` y se consultan ahí. Lo que pesa hasta 25 MB se descarga al consultarlo; lo demás se
pide una vez:

```bash
cnbv sincronizar banca_multiple.analisis normatividad
```

`cnbv sincronizar --todo` descarga cerca de 2.7 GB, que ocupan 1.1 GB. Al repetirlo solo baja lo que la CNBV cambió.

| Variable | Omisión | Para qué |
|---|---|---|
| `CNBV_DIRECTORIO` | `~/.cnbv` | Dónde se guardan datos y caché |
| `CNBV_DESCARGA_AUTOMATICA_MB` | 25 | Tamaño máximo que se descarga sin pedirlo |
| `CNBV_SOLICITUDES_POR_SEGUNDO` | 8 | Ritmo máximo contra cada servidor de la CNBV |
| `CNBV_TIEMPO_ESPERA` | 60 | Segundos sin respuesta antes de abandonar |
| `CNBV_CERTIFICADOS` | | Certificados adicionales, si la CNBV cambia de autoridad |

## Límites que conviene conocer

- **Las unidades son inferidas.** Los archivos no las declaran. Se deducen de las claves y se comprobaron cruzando
  fuentes; el detalle está en [`docs/references/fuentes-cnbv.md`](docs/references/fuentes-cnbv.md).
- **Las emisoras y los fondos tardan más.** La primera consulta de cada uno toma unos 10 segundos, porque la CNBV los
  publica en páginas y no en archivos. Después sale de la caché.
- **Es para un equipo, no para un sitio público.** Un proceso de la API atiende unas 40 consultas por segundo.
- **Bancos y grupos financieros no entregan XBRL**, sino PDF. Sus cifras están en los conjuntos de datos.
- **La búsqueda de normas es por palabras**, no por significado. Funciona mejor con los términos de la regulación.
- **Las sanciones llegan a junio de 2025** y los datos de fintech a diciembre de 2023: hasta ahí publica la CNBV.
- Depende de páginas que la CNBV puede cambiar. Si el formato cambia, el paquete lo dice en vez de adivinar.

## Desarrollo

```bash
uv sync
```

```bash
uv run pytest
```

Las pruebas usan recortes de archivos reales y no tocan la red. `uv run pytest -m en_vivo` verifica contra los
servidores de la CNBV.

- [Arquitectura y decisiones](docs/references/arquitectura.md)
- [Fuentes de la CNBV, unidades y rarezas](docs/references/fuentes-cnbv.md)
- [Requerimientos](docs/prd/001-plataforma-datos-cnbv.md)

¿Encontraste una cifra que no cuadra? Abre un [issue](https://github.com/alanvaa06/CNBV_MCP/issues) con el conjunto, el
concepto y el periodo.

## Aviso

Proyecto independiente, sin afiliación con la CNBV ni respaldo de ella. No es asesoría financiera, legal ni de
inversión. Antes de tomar una decisión, verifica las cifras y los textos en la fuente oficial.

Código bajo licencia [MIT](LICENSE). La licencia cubre este repositorio, no la información que publica la CNBV.
