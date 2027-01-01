"""Consulta de los conjuntos de datos."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from typing import Any, TypeVar

import duckdb

from cnbv.configuracion import Configuracion
from cnbv.datos.almacen import Almacen, Manifiesto
from cnbv.datos.catalogo import SERIES, Conjunto, ConjuntoSeries, ConjuntoTabla
from cnbv.datos.ingesta import sincronizar
from cnbv.datos.modelos import (
    Comparacion,
    Concepto,
    ConjuntoDetalle,
    ConjuntoResumen,
    DescripcionCampo,
    EstadoSincronizacion,
    Institucion,
    ListaConceptos,
    ListaInstituciones,
    PosicionInstitucion,
    Punto,
    ResultadoSeries,
    ResultadoTabla,
    Serie,
    TemaConjunto,
)
from cnbv.datos.tablas import TABLAS
from cnbv.errores import DatosNoSincronizados, LimiteExcedido, NoEncontrado, ParametroInvalido
from cnbv.modelos import Fuente, Pagina
from cnbv.periodos import escribir_periodo, leer_periodo
from cnbv.sectores import sector as buscar_sector
from cnbv.texto import buscar, esencia, normalizar, parecidos
from cnbv.transporte import Transporte

_TODOS: tuple[Conjunto, ...] = (*SERIES, *TABLAS)
CONJUNTOS = {c.id: c for c in _TODOS}
ACUMULADO = "acumulado_en_el_ejercicio"

_Clave = TypeVar("_Clave", Concepto, Institucion)
_SIN_DESCRIPCION = "Sin descripción en el catálogo de la CNBV"
_SIN_NOMBRE = "Sin nombre en el catálogo de la CNBV"
_GENERICOS = re.compile(
    r"\b(banco|banca|casa de bolsa|casa de cambio|grupo financiero|financiera|mexico|sa|sofipo|sofom)\b"
)
_NOTA_CONFLICTO = (
    "La CNBV publica dos o más valores distintos para una misma clave. Ahí el valor es null y `publicados` los trae"
    " todos."
)
_SISTEMA = frozenset({"sistema", "total", "total sistema", "total del sistema"})


@dataclass(frozen=True, slots=True)
class _Catalogo:
    conceptos: dict[str, Concepto]
    instituciones: dict[str, Institucion]


class Datos:
    """Series y tablas financieras de los sectores supervisados."""

    def __init__(self, configuracion: Configuracion, transporte: Transporte) -> None:
        self._configuracion = configuracion
        self._transporte = transporte
        self._almacen = Almacen(configuracion.directorio)
        self._con = duckdb.connect(config={"autoinstall_known_extensions": False})
        self._sincronizando: dict[str, threading.Lock] = {id_: threading.Lock() for id_ in CONJUNTOS}
        self._catalogo = lru_cache(maxsize=32)(self._leer_catalogo)
        self._valores = lru_cache(maxsize=512)(self._leer_valores)
        self._ultimos = lru_cache(maxsize=512)(self._leer_ultimos)

    # ── catálogo ──

    def conjuntos(
        self, *, sector: str | None = None, familia: str | None = None, texto: str | None = None
    ) -> list[ConjuntoResumen]:
        """Conjuntos disponibles, estén o no en disco."""
        elegidos: Iterable[Conjunto] = CONJUNTOS.values()
        if sector:
            clave = buscar_sector(sector).clave
            elegidos = [c for c in elegidos if c.sector == clave]
        if familia:
            familias = sorted({c.familia for c in CONJUNTOS.values()})
            if familia not in familias:
                raise ParametroInvalido(
                    f"No existe la familia {familia!r}.", sugerencia=f"Usa una de: {', '.join(familias)}."
                )
            elegidos = [c for c in elegidos if c.familia == familia]
        if texto:
            elegidos = buscar(texto, elegidos, lambda c: f"{c.titulo} {c.descripcion} {c.id.replace('_', ' ')}")
        return [self._resumen(c, self._almacen.manifiesto(c.id)) for c in elegidos]

    def conjunto(self, id_: str) -> ConjuntoDetalle:
        """Todo lo que hace falta saber para consultar un conjunto."""
        c = _definicion(id_)
        manifiesto = self._almacen.manifiesto(c.id)
        detalle: dict[str, Any] = self._resumen(c, manifiesto).model_dump()
        detalle["notas"] = list(c.notas)
        if manifiesto and manifiesto.conflictos:
            detalle["notas"].append(_NOTA_CONFLICTO)
        if isinstance(c, ConjuntoSeries):
            detalle |= {
                "tipos_saldo": dict(c.tipos_saldo),
                "tipo_saldo_omision": c.tipo_saldo_omision,
                "dimensiones": [DescripcionCampo(nombre=n, descripcion=d) for n, d in c.dimensiones.items()],
            }
        else:
            detalle |= {
                "dimensiones": [DescripcionCampo(nombre=d.nombre, descripcion=d.descripcion) for d in c.dimensiones],
                "medidas": _medidas(c),
            }
        if manifiesto:
            detalle |= {
                "renglones": manifiesto.renglones,
                "conflictos": manifiesto.conflictos,
                "advertencias": manifiesto.advertencias,
                "fuentes": _fuentes(c, manifiesto),
            }
            if isinstance(c, ConjuntoSeries):
                temas: dict[tuple[str, str, str], int] = {}
                for concepto in self._catalogo(manifiesto.id, manifiesto.version).conceptos.values():
                    llave = (concepto.tema, concepto.unidad, concepto.naturaleza)
                    temas[llave] = temas.get(llave, 0) + 1
                detalle["temas"] = [
                    TemaConjunto(tema=t, unidad=u, naturaleza=n, conceptos=k) for (t, u, n), k in temas.items()
                ]
        else:
            detalle["fuentes"] = [Fuente(nombre=c.titulo, url=u) for u in dict.fromkeys(a.url for a in c.archivos)]
        return ConjuntoDetalle(**detalle)

    def _resumen(self, c: Conjunto, manifiesto: Manifiesto | None) -> ConjuntoResumen:
        return ConjuntoResumen(
            id=c.id,
            titulo=c.titulo,
            descripcion=c.descripcion,
            familia=c.familia,
            tipo="series" if isinstance(c, ConjuntoSeries) else "tabla",
            sector=buscar_sector(c.sector).id if c.sector else None,
            periodicidad=c.periodicidad,
            descarga_mb=c.descarga_mb,
            en_disco=manifiesto is not None,
            periodo_inicial=escribir_periodo(manifiesto.periodo_inicial) if manifiesto else None,
            periodo_final=escribir_periodo(manifiesto.periodo_final) if manifiesto else None,
        )

    # ── descarga ──

    def sincronizar(self, id_: str, *, forzar: bool = False) -> EstadoSincronizacion:
        """Descarga la versión vigente de un conjunto. Si no cambió, no baja nada."""
        c = _definicion(id_)
        with self._sincronizando[c.id]:
            manifiesto, nuevo = sincronizar(c, self._almacen, self._transporte, forzar=forzar)
        return EstadoSincronizacion(
            id=c.id,
            actualizado=nuevo,
            renglones=manifiesto.renglones,
            periodo_inicial=escribir_periodo(manifiesto.periodo_inicial),
            periodo_final=escribir_periodo(manifiesto.periodo_final),
            sincronizado=manifiesto.sincronizado,
            advertencias=manifiesto.advertencias,
        )

    def borrar(self, id_: str) -> bool:
        """Quita un conjunto del disco."""
        c = _definicion(id_)
        with self._sincronizando[c.id]:
            return self._almacen.borrar(c.id)

    def archivo(self, id_: str, tabla: str = "datos") -> Path:
        """Ruta del Parquet: `datos`, `conceptos` o `instituciones`. Para leerlo completo con otra herramienta."""
        c = _definicion(id_)
        tablas = ("datos", "conceptos", "instituciones") if isinstance(c, ConjuntoSeries) else ("datos",)
        if tabla not in tablas:
            raise ParametroInvalido(f"{c.id} no tiene la tabla {tabla!r}.", sugerencia=f"Usa: {', '.join(tablas)}.")
        return self._almacen.ruta(self._manifiesto(c), tabla)

    def _manifiesto(self, c: Conjunto) -> Manifiesto:
        if manifiesto := self._almacen.manifiesto(c.id):
            return manifiesto
        if c.descarga_mb <= self._configuracion.descarga_automatica_mb:
            self.sincronizar(c.id)
            return self._manifiesto(c)
        raise DatosNoSincronizados(
            f"El conjunto {c.id} todavía no está en este equipo (descarga de unos {c.descarga_mb:g} MB).",
            sugerencia=f"Sincronízalo primero: `cnbv sincronizar {c.id}`.",
            detalles={"conjunto": c.id, "descarga_mb": c.descarga_mb},
        )

    # ── series ──

    def conceptos(
        self, id_: str, texto: str | None = None, *, tema: str | None = None, limite: int = 50, desplazamiento: int = 0
    ) -> ListaConceptos:
        """Busca conceptos por palabras. Sin texto, los lista en el orden de la CNBV."""
        c, manifiesto = self._series(id_)
        elementos = list(self._catalogo(c.id, manifiesto.version).conceptos.values())
        if tema:
            propios = [e for e in elementos if normalizar(tema) in normalizar(e.tema)]
            if not propios:
                temas = ", ".join(dict.fromkeys(e.tema for e in elementos))
                raise ParametroInvalido(f"{c.id} no tiene el tema {tema!r}.", sugerencia=f"Usa uno de: {temas}.")
            elementos = propios
        if texto:
            elementos = _buscar_conceptos(texto, elementos)
        return ListaConceptos(
            conjunto=c.id,
            conceptos=elementos[desplazamiento : desplazamiento + limite],
            pagina=_pagina(len(elementos), desplazamiento, limite),
        )

    def instituciones(
        self, id_: str, texto: str | None = None, *, limite: int = 100, desplazamiento: int = 0
    ) -> ListaInstituciones:
        """Instituciones de un conjunto, incluidos los agregados que publica la CNBV."""
        c, manifiesto = self._series(id_)
        elementos = list(self._catalogo(c.id, manifiesto.version).instituciones.values())
        if texto:
            elementos = buscar(texto, elementos, lambda e: f"{e.nombre} {e.id}")
        return ListaInstituciones(
            conjunto=c.id,
            instituciones=elementos[desplazamiento : desplazamiento + limite],
            pagina=_pagina(len(elementos), desplazamiento, limite),
        )

    def serie(
        self,
        id_: str,
        conceptos: str | Sequence[str],
        instituciones: str | Sequence[str],
        *,
        desde: str | int | None = None,
        hasta: str | int | None = None,
        ultimos: int | None = None,
        tipo_saldo: str | None = None,
        flujo_mensual: bool = False,
        maximo_puntos: int = 200_000,
    ) -> ResultadoSeries:
        """Series de tiempo de uno o varios conceptos e instituciones.

        Conceptos e instituciones se piden por clave, o por nombre si no hay ambigüedad. `ultimos` limita a los
        periodos más recientes. `flujo_mensual` convierte los resultados, que vienen acumulados desde enero, en lo
        que corresponde a cada periodo. Lo que no es acumulado se entrega igual y una nota lo dice.
        """
        c, manifiesto = self._series(id_)
        catalogo = self._catalogo(c.id, manifiesto.version)
        elegidos = _unicos(_resolver_concepto(x, catalogo, c.id) for x in _lista(conceptos, "conceptos"))
        quienes = _unicos(_resolver_institucion(x, catalogo, c.id) for x in _lista(instituciones, "instituciones"))
        saldo = _tipo_saldo(c, tipo_saldo)
        periodos = _rango(manifiesto, desde, hasta, ultimos)
        # Para desacumular hace falta leer desde enero del primer año.
        inicio = periodos[0] // 100 * 100 + 1 if flujo_mensual else periodos[0]

        consulta = f"""
            FROM {self._tabla(manifiesto)}
            WHERE concepto IN (SELECT unnest($conceptos)) AND institucion IN (SELECT unnest($instituciones))
              AND periodo BETWEEN $inicio AND $fin {"AND tipo_saldo = $saldo" if saldo else ""}
        """
        parametros: dict[str, Any] = {
            "conceptos": [x.id for x in elegidos],
            "instituciones": [x.id for x in quienes],
            "inicio": inicio,
            "fin": periodos[-1],
        } | ({"saldo": saldo} if saldo else {})
        puntos = self._sql(f"SELECT count(*) {consulta}", parametros)[0][0]
        if puntos > maximo_puntos:
            raise LimiteExcedido(
                f"La consulta devuelve {puntos:,} puntos y el máximo es {maximo_puntos:,}.",
                sugerencia="Acorta el rango de periodos o pide menos conceptos o instituciones.",
                detalles={"puntos": puntos, "maximo": maximo_puntos},
            )
        extras = list(c.dimensiones)
        filas = self._sql(
            f"SELECT concepto, institucion, {''.join(f'{d}, ' for d in extras)} periodo, valor, publicados {consulta}"
            f" ORDER BY {', '.join(['concepto', 'institucion', *extras, 'periodo'])}",
            parametros,
        )
        agrupadas: dict[tuple[str, ...], list[tuple[int, float | None, list[float] | None]]] = {}
        for fila in filas:
            agrupadas.setdefault(tuple(fila[: 2 + len(extras)]), []).append(fila[2 + len(extras) :])

        series: list[Serie] = []
        for concepto in elegidos:
            for institucion in quienes:
                for llave, valores in agrupadas.items():
                    if llave[:2] != (concepto.id, institucion.id):
                        continue
                    transformar = flujo_mensual and concepto.naturaleza == ACUMULADO
                    if transformar:
                        valores = _desacumular(valores, manifiesto.periodos)
                    visibles = {p: (v, x) for p, v, x in valores if p >= periodos[0]}
                    if not visibles:
                        continue
                    series.append(
                        Serie(
                            concepto=concepto,
                            institucion=institucion,
                            tipo_saldo=saldo,
                            dimensiones=dict(zip(extras, llave[2:], strict=True)),
                            transformacion="flujo_mensual" if transformar else None,
                            puntos=[
                                Punto(periodo=escribir_periodo(p), valor=v, publicados=x)
                                for p, (v, x) in visibles.items()
                            ],
                            faltantes=[escribir_periodo(p) for p in periodos if p not in visibles],
                        )
                    )
        con_datos = {(s.concepto.id, s.institucion.id) for s in series}
        notas = _notas_series(c, manifiesto, elegidos, saldo, flujo_mensual)
        if flujo_mensual:
            notas += _notas_flujo(elegidos, periodos, manifiesto.periodos)
        if any(p.valor is None and p.publicados for s in series for p in s.puntos):
            notas.append(_NOTA_CONFLICTO)
        return ResultadoSeries(
            conjunto=c.id,
            series=series,
            sin_datos=self._ausentes(
                manifiesto, saldo, [(k, i) for k in elegidos for i in quienes if (k.id, i.id) not in con_datos]
            ),
            notas=notas,
            fuente=_fuentes(c, manifiesto)[0],
        )

    def _ausentes(
        self, manifiesto: Manifiesto, saldo: str | None, faltan: Sequence[tuple[Concepto, Institucion]]
    ) -> list[str]:
        """Describe cada combinación sin datos en el rango y dice hasta cuándo los hubo."""
        if not faltan:
            return []
        finales = {
            (f[0], f[1]): f[2]
            for f in self._sql(
                f"SELECT concepto, institucion, max(periodo) FROM {self._tabla(manifiesto)}"
                " WHERE concepto IN (SELECT unnest($conceptos)) AND institucion IN (SELECT unnest($instituciones))"
                f" {'AND tipo_saldo = $saldo' if saldo else ''} GROUP BY ALL",
                {"conceptos": [k.id for k, _ in faltan], "instituciones": [i.id for _, i in faltan]}
                | ({"saldo": saldo} if saldo else {}),
            )
        }
        return [
            f"{k.descripcion} ({k.id}) de {i.nombre} ({i.id}): "
            + (f"su último dato es de {escribir_periodo(fin)}" if fin else "la CNBV no publica ninguno")
            for k, i in faltan
            for fin in (finales.get((k.id, i.id)),)
        ]

    def comparar(
        self,
        id_: str,
        concepto: str,
        *,
        periodo: str | int | None = None,
        tipo_saldo: str | None = None,
        ascendente: bool = False,
        limite: int = 20,
        filtros: Mapping[str, str] | None = None,
    ) -> Comparacion:
        """Ordena a las instituciones por el valor de un concepto en un periodo; si se omite, el último con dato.

        Los totales del sector y de grupos se devuelven aparte: no compiten por un lugar.
        """
        c, manifiesto = self._series(id_)
        catalogo = self._catalogo(c.id, manifiesto.version)
        elegido = _resolver_concepto(concepto, catalogo, c.id)
        saldo = _tipo_saldo(c, tipo_saldo)
        parametros: dict[str, Any] = {"concepto": elegido.id}
        condicion = "concepto = $concepto AND institucion IS NOT NULL"
        if saldo:
            condicion += " AND tipo_saldo = $saldo"
            parametros["saldo"] = saldo
        dimensiones = dict(filtros or {})
        if desconocidas := set(dimensiones) - set(c.dimensiones):
            raise ParametroInvalido(
                f"{c.id} no tiene la dimensión {sorted(desconocidas)[0]!r}.",
                sugerencia=f"Usa: {', '.join(c.dimensiones) or 'ninguna; no tiene dimensiones adicionales'}.",
            )
        for nombre, valor in dimensiones.items():
            condicion += f" AND {nombre} = ${nombre}"
            parametros[nombre] = valor
        origen = f"FROM {self._tabla(manifiesto)} WHERE {condicion}"
        ultimo = self._sql(f"SELECT max(periodo) {origen} AND valor IS NOT NULL", parametros)[0][0]
        cuando = leer_periodo(periodo) if periodo else ultimo or manifiesto.periodo_final
        if cuando not in manifiesto.periodos:
            raise _periodo_ausente(cuando, manifiesto)
        columnas = "".join(f", {d}" for d in c.dimensiones)
        todas = self._sql(
            f"SELECT institucion, valor{columnas} {origen} AND periodo = $periodo"
            f" ORDER BY valor {'ASC' if ascendente else 'DESC'}, institucion",
            parametros | {"periodo": cuando},
        )
        filas = [f for f in todas if f[1] is not None]
        contradictorias = list(dict.fromkeys(f[0] for f in todas if f[1] is None))
        if len({f[0] for f in filas}) < len(filas):
            opciones = {d: sorted({str(f[2 + n]) for f in filas}) for n, d in enumerate(c.dimensiones)}
            detalle = "; ".join(f"{d}: {', '.join(v)}" for d, v in opciones.items() if len(v) > 1)
            raise ParametroInvalido(
                f"{c.id} tiene varios valores por institución y hay que elegir uno.",
                sugerencia=f"Agrega un filtro por dimensión ({detalle}).",
                detalles={"opciones": opciones},
            )
        propias = [f for f in filas if not _institucion(catalogo, f[0]).es_agregado]
        totales = [f for f in filas if _institucion(catalogo, f[0]).es_agregado]
        en_catalogo = {i.id for i in catalogo.instituciones.values() if not i.es_agregado}
        notas = _notas_series(c, manifiesto, [elegido], saldo, False)
        if not filas and ultimo:
            notas.append(
                f"No hay valores en {escribir_periodo(cuando)}; los últimos son de {escribir_periodo(ultimo)}."
            )
        if contradictorias:
            nombres = [_institucion(catalogo, x).nombre for x in contradictorias]
            notas.append(
                f"{len(nombres)} no se ordenan porque la CNBV publica dos valores distintos para cada una:"
                f" {_enumerar(nombres)}. Pide su serie para ver ambos."
            )
        return Comparacion(
            conjunto=c.id,
            concepto=elegido,
            periodo=escribir_periodo(cuando),
            tipo_saldo=saldo,
            dimensiones=dimensiones,
            instituciones=_posiciones(propias[:limite], catalogo, list(c.dimensiones)),
            agregados=_posiciones(totales, catalogo, list(c.dimensiones)),
            con_dato=len(propias),
            sin_dato=len(en_catalogo - {f[0] for f in todas}),
            notas=notas,
            fuente=_fuentes(c, manifiesto)[0],
        )

    # ── tablas ──

    def tabla(
        self,
        id_: str,
        *,
        agrupar: Sequence[str] = (),
        medidas: Sequence[str] = (),
        filtros: Mapping[str, str | Sequence[str]] | None = None,
        desde: str | int | None = None,
        hasta: str | int | None = None,
        ordenar_por: str | None = None,
        limite: int = 100,
        desplazamiento: int = 0,
    ) -> ResultadoTabla:
        """Agrupa una tabla. Sin rango de fechas usa el último periodo que cumpla los filtros; nunca suma periodos.

        Los filtros aceptan parte del texto y no distinguen acentos; la respuesta dice qué valores se aplicaron.
        Cada periodo del rango va en sus propias filas, primero el más reciente, y dentro de él `ordenar_por` es una
        medida que ordena de mayor a menor.
        """
        c = _definicion(id_)
        agrupar = [g for g in agrupar if g != "periodo"]  # Siempre se agrupa por periodo.
        if isinstance(c, ConjuntoSeries):
            raise ParametroInvalido(
                f"{c.id} es un conjunto de series, no una tabla.", sugerencia="Consúltalo por concepto e institución."
            )
        manifiesto = self._manifiesto(c)
        disponibles = {d.nombre: d for d in c.dimensiones}
        for nombre in (*agrupar, *(filtros or {})):
            if nombre not in disponibles:
                raise _opcion_invalida("dimensión", nombre, disponibles, c.id)
        ofrecidas = {m.nombre: m for m in _medidas(c)}
        pedidas = list(dict.fromkeys(medidas)) or list(ofrecidas)
        for nombre in pedidas:
            if nombre not in ofrecidas:
                raise _opcion_invalida("medida", nombre, ofrecidas, c.id)
        criterio = ordenar_por or pedidas[0]
        if criterio not in pedidas:
            raise _opcion_invalida("columna para ordenar", criterio, pedidas, c.id)

        aplicados = {
            nombre: self._resolver_filtro(manifiesto, nombre, valores) for nombre, valores in (filtros or {}).items()
        }
        grupos = list(dict.fromkeys(agrupar))
        for d in c.dimensiones:
            if d.separada and d.nombre not in grupos and len(aplicados.get(d.nombre, ())) != 1:
                if d.omision and d.nombre not in aplicados:
                    aplicados[d.nombre] = [d.omision]
                else:
                    grupos.insert(0, d.nombre)

        parametros: dict[str, Any] = {f"f{n}": valores for n, valores in enumerate(aplicados.values())}
        condicion = "".join(f" AND {nombre} IN (SELECT unnest($f{n}))" for n, nombre in enumerate(aplicados))
        ultimo = manifiesto.periodo_final
        if aplicados:
            consulta = f"SELECT max(periodo) FROM {self._tabla(manifiesto)} WHERE true{condicion}"
            ultimo = self._sql(consulta, parametros)[0][0]
            if ultimo is None:
                raise NoEncontrado(
                    f"{c.id} no tiene ningún renglón que cumpla todos los filtros a la vez.",
                    sugerencia="Quita alguno o consulta los valores de cada dimensión.",
                    detalles={"filtros": aplicados},
                )
        periodos = _rango(manifiesto, desde, hasta, None) if desde or hasta else [ultimo]
        parametros |= {"inicio": periodos[0], "fin": periodos[-1]}
        condicion = f"periodo BETWEEN $inicio AND $fin{condicion}"
        llaves = ", ".join(["periodo", *grupos])
        calculos = ", ".join(f"{_formula(c, m)} AS {m}" for m in pedidas)
        interna = f"SELECT {llaves}, {calculos} FROM {self._tabla(manifiesto)} WHERE {condicion} GROUP BY {llaves}"
        total = self._sql(f"SELECT count(*) FROM ({interna})", parametros)[0][0]
        filas = self._sql(
            f"{interna} ORDER BY periodo DESC, {criterio} DESC NULLS LAST, {llaves}"
            f" LIMIT {int(limite)} OFFSET {int(desplazamiento)}",
            parametros,
        )
        nombres = ["periodo", *grupos, *pedidas]
        return ResultadoTabla(
            conjunto=c.id,
            columnas=[
                DescripcionCampo(nombre="periodo", descripcion="Periodo de la información"),
                *(DescripcionCampo(nombre=g, descripcion=disponibles[g].descripcion) for g in grupos),
                *(ofrecidas[m] for m in pedidas),
            ],
            filas=[dict(zip(nombres, (escribir_periodo(fila[0]), *fila[1:]), strict=True)) for fila in filas],
            filtros=aplicados,
            pagina=Pagina.de(total, desplazamiento, len(filas)),
            notas=[*c.notas, *self._notas_cobertura(c, manifiesto, aplicados, periodos[-1], ultimo)],
            fuente=_fuentes(c, manifiesto)[0],
        )

    def _notas_cobertura(
        self, c: ConjuntoTabla, manifiesto: Manifiesto, filtros: Mapping[str, Sequence[str]], fin: int, ultimo: int
    ) -> list[str]:
        """Avisa qué partes del conjunto no llegan al periodo consultado: sin eso, un total parecería completo."""
        notas = []
        if ultimo < fin:
            notas.append(f"Con esos filtros solo hay datos hasta {escribir_periodo(ultimo)}.")
        elif ultimo < manifiesto.periodo_final:
            notas.append(
                f"Con esos filtros el último periodo con datos es {escribir_periodo(ultimo)}; el conjunto llega a"
                f" {escribir_periodo(manifiesto.periodo_final)}."
            )
        for d in c.dimensiones:
            if d.nombre != "sector" and not d.separada:
                continue
            for valor, final in self._ultimos(manifiesto.id, manifiesto.version, d.nombre):
                if final < fin and valor in filtros.get(d.nombre, [valor]):
                    notas.append(
                        f"No incluye «{valor}» ({d.nombre}) después de {escribir_periodo(final)}: es su último dato."
                    )
        return notas

    def valores(self, id_: str, dimension: str, texto: str | None = None) -> list[str]:
        """Valores que toma una dimensión de una tabla."""
        c = _definicion(id_)
        nombres = [d.nombre for d in c.dimensiones] if isinstance(c, ConjuntoTabla) else list(c.dimensiones)
        if dimension not in nombres:
            raise _opcion_invalida("dimensión", dimension, nombres, c.id)
        manifiesto = self._manifiesto(c)
        valores = list(self._valores(manifiesto.id, manifiesto.version, dimension))
        return buscar(texto, valores, str) if texto else valores

    def _resolver_filtro(self, manifiesto: Manifiesto, dimension: str, pedidos: str | Sequence[str]) -> list[str]:
        existentes = self._valores(manifiesto.id, manifiesto.version, dimension)
        resueltos: list[str] = []
        for pedido in _lista(pedidos, dimension):
            exactos = [v for v in existentes if normalizar(v) == normalizar(pedido)]
            hallados = exactos or buscar(pedido, existentes, str)
            if not hallados:
                muestra = parecidos(pedido, existentes) or list(existentes[:15])
                raise ParametroInvalido(
                    f"Ningún valor de `{dimension}` coincide con {pedido!r}.",
                    sugerencia=f"Algunos valores: {'; '.join(muestra)}.",
                )
            resueltos += [v for v in hallados if v not in resueltos]
        return resueltos

    # ── acceso a disco ──

    def _series(self, id_: str) -> tuple[ConjuntoSeries, Manifiesto]:
        c = _definicion(id_)
        if isinstance(c, ConjuntoTabla):
            raise ParametroInvalido(
                f"{c.id} es una tabla, no un conjunto de series.",
                sugerencia=f"Consúltalo agrupando por sus dimensiones: {', '.join(d.nombre for d in c.dimensiones)}.",
            )
        return c, self._manifiesto(c)

    def _tabla(self, manifiesto: Manifiesto, nombre: str = "datos") -> str:
        ruta = str(self._almacen.ruta(manifiesto, nombre)).replace("'", "''")
        return f"read_parquet('{ruta}')"

    def _sql(self, sql: str, parametros: Mapping[str, Any] | None = None) -> list[tuple[Any, ...]]:
        # Cada consulta usa su propio cursor: así la conexión se comparte entre hilos sin candados.
        with self._con.cursor() as cursor:
            return cursor.execute(sql, dict(parametros or {})).fetchall()

    def _vigente(self, id_: str, version: str) -> Manifiesto:
        manifiesto = self._almacen.manifiesto(id_)
        if manifiesto is None:
            raise DatosNoSincronizados(f"El conjunto {id_} se borró durante la consulta.")
        return manifiesto.model_copy(update={"version": version})

    def _leer_catalogo(self, id_: str, version: str) -> _Catalogo:
        manifiesto = self._vigente(id_, version)
        datos = self._tabla(manifiesto)
        cobertura = {
            f[0]: {"primer_periodo": escribir_periodo(f[1]), "ultimo_periodo": escribir_periodo(f[2])}
            for f in self._sql(f"SELECT concepto, min(periodo), max(periodo) FROM {datos} GROUP BY 1 ORDER BY 1")
        }
        conceptos = {
            f[0]: Concepto(
                id=f[0], descripcion=f[1], ruta=f[2], tema=f[3], unidad=f[4], naturaleza=f[5], **cobertura.get(f[0], {})
            )
            for f in self._sql(
                f"SELECT id, descripcion, ruta, tema, unidad, naturaleza FROM {self._tabla(manifiesto, 'conceptos')}"
                " ORDER BY orden"
            )
        }
        for clave, periodos in cobertura.items():
            if clave not in conceptos:
                conceptos[clave] = Concepto(
                    id=clave,
                    descripcion=_SIN_DESCRIPCION,
                    ruta=_SIN_DESCRIPCION,
                    tema="Sin tema",
                    unidad="desconocida",
                    naturaleza="desconocida",
                    **periodos,
                )
        instituciones = {
            f[0]: Institucion(
                id=f[0],
                nombre=f[1] or _SIN_NOMBRE,
                es_agregado=len(f[0]) <= 3 if f[2] is None else f[2],
                primer_periodo=escribir_periodo(f[3]) if f[3] else None,
                ultimo_periodo=escribir_periodo(f[4]) if f[4] else None,
            )
            for f in self._sql(f"""
                SELECT coalesce(i.id, d.id), i.nombre, i.es_agregado, d.primero, d.ultimo
                FROM {self._tabla(manifiesto, "instituciones")} i
                FULL JOIN (SELECT institucion AS id, min(periodo) AS primero, max(periodo) AS ultimo
                           FROM {datos} WHERE institucion IS NOT NULL GROUP BY 1) d ON d.id = i.id
                ORDER BY i.orden NULLS LAST, 1
            """)
        }
        return _Catalogo(conceptos, instituciones)

    def _leer_valores(self, id_: str, version: str, dimension: str) -> tuple[str, ...]:
        tabla = self._tabla(self._vigente(id_, version))
        filas = self._sql(f"SELECT DISTINCT {dimension} AS v FROM {tabla} WHERE v IS NOT NULL ORDER BY 1")
        return tuple(f[0] for f in filas)

    def _leer_ultimos(self, id_: str, version: str, dimension: str) -> tuple[tuple[str, int], ...]:
        """Último periodo con datos de cada valor de una dimensión."""
        tabla = self._tabla(self._vigente(id_, version))
        filas = self._sql(
            f"SELECT {dimension} AS v, max(periodo) FROM {tabla} WHERE v IS NOT NULL GROUP BY 1 ORDER BY 1"
        )
        return tuple((f[0], f[1]) for f in filas)


# ─────────────────────────────── auxiliares ───────────────────────────────


def _definicion(id_: str) -> Conjunto:
    if conjunto := CONJUNTOS.get(id_.strip().lower()):
        return conjunto
    cercanos = parecidos(id_, CONJUNTOS)
    raise NoEncontrado(
        f"No existe el conjunto {id_!r}.",
        sugerencia=f"Quizá buscas: {', '.join(cercanos)}." if cercanos else "Consulta la lista de conjuntos.",
    )


def _opcion_invalida(que: str, valor: str, opciones: Iterable[str], conjunto: str) -> ParametroInvalido:
    return ParametroInvalido(f"{conjunto} no tiene la {que} {valor!r}.", sugerencia=f"Usa: {', '.join(opciones)}.")


def _lista(valores: str | Sequence[str], nombre: str) -> list[str]:
    lista = [valores] if isinstance(valores, str) else list(valores)
    if not lista or not all(v.strip() for v in lista):
        raise ParametroInvalido(f"Falta indicar `{nombre}`.")
    return lista


def _unicos(elementos: Iterable[_Clave]) -> list[_Clave]:
    return list({e.id: e for e in elementos}.values())


def _pagina(total: int, desplazamiento: int, limite: int) -> Pagina:
    return Pagina.de(total, desplazamiento, max(0, min(limite, total - desplazamiento)))


def _buscar_conceptos(texto: str, conceptos: Iterable[Concepto]) -> list[Concepto]:
    """Primero los que coinciden por su nombre y después los que coinciden por su ruta."""
    conceptos = list(conceptos)
    if exacto := [c for c in conceptos if c.id == texto.strip().lstrip("0")]:
        return exacto
    por_nombre = buscar(texto, conceptos, lambda c: c.descripcion)
    vistos = {c.id for c in por_nombre}
    return por_nombre + [c for c in buscar(texto, conceptos, lambda c: c.ruta) if c.id not in vistos]


def _resolver_concepto(pedido: str, catalogo: _Catalogo, conjunto: str) -> Concepto:
    if concepto := catalogo.conceptos.get(pedido.strip().lstrip("0")):
        return concepto
    todos = catalogo.conceptos.values()
    homonimos = [c for c in todos if normalizar(c.descripcion) == normalizar(pedido)] or [
        c for c in todos if esencia(c.descripcion) == esencia(pedido)
    ]
    # Entre conceptos con el mismo nombre no estorban los que nunca han traído un valor.
    candidatos = [c for c in homonimos if c.ultimo_periodo] or homonimos or _buscar_conceptos(pedido, todos)
    if len(candidatos) == 1:
        return candidatos[0]
    if candidatos:
        muestra = "; ".join(f"{c.id} = {c.ruta} [{c.tema}]" for c in candidatos[:8])
        raise ParametroInvalido(
            f"{pedido!r} coincide con {len(candidatos)} conceptos de {conjunto}.",
            sugerencia=f"Usa la clave de uno: {muestra}.",
        )
    raise NoEncontrado(
        f"{conjunto} no tiene un concepto {pedido!r}.",
        sugerencia="Búscalo con menos palabras, o revisa los temas del conjunto.",
    )


def _resolver_institucion(pedido: str, catalogo: _Catalogo, conjunto: str) -> Institucion:
    todas = catalogo.instituciones
    limpio = pedido.strip()
    corta = limpio.lstrip("0")
    if limpio.isdigit() and (hallada := todas.get(corta) or todas.get(corta.zfill(6))):
        return hallada
    buscado = normalizar(limpio)
    if buscado in _SISTEMA:
        candidatas = [
            i for i in todas.values() if i.es_agregado and {"total", "sistema"} & {*normalizar(i.nombre).split()}
        ]
        candidatas = candidatas[:1] or [i for i in todas.values() if i.es_agregado]
    else:
        candidatas = [i for i in todas.values() if normalizar(i.nombre) == buscado]
        candidatas = candidatas or buscar(limpio, todas.values(), lambda i: i.nombre)
        # La CNBV usa nombres cortos: «Banco Azteca» aparece como «Azteca».
        if not candidatas and (nucleo := _GENERICOS.sub("", buscado).strip()):
            candidatas = buscar(nucleo, todas.values(), lambda i: i.nombre)
        # «BBVA» es el banco que reporta hoy, no el que dejó de existir hace años.
        ultimo = max((i.ultimo_periodo or "" for i in todas.values()), default="")
        if len(candidatas) > 1 and len(vigentes := [i for i in candidatas if i.ultimo_periodo == ultimo]) == 1:
            candidatas = vigentes
    if len(candidatas) == 1:
        return candidatas[0]
    if candidatas:
        muestra = "; ".join(f"{i.id} = {i.nombre}" for i in candidatas[:10])
        raise ParametroInvalido(
            f"{pedido!r} coincide con {len(candidatas)} instituciones de {conjunto}.",
            sugerencia=f"Usa la clave de una: {muestra}.",
        )
    cercanas = parecidos(buscado, [normalizar(i.nombre) for i in todas.values()], 3)
    raise NoEncontrado(
        f"{conjunto} no tiene la institución {pedido!r}.",
        sugerencia=f"¿Será {' o '.join(cercanas)}?" if cercanas else "Busca la institución por su nombre corto.",
    )


def _institucion(catalogo: _Catalogo, id_: str) -> Institucion:
    return catalogo.instituciones[id_]


def _posiciones(
    filas: Sequence[tuple[Any, ...]], catalogo: _Catalogo, dimensiones: Sequence[str]
) -> list[PosicionInstitucion]:
    return [
        PosicionInstitucion(
            lugar=n,
            institucion=_institucion(catalogo, f[0]),
            valor=f[1],
            dimensiones={d: v for d, v in zip(dimensiones, f[2:], strict=True) if v is not None},
        )
        for n, f in enumerate(filas, 1)
    ]


def _enumerar(nombres: Sequence[str], maximo: int = 10) -> str:
    resto = len(nombres) - maximo
    return ", ".join(nombres[:maximo]) + (f" y {resto} más" if resto > 0 else "")


def _tipo_saldo(c: ConjuntoSeries, pedido: str | None) -> str | None:
    if not c.tipos_saldo:
        if pedido:
            raise ParametroInvalido(f"{c.id} no distingue tipos de saldo.", sugerencia="Omite `tipo_saldo`.")
        return None
    saldo = pedido or c.tipo_saldo_omision
    if saldo not in c.tipos_saldo:
        opciones = "; ".join(f"{k} = {v}" for k, v in c.tipos_saldo.items())
        raise ParametroInvalido(f"{c.id} no tiene el tipo de saldo {saldo!r}.", sugerencia=f"Usa uno de: {opciones}.")
    return saldo


def _rango(manifiesto: Manifiesto, desde: str | int | None, hasta: str | int | None, ultimos: int | None) -> list[int]:
    inicio = leer_periodo(desde) if desde else manifiesto.periodo_inicial
    fin = leer_periodo(hasta, fin=True) if hasta else manifiesto.periodo_final
    if inicio > fin:
        raise ParametroInvalido(
            f"El rango está invertido: {escribir_periodo(inicio)} es posterior a {escribir_periodo(fin)}."
        )
    periodos = [p for p in manifiesto.periodos if inicio <= p <= fin]
    if ultimos is not None:
        if ultimos < 1:
            raise ParametroInvalido("`ultimos` debe ser al menos 1.")
        periodos = periodos[-ultimos:]
    if not periodos:
        raise _periodo_ausente(inicio, manifiesto)
    return periodos


def _periodo_ausente(periodo: int, manifiesto: Manifiesto) -> NoEncontrado:
    cercanos = sorted(manifiesto.periodos, key=lambda p: abs(_meses(p) - _meses(periodo)))[:3]
    return NoEncontrado(
        f"{manifiesto.id} no tiene datos en {escribir_periodo(periodo)}.",
        sugerencia=(
            f"Cubre de {escribir_periodo(manifiesto.periodo_inicial)} a {escribir_periodo(manifiesto.periodo_final)}."
            f" Los periodos más cercanos son {', '.join(map(escribir_periodo, sorted(cercanos)))}."
        ),
    )


def _meses(periodo: int) -> int:
    return periodo // 100 * 12 + periodo % 100


def _desacumular(
    valores: Sequence[tuple[int, float | None, list[float] | None]], calendario: Sequence[int]
) -> list[tuple[int, float | None, list[float] | None]]:
    """Resta a cada periodo el anterior del mismo año, según el calendario del conjunto.

    Si a la institución le falta el periodo anterior, el flujo queda en null: restar contra uno más viejo daría
    la suma de varios meses como si fuera uno.
    """
    por_periodo = {p: v for p, v, _ in valores}
    previo_de = {p: a for a, p in pairwise(calendario)}
    resultado: list[tuple[int, float | None, list[float] | None]] = []
    for periodo, valor, publicados in valores:
        previo = previo_de.get(periodo)
        if previo is None:
            flujo = valor if periodo % 100 == 1 else None
        elif previo // 100 != periodo // 100:
            flujo = valor
        else:
            base = por_periodo.get(previo)
            flujo = None if valor is None or base is None else valor - base
        resultado.append((periodo, flujo, publicados if valor is None else None))
    return resultado


def _notas_series(
    c: ConjuntoSeries, manifiesto: Manifiesto, conceptos: Sequence[Concepto], saldo: str | None, flujo_mensual: bool
) -> list[str]:
    notas: list[str] = []
    final = escribir_periodo(manifiesto.periodo_final)
    for k in conceptos:
        if k.ultimo_periodo is None:
            notas.append(f"«{k.descripcion}» ({k.id}) está en el catálogo, pero la CNBV no publica valores.")
        elif k.ultimo_periodo < final:
            notas.append(
                f"«{k.descripcion}» ({k.id}) solo tiene datos hasta {k.ultimo_periodo}; el conjunto llega a {final}."
            )
    if saldo and len(c.tipos_saldo) > 1:
        notas.append(f"Tipo de saldo {saldo}: {c.tipos_saldo[saldo]}.")
    if any(k.naturaleza == ACUMULADO for k in conceptos) and not flujo_mensual:
        notas.append("Los resultados son acumulados desde enero de cada año.")
    if any(k.unidad == "desconocida" for k in conceptos):
        notas.append("La CNBV no publica la descripción de alguno de los conceptos.")
    return notas


def _notas_flujo(conceptos: Sequence[Concepto], periodos: Sequence[int], calendario: Sequence[int]) -> list[str]:
    """Qué no se pudo desacumular y cuántos meses abarca cada flujo donde la CNBV no publica todos."""
    notas = []
    if otros := [k.descripcion for k in conceptos if k.naturaleza != ACUMULADO]:
        notas.append(f"Se entrega como se publica, porque no es un acumulado del año: {_enumerar(otros)}.")
    if len(otros) == len(conceptos):
        return notas
    previo_de = {p: a for a, p in pairwise(calendario)}
    tramos: list[tuple[int, int, int]] = []
    for p in periodos:
        # El primer flujo de cada año empieza en enero, aunque el periodo anterior sea más viejo.
        previo = previo_de.get(p)
        meses = _meses(p) - _meses(previo) if previo and previo // 100 == p // 100 else p % 100
        if tramos and tramos[-1][0] == meses:
            tramos[-1] = (meses, tramos[-1][1], p)
        else:
            tramos.append((meses, p, p))
    if any(meses > 1 for meses, _, _ in tramos):
        detalle = "; ".join(
            f"de {escribir_periodo(a)} a {escribir_periodo(b)}, {meses} {'mes' if meses == 1 else 'meses'}"
            for meses, a, b in tramos
        )
        notas.append(f"La CNBV no publica todos los meses. Cada flujo abarca: {detalle}.")
    return notas


def _fuentes(c: Conjunto, manifiesto: Manifiesto) -> list[Fuente]:
    unicas = {f.url: f for f in manifiesto.fuentes}
    return [
        Fuente(
            nombre=f"CNBV, Portafolio de Información. {c.titulo}",
            url=f.url,
            actualizado=f.modificado,
            consultado=manifiesto.sincronizado,
        )
        for f in unicas.values()
    ]


def _medidas(c: ConjuntoTabla) -> list[DescripcionCampo]:
    propias = [(m.nombre, m.descripcion, m.unidad) for m in c.medidas if not m.auxiliar]
    calculadas = [(r.nombre, r.descripcion, r.unidad) for r in c.razones]
    return [DescripcionCampo(nombre=n, descripcion=d, unidad=u) for n, d, u in (*propias, *calculadas)]


def _formula(c: ConjuntoTabla, medida: str) -> str:
    for r in c.razones:
        if r.nombre == medida:
            return f"round({r.factor} * sum({r.numerador}) / nullif(sum({r.denominador}), 0), 6)"
    # Sumar miles de renglones en punto flotante deja residuos más allá del centavo.
    return f"round(sum({medida}), 2)"
