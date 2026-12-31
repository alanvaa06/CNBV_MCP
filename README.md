<p align="center">
  <img src="assets/banner.svg" alt="CNBV MCP: datos financieros y regulación de México, como herramientas para modelos de IA" width="100%">
</p>

<div align="center">

**Datos financieros y regulación pública de la CNBV, servidos como herramientas para asistentes de IA**

<a href="LICENSE"><img src="https://img.shields.io/badge/licencia-MIT-1FA878" alt="Licencia MIT"></a>
<img src="https://img.shields.io/badge/estado-en%20dise%C3%B1o-D9962B" alt="Estado: en diseño">
<img src="https://img.shields.io/badge/Python-tipado-12343A?logo=python&logoColor=white" alt="Python tipado">
<a href="https://modelcontextprotocol.io/"><img src="https://img.shields.io/badge/Model%20Context%20Protocol-servidor-12343A" alt="Servidor Model Context Protocol"></a>

[Por qué](#por-qué) · [Qué va a ofrecer](#qué-va-a-ofrecer) · [Cómo va a funcionar](#cómo-va-a-funcionar) · [Principios](#principios) · [Hoja de ruta](#hoja-de-ruta) · [Contribuir](#contribuir)

</div>

---

Servidor [MCP](https://modelcontextprotocol.io/) de código abierto para consultar, desde un asistente de IA, la información pública de la [CNBV](https://www.gob.mx/cnbv) (Comisión Nacional Bancaria y de Valores): datos financieros y regulación.

*Open-source MCP server for public financial data and regulation from Mexico's banking and securities regulator. Design stage, no release yet.*

> [!IMPORTANT]
> El proyecto está en diseño. Todavía no hay código ni paquete que instalar. Lo que sigue describe lo que vamos a construir.

## Por qué

La CNBV publica de manera periódica información financiera y operativa de las entidades que supervisa, en su [Portafolio de Información](https://portafolioinfo.cnbv.gob.mx/). Está pensada para que una persona navegue el portal y descargue archivos. Un modelo de IA necesita otra cosa: herramientas con entradas claras, respuestas acotadas y una fuente que se pueda revisar.

## Qué va a ofrecer

| | Datos financieros | Regulación |
|---|---|---|
| **Contenido** | Series y tablas de entidades supervisadas | Disposiciones y circulares |
| **Acceso** | Herramientas generadas a partir de un catálogo validado | Búsqueda y consulta de documentos |
| **Cada respuesta incluye** | Fuente y fecha de corte | Documento y fecha |

## Cómo va a funcionar

```mermaid
flowchart LR
    subgraph cnbv["Fuentes públicas de la CNBV"]
        datos["Datos financieros"]
        reg["Regulación"]
    end
    datos -->|"validar"| catalogo["Catálogo validado"]
    reg -->|"indexar"| indice["Índice de documentos"]
    catalogo --> tools["Herramientas dinámicas"]
    indice --> busqueda["Búsqueda y consulta"]
    tools --> servidor(["Servidor MCP"])
    busqueda --> servidor
    servidor -->|"cifra + fuente + fecha de corte"| cliente["Asistente de IA"]
```

Forma prevista de una respuesta de datos:

```json
{
  "indicador": "<nombre del indicador>",
  "entidad": "<institución>",
  "valor": "<cifra, o null si no existe>",
  "unidad": "<unidad>",
  "fecha_corte": "<AAAA-MM-DD>",
  "fuente": "<URL de la CNBV>"
}
```

## Principios

| Principio | En la práctica |
|---|---|
| **Ninguna cifra sin origen** | Cada dato lleva su fuente y su fecha de corte. |
| **Lo que falta, falta** | Un valor ausente se reporta como ausente; nunca se rellena en silencio. |
| **Pocas herramientas, bien nombradas** | El modelo debe poder elegir la correcta sin adivinar. |
| **Errores útiles** | Cada error le dice al modelo qué intentar después. |

## Hoja de ruta

- [ ] Mapear las fuentes de la CNBV: qué publica, en qué formato y con qué frecuencia
- [ ] Servidor base en Python con pruebas
- [ ] Datos financieros: catálogo y herramientas dinámicas
- [ ] Regulación: índice, búsqueda y consulta
- [ ] Primera versión instalable

## Contribuir

Es buen momento para influir en el diseño. Abre un [issue](https://github.com/alanvaa06/CNBV_MCP/issues) si:

- usas datos de la CNBV y quieres proponer una consulta que el servidor deba resolver;
- conoces detalles de sus archivos (formatos, unidades, cambios de metodología);
- quieres participar en el código.

Los requerimientos de producto viven en [`docs/prd/`](docs/prd/) y las instrucciones para trabajar con Claude Code en [`CLAUDE.md`](CLAUDE.md).

## Aviso

Proyecto independiente, sin afiliación con la CNBV ni respaldo de ella. No es asesoría financiera, legal ni de inversión. Antes de tomar una decisión, verifica las cifras y los textos en la fuente oficial.

## Licencia

Código bajo licencia [MIT](LICENSE). La licencia cubre este repositorio, no la información que publica la CNBV.

---

<div align="center">

Creado por **Alan Vazquez, CFA** ([@alanvaa06](https://github.com/alanvaa06))

</div>
