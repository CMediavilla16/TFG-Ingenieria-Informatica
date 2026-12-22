#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
actas_json_a_excel.py
=====================
Convierte las actas descargadas de la RFEF (un JSON por acta y, junto a el, su
HTML) en una base de datos en Excel (y CSV) para el TFG de futbol sala.

Estructura esperada (cualquier nombre de carpeta vale; se busca de forma recursiva):

    actas_json_a_excel.py
    futsal/                      <- opcional: si no existe, se usa la carpeta del script
        22-23/
            Jornada_1/
                Acta_Partido_1.json
                Acta_Partido_1.html      <- imprescindible para saber el tipo de gol
                ...
                _jornada.json            <- resumen de la jornada (se usa para el control)

Uso:
    pip install pandas openpyxl
    python actas_json_a_excel.py
    python actas_json_a_excel.py --carpeta "C:\\ruta\\a\\las\\actas" --salida mi_base.xlsx

DECISIONES DE DISENO (vienen de lo observado en las actas reales)
-----------------------------------------------------------------
* El marcador que muestra la web esta ofuscado: junto a los digitos reales hay
  digitos falsos ocultos. NO se lee. El resultado se calcula CONTANDO los goles
  de cada equipo.
* El tipo de gol (normal / penalti / propia puerta) solo esta en el HTML (atributo
  title del icono). Un gol en propia puerta cuenta para el equipo CONTRARIO al del
  jugador que lo marca.
* Las tarjetas se leen de las incidencias (amonestaciones y expulsiones con su
  motivo), no de la lista "Tarjetas". Una doble amarilla aparece como dos
  amonestaciones mas una expulsion con motivo "doble amarilla".
* No hay minutos jugados ni cambios: "suplente" solo significa que esta en la lista
  del banquillo. Solo se sabe con certeza que jugo quien es titular, marca gol o
  ve tarjeta (columna jugo_confirmado).
* No hay identificadores de equipo ni de persona. Los equipos cambian de nombre
  entre temporadas: se usa el archivo alias_equipos.csv (editable) para unificarlos.
* NO se importan textos libres (observaciones, medicos, delegados, DNI...). Del
  cuerpo tecnico solo se guarda el entrenador.
"""
import argparse
import html as htmlmod
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import pandas as pd

# ----------------------------------------------------------------------------
# Utilidades de texto
# ----------------------------------------------------------------------------


def sin_acentos(t):
    return "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))


def limpia(t):
    """Colapsa espacios y arregla ' ,' (p. ej. 'Menendez , Elias' -> 'Menendez, Elias')."""
    t = re.sub(r"\s+", " ", str(t if t is not None else "")).strip()
    return re.sub(r"\s+,", ",", t)


def K(t):
    """Clave de comparacion: sin acentos, mayusculas, espacios colapsados."""
    return re.sub(r"\s+", " ", sin_acentos(str(t or ""))).strip().upper()


def KT(t):
    """Clave para comparar nombres de equipo: ignora acentos, comillas y puntuacion."""
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", "", K(t))).strip()


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", sin_acentos(str(t)).lower()).strip("-")


# ----------------------------------------------------------------------------
# Expresiones regulares
# ----------------------------------------------------------------------------

RE_CAB = re.compile(r"Temporada\s+(\d{4}-\d{4})\s+Jornada\s+(\d+)\s+(\d{2}-\d{2}-\d{4})\s+(\d{1,2}:\d{2})")
# "(14') NOMBRE APELLIDO, NOMBRE"  (apostrofo opcional / de otro tipo; minutos tipo 20+1)
RE_MIN = re.compile(r"^\(\s*(\d+)(?:\s*\+\s*\d+)?\s*['\u2019\u00b4\u2032]?\s*\)\s*(.+)$", re.S)
RE_SANC = re.compile(
    r"^-?\s*(?P<equipo>.+?)\s*:\s*En\s+(?:el\s+minuto\s+(?P<min>\d+)|el\s+final\s+del\s+partido)\s+"
    r"el\s+(?P<rol>[^\W\d_]+)\s*(?:\((?P<dorsal>\d+)\))?\s*(?P<nombre>.+?)\s+"
    r"fue\s+(?P<tipo>amonestad[oa]|expulsad[oa])\b.*?motivo\s*:\s*(?P<motivo>.*)$",
    re.S | re.I,
)
ETIQUETAS_ARBITRO = [
    ("arbitro_1", re.compile(r"^[A\u00c1a\u00e1]rbitro\s*1\b\s*(.*)$", re.I)),
    ("arbitro_2", re.compile(r"^[A\u00c1a\u00e1]rbitro\s*2\b\s*(.*)$", re.I)),
    ("arbitro_3", re.compile(r"^Tercer\s+[A\u00c1a\u00e1]rbitro\b\s*(.*)$", re.I)),
    ("cronometrador", re.compile(r"^Cronometrador\b\s*(.*)$", re.I)),
    ("tecnico_video", re.compile(r"^T[e\u00e9]cnico\s+Soporte\s+V[i\u00ed]deo\b\s*(.*)$", re.I)),
]
TIPOS_EVENTO_GOL = {"normal": "gol", "penalti": "gol_penalti", "propia_puerta": "gol_propia_puerta", "desconocido": "gol"}

# ----------------------------------------------------------------------------
# Lectura del HTML: tipo de cada gol
# ----------------------------------------------------------------------------


def clasificar_gol(titulo, clase, estilo):
    t = K(titulo)
    if "PROPIA" in t or clase.lower().endswith("pp"):
        return "propia_puerta"
    if "PENAL" in t:
        return "penalti"
    if "NORMAL" in t or clase.lower() == "lgol":
        return "normal"
    e = estilo.replace(" ", "").lower()
    if "color:red" in e:
        return "propia_puerta"
    if "21,114,228" in e or "1572e4" in e:
        return "penalti"
    if "0fa020" in e:
        return "normal"
    return "desconocido"


def goles_desde_html(ruta_html):
    """Devuelve [(minuto, nombre, tipo)] en el orden en que aparecen en el acta."""
    h = Path(ruta_html).read_text(encoding="utf-8", errors="replace")
    m = re.search(r">\s*Goles\s*<", h)
    if not m:
        return []
    ini = m.end()
    fin = h.find("G. Propia", ini)
    bloque = h[ini:fin] if fin > ini else h[ini: ini + 150000]
    res = []
    for tr in re.split(r"<tr\b", bloque)[1:]:
        ma = re.search(r"(<a\b[^>]*>)(.*?)</a>", tr, re.S)
        mm = re.search(r"<span[^>]*>\s*\(\s*(\d+)(?:\s*\+\s*\d+)?\s*['\u2019\u00b4\u2032]?\s*\)\s*</span>\s*([^<]+)", tr)
        if not ma or not mm:
            continue
        etiqueta = ma.group(1)
        titulo = (re.search(r'title="([^"]*)"', etiqueta) or [None, ""])[1]
        clase = (re.search(r'class="([^"]*)"', etiqueta) or [None, ""])[1]
        estilo = ma.group(2) + etiqueta
        if not (K(titulo).startswith("GOL") or "lgol" in clase.lower() or "fa-futbol" in ma.group(2)):
            continue
        res.append((int(mm.group(1)), limpia(htmlmod.unescape(mm.group(2))), clasificar_gol(titulo, clase, estilo)))
    return res


# ----------------------------------------------------------------------------
# Parseo de un acta
# ----------------------------------------------------------------------------


def leer_filas_alineacion(filas):
    res = []
    for r in filas or []:
        celdas = [limpia(c) for c in r]
        if not celdas or not celdas[-1]:
            continue
        dorsal = int(celdas[0]) if re.fullmatch(r"\d{1,3}", celdas[0]) else None
        res.append((dorsal, celdas[-1]))
    return res


def buscar(txt_k, roster):
    """roster: [(clave, nombre, dorsal)]. Devuelve (nombre, dorsal) o None."""
    if not txt_k:
        return None
    for k, n, d in roster:
        if k == txt_k:
            return n, d
    pref = [(len(k), n, d) for k, n, d in roster if txt_k.startswith(k)]
    if pref:
        _, n, d = max(pref)
        return n, d
    return None


def parsear_acta(ruta_json, ruta_html):
    j = json.loads(Path(ruta_json).read_text(encoding="utf-8"))
    if not isinstance(j, dict) or "tablas" not in j or "encabezados" not in j:
        raise ValueError("el JSON no tiene formato de acta (faltan 'encabezados' o 'tablas')")
    enc = [(str(e.get("nivel", "")), limpia(e.get("texto", ""))) for e in j["encabezados"]]
    tablas = j["tablas"]
    texto_total = j.get("texto_completo") or ""
    avisos = []

    # --- cabecera
    cab = next((c for c in (RE_CAB.search(t) for _, t in enc) if c), None) or RE_CAB.search(limpia(texto_total))
    if not cab:
        raise ValueError("no se encuentra temporada / jornada / fecha en la cabecera")
    temporada, jornada, fecha_s, hora = cab.group(1), int(cab.group(2)), cab.group(3), cab.group(4)
    fecha = datetime.strptime(fecha_s, "%d-%m-%Y").date()
    competicion = next((t for n, t in enc if n == "H4" and K(t) != "FICHA DE PARTIDO"), "")

    cod_acta = str((j.get("parametros_url") or {}).get("CodActa") or "")
    if not cod_acta:
        mc = re.search(r"CodActa=(\d+)", str(j.get("url", "")))
        cod_acta = mc.group(1) if mc else ""

    # --- equipos
    try:
        fila0 = tablas[0]["filas"][0]
        local, visit = limpia(fila0[0]), limpia(fila0[-1])
    except Exception:  # noqa: BLE001
        raise ValueError("no se pueden leer los nombres de los equipos") from None
    if not local or not visit:
        raise ValueError("no se pueden leer los nombres de los equipos")

    # --- arbitros (pueden faltar todos o algunos, p. ej. en la 22-23)
    arb = {k: "" for k, _ in ETIQUETAS_ARBITRO}
    for n, t in enc:
        if n != "H5":
            continue
        for clave, rx in ETIQUETAS_ARBITRO:
            m = rx.match(t)
            if m and not arb[clave]:
                arb[clave] = limpia(m.group(1))
                break

    # --- estadio y ciudad
    estadio = ciudad = ""
    for t in tablas:
        for r in t.get("filas") or []:
            c0 = limpia(r[0]) if r else ""
            if c0.lower().startswith("estadio:") and not estadio:
                estadio = limpia(c0.split(":", 1)[1])
            elif c0.lower().startswith("ciudad:") and not ciudad:
                ciudad = limpia(c0.split(":", 1)[1])
    if not ciudad:
        ciudad = next((limpia(t.split(":", 1)[1]) for n, t in enc if t.lower().startswith("ciudad:")), "")

    # --- alineaciones: Titulares/Suplentes del local, luego Titulares/Suplentes del visitante
    bloques = []
    for t in tablas:
        tit = K(t.get("titulo", ""))
        if tit == "TITULARES":
            bloques.append({"titulares": leer_filas_alineacion(t.get("filas")), "suplentes": []})
        elif tit == "SUPLENTES" and bloques:
            bloques[-1]["suplentes"] = leer_filas_alineacion(t.get("filas"))
    if len(bloques) != 2:
        raise ValueError(f"se esperaban 2 alineaciones y se han encontrado {len(bloques)}")
    alineacion = []
    for eq, bl in zip((local, visit), bloques):
        for rol, filas in (("titular", bl["titulares"]), ("suplente", bl["suplentes"])):
            for dorsal, nombre in filas:
                alineacion.append({"equipo": eq, "rol": rol, "dorsal": dorsal, "jugador": nombre})
        n_tit = len(bl["titulares"])
        if n_tit not in (4, 5):  # algunas actas antiguas listan solo 4 titulares
            avisos.append(f"{eq}: {n_tit} titulares (se esperaban 4 o 5)")
    roster = {eq: [(K(a["jugador"]), a["jugador"], a["dorsal"]) for a in alineacion if a["equipo"] == eq]
              for eq in (local, visit)}

    # --- entrenadores: bloque "Cuerpo Tecnico" de cada equipo, en orden local / visitante
    entren, actual = [], None
    for n, t in enc:
        if n == "H4" and K(t) == "CUERPO TECNICO":
            entren.append("")
            actual = len(entren) - 1
        elif n == "H4":
            actual = None
        elif actual is not None and n == "H5":
            m = re.match(r"^Entrenador\s*:\s*(.*)$", t, re.I)
            if m and not entren[actual]:
                nombre = limpia(m.group(1))
                entren[actual] = "" if K(nombre) in ("", "NO PRESENTA") else nombre
    if len(entren) != 2:
        avisos.append(f"cuerpo tecnico: {len(entren)} bloques (se esperaban 2)")
        entren = (entren + ["", ""])[:2]

    # --- goles (minuto + nombre, del JSON; el marcador parcial NO se lee)
    goles_j = []
    for t in tablas[1:]:
        tit = K(t.get("titulo", ""))
        if tit in ("TITULARES", "SUPLENTES"):
            break
        if tit == "TARJETAS":
            continue
        pares = []
        for r in t.get("filas") or []:
            m = RE_MIN.match(limpia(r[-1])) if r else None
            if not m:
                pares = None
                break
            pares.append((int(m.group(1)), limpia(m.group(2))))
        if pares:
            goles_j = pares
            break

    # --- tipo de cada gol (HTML)
    sin_html = not (ruta_html and Path(ruta_html).is_file())
    tipos = ["normal"] * len(goles_j)
    if sin_html:
        if goles_j:
            avisos.append("sin HTML: no se distinguen penaltis ni goles en propia puerta")
    else:
        gh = goles_desde_html(ruta_html)
        claves_h = [(m, K(n)) for m, n, _ in gh]
        claves_j = [(m, K(n)) for m, n in goles_j]
        if claves_h == claves_j:
            tipos = [t for _, _, t in gh]
        else:
            avisos.append(f"los goles del HTML ({len(gh)}) no coinciden con los del JSON ({len(goles_j)})")
            pool = defaultdict(list)
            for m, n, t in gh:
                pool[(m, K(n))].append(t)
            tipos = [pool[c].pop(0) if pool[c] else "normal" for c in claves_j]
        if "desconocido" in tipos:
            avisos.append("hay goles cuyo tipo no se ha podido determinar (se cuentan como normales)")

    # --- eventos: goles
    eventos = []
    otro = {local: visit, visit: local}
    gl = gv = 0
    marcador_fiable = not sin_html
    for (minuto, nombre), tipo in zip(goles_j, tipos):
        k = K(nombre)
        rl, rv = buscar(k, roster[local]), buscar(k, roster[visit])
        if rl and rv:
            avisos.append(f"goleador '{nombre}' (min {minuto}) esta en las dos plantillas")
            eq_j, r = None, None
        elif rl:
            eq_j, r = local, rl
        elif rv:
            eq_j, r = visit, rv
        else:
            eq_j, r = None, None
            avisos.append(f"goleador '{nombre}' (min {minuto}) no esta en las alineaciones")
        if eq_j is None:
            marcador_fiable = False
            acredita = ""
            nom_c, dorsal = nombre, None
        else:
            acredita = otro[eq_j] if tipo == "propia_puerta" else eq_j
            nom_c, dorsal = r
            if acredita == local:
                gl += 1
            else:
                gv += 1
        eventos.append({
            "minuto": minuto, "tipo_evento": TIPOS_EVENTO_GOL[tipo], "equipo": acredita,
            "equipo_jugador": eq_j or "", "persona": nom_c, "rol": "jugador", "dorsal": dorsal,
            "motivo": "", "doble_amarilla": False,
        })

    # --- eventos: amonestaciones y expulsiones (jugadores y cuerpo tecnico)
    n_sanc = 0
    for t in tablas:
        if K(t.get("titulo", "")) not in ("JUGADORES", "DIRIGENTES Y TECNICOS"):
            continue
        for r in t.get("filas") or []:
            m = RE_SANC.match(limpia(" ".join(str(c) for c in r)))
            if not m:
                continue  # "Ninguna" y textos libres (no se importan)
            eq_txt = KT(m.group("equipo"))
            if eq_txt and (eq_txt == KT(local) or KT(local).startswith(eq_txt) or eq_txt.startswith(KT(local))):
                equipo = local
            elif eq_txt and (eq_txt == KT(visit) or KT(visit).startswith(eq_txt) or eq_txt.startswith(KT(visit))):
                equipo = visit
            else:
                equipo = limpia(m.group("equipo"))
                avisos.append(f"sancion con equipo no reconocido: '{equipo}'")
            rol = K(m.group("rol")).lower()
            nombre = limpia(m.group("nombre"))
            dorsal = int(m.group("dorsal")) if m.group("dorsal") else None
            if rol == "jugador":
                rr = buscar(K(nombre), roster.get(equipo, []))
                if rr is None:
                    avisos.append(f"sancionado '{nombre}' no esta en la alineacion de {equipo}")
                else:
                    nombre, d2 = rr
                    dorsal = dorsal if dorsal is not None else d2
            motivo = limpia(m.group("motivo"))
            es_exp = m.group("tipo").lower().startswith("expuls")
            eventos.append({
                "minuto": int(m.group("min")) if m.group("min") else None,
                "tipo_evento": "expulsion" if es_exp else "amonestacion",
                "equipo": equipo, "equipo_jugador": equipo, "persona": nombre, "rol": rol,
                "dorsal": dorsal, "motivo": motivo,
                "doble_amarilla": es_exp and "DOBLE AMARILLA" in K(motivo),
            })
            n_sanc += 1
    n_decl = len(re.findall(r"fue\s+(?:amonestad|expulsad)", texto_total))
    if n_decl != n_sanc:
        avisos.append(f"incidencias: {n_decl} en el texto del acta pero {n_sanc} interpretadas")

    # --- control cruzado con la lista "Tarjetas" (todas las tarjetas mostradas)
    n_lista = sum(1 for t in tablas if K(t.get("titulo", "")) == "TARJETAS"
                  for r in (t.get("filas") or []) if r and RE_MIN.match(limpia(r[-1])))
    n_esperadas = sum(1 for e in eventos if e["tipo_evento"] == "amonestacion"
                      or (e["tipo_evento"] == "expulsion" and not e["doble_amarilla"]))
    if n_lista != n_esperadas:
        avisos.append(f"tarjetas: la lista del acta tiene {n_lista} y las incidencias dan {n_esperadas}")

    def cuenta(tipo_ev, eq, solo_jugadores=False):
        return sum(1 for e in eventos if e["tipo_evento"] == tipo_ev and e["equipo"] == eq
                   and (not solo_jugadores or e["rol"] == "jugador"))

    partido = {
        "acta_id": cod_acta, "temporada": temporada, "competicion": competicion, "jornada": jornada,
        "fecha": fecha, "hora": hora, "equipo_local": local, "equipo_visitante": visit,
        "goles_local": gl, "goles_visitante": gv,
        "resultado_1x2": "1" if gl > gv else ("2" if gl < gv else "X"),
        "marcador_fiable": marcador_fiable,
        "estadio": estadio, "ciudad": ciudad, **arb,
        "entrenador_local": entren[0], "entrenador_visitante": entren[1],
        "titulares_local": len(bloques[0]["titulares"]), "titulares_visitante": len(bloques[1]["titulares"]),
        "convocados_local": len(roster[local]), "convocados_visitante": len(roster[visit]),
        "amarillas_local": cuenta("amonestacion", local), "amarillas_visitante": cuenta("amonestacion", visit),
        "rojas_local": cuenta("expulsion", local), "rojas_visitante": cuenta("expulsion", visit),
        "goles_penalti_local": cuenta("gol_penalti", local), "goles_penalti_visitante": cuenta("gol_penalti", visit),
        "propia_puerta_a_favor_local": cuenta("gol_propia_puerta", local),
        "propia_puerta_a_favor_visitante": cuenta("gol_propia_puerta", visit),
        "html": not sin_html,
    }
    return {"partido": partido, "alineacion": alineacion, "eventos": eventos, "avisos": avisos}


def trabajo(ruta_json):
    ruta_html = Path(ruta_json).with_suffix(".html")
    try:
        return ruta_json, parsear_acta(ruta_json, ruta_html if ruta_html.is_file() else None), None
    except Exception as e:  # noqa: BLE001
        return ruta_json, None, f"{type(e).__name__}: {e}"


def leer_jornada_json(ruta):
    """Lee _jornada.json: devuelve {'jornada', 'total', 'codigos': {CodActa: url}} o None."""
    try:
        j = json.loads(Path(ruta).read_text(encoding="utf-8"))
        cods = {}
        for a in j.get("actas") or []:
            c = str((a.get("parametros_url") or {}).get("CodActa") or "")
            if not c:
                m = re.search(r"CodActa=(\d+)", str(a.get("url", "")))
                c = m.group(1) if m else ""
            if c:
                cods[c] = a.get("url", "")
        return {"jornada": j.get("jornada", ""), "total": int(j.get("total_actas") or len(cods)), "codigos": cods}
    except Exception:  # noqa: BLE001
        return None


# ----------------------------------------------------------------------------
# Alias de equipos
# ----------------------------------------------------------------------------


def cargar_alias(ruta, nombres_temporadas):
    """nombres_temporadas: {nombre_en_acta: set(temporadas)}. Mantiene lo que el usuario
    haya editado y solo anade los nombres nuevos (por defecto, equipo_id = nombre)."""
    alias = {}
    if ruta.is_file():
        try:
            df = pd.read_csv(ruta, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
            alias = {r["nombre_en_acta"]: (r["equipo_id"] or r["nombre_en_acta"]) for r in df.to_dict("records")}
        except Exception as e:  # noqa: BLE001
            print(f"Aviso: no se pudo leer {ruta.name} ({e}); se ignora.")
    nuevos = [n for n in sorted(nombres_temporadas) if n not in alias]
    for n in nuevos:
        alias[n] = n
    filas = [{"nombre_en_acta": n, "equipo_id": alias[n],
              "temporadas": ", ".join(sorted(nombres_temporadas.get(n, [])))} for n in sorted(alias)]
    if nuevos or not ruta.is_file():
        pd.DataFrame(filas).to_csv(ruta, sep=";", index=False, encoding="utf-8-sig")
    return alias, pd.DataFrame(filas)


# ----------------------------------------------------------------------------
# Construccion de la base de datos
# ----------------------------------------------------------------------------


def carpeta_coincide(temporada, ruta_rel):
    a, b = temporada.split("-")
    corto = f"{a[2:]}-{b[2:]}"
    return any(temporada in p or corto in p for p in ruta_rel.parts)


def construir(resultados, carpeta, jornadas_json, ruta_alias):
    errores, duplicados, validos = [], [], []
    vistos_cod, vistos_clave = {}, {}
    for ruta, res, err in sorted(resultados, key=lambda r: r[0]):
        rel = Path(ruta).relative_to(carpeta)
        if err:
            errores.append({"archivo": str(rel), "error": err})
            continue
        p = res["partido"]
        clave = (p["temporada"], p["jornada"], KT(p["equipo_local"]), KT(p["equipo_visitante"]))
        previo = (p["acta_id"] and vistos_cod.get(p["acta_id"])) or vistos_clave.get(clave)
        if previo:
            duplicados.append({"temporada": p["temporada"], "jornada": p["jornada"], "local": p["equipo_local"],
                               "visitante": p["equipo_visitante"], "archivo": str(rel), "duplicado_de": previo})
            continue
        vistos_clave[clave] = str(rel)
        if p["acta_id"]:
            vistos_cod[p["acta_id"]] = str(rel)
        validos.append((rel, res))

    # alias de equipos
    nombres = defaultdict(set)
    for _, res in validos:
        p = res["partido"]
        nombres[p["equipo_local"]].add(p["temporada"])
        nombres[p["equipo_visitante"]].add(p["temporada"])
    alias, df_alias = cargar_alias(ruta_alias, nombres)
    eid = lambda n: alias.get(n, n)  # noqa: E731

    partidos, alin, eventos, entren, avisos_l = [], [], [], [], []
    for rel, res in validos:
        p = res["partido"]
        mid = f"{p['temporada']}_J{p['jornada']:02d}_{slug(p['equipo_local'])}_vs_{slug(p['equipo_visitante'])}"
        av = list(res["avisos"])
        if not carpeta_coincide(p["temporada"], rel):
            av.append(f"el acta es de la temporada {p['temporada']} pero esta en la carpeta {rel.parent}")
        partidos.append({
            "partido_id": mid, **p,
            "equipo_local_id": eid(p["equipo_local"]), "equipo_visitante_id": eid(p["equipo_visitante"]),
            "n_avisos": len(av), "avisos": " | ".join(av), "archivo": str(rel), "carpeta": str(rel.parent),
        })
        for a in av:
            avisos_l.append({"partido_id": mid, "archivo": str(rel), "aviso": a})
        for eq, en in ((p["equipo_local"], p["entrenador_local"]), (p["equipo_visitante"], p["entrenador_visitante"])):
            entren.append({"partido_id": mid, "acta_id": p["acta_id"], "temporada": p["temporada"],
                           "jornada": p["jornada"], "fecha": p["fecha"], "equipo": eq, "equipo_id": eid(eq),
                           "entrenador": en, "entrenador_id": K(en)})
        for a in res["alineacion"]:
            alin.append({"partido_id": mid, "acta_id": p["acta_id"], "temporada": p["temporada"],
                         "jornada": p["jornada"], "fecha": p["fecha"], **a, "equipo_id": eid(a["equipo"]),
                         "jugador_id": K(a["jugador"])})
        for e in res["eventos"]:
            eventos.append({"partido_id": mid, "acta_id": p["acta_id"], "temporada": p["temporada"],
                            "jornada": p["jornada"], **e,
                            "equipo_id": eid(e["equipo"]) if e["equipo"] else "",
                            "persona_id": K(e["persona"])})

    cols_p = ["partido_id", "acta_id", "temporada", "competicion", "jornada", "fecha", "hora",
              "equipo_local", "equipo_visitante", "equipo_local_id", "equipo_visitante_id",
              "goles_local", "goles_visitante", "resultado_1x2", "marcador_fiable", "estadio", "ciudad",
              "arbitro_1", "arbitro_2", "arbitro_3", "cronometrador", "tecnico_video",
              "entrenador_local", "entrenador_visitante", "titulares_local", "titulares_visitante",
              "convocados_local", "convocados_visitante", "amarillas_local", "amarillas_visitante",
              "rojas_local", "rojas_visitante", "goles_penalti_local", "goles_penalti_visitante",
              "propia_puerta_a_favor_local", "propia_puerta_a_favor_visitante", "html",
              "n_avisos", "avisos", "archivo", "carpeta"]
    df_p = pd.DataFrame(partidos)
    df_p = df_p[[c for c in cols_p if c in df_p.columns]] if not df_p.empty else pd.DataFrame(columns=cols_p)
    df_a = pd.DataFrame(alin)
    df_e = pd.DataFrame(eventos)
    df_ent = pd.DataFrame(entren)
    if not df_e.empty:
        df_e["minuto"] = df_e["minuto"].astype("Int64")
        df_e["dorsal"] = df_e["dorsal"].astype("Int64")

    # --- Alineaciones (una fila por jugador y partido) con sus estadisticas
    df_al = pd.DataFrame()
    if not df_a.empty:
        c_gol, c_pen, c_pp, c_am, c_ro, c_dob = (Counter() for _ in range(6))
        if not df_e.empty:
            for e in df_e[df_e["rol"] == "jugador"].to_dict("records"):
                key = (e["partido_id"], e["persona_id"])
                t = e["tipo_evento"]
                if t == "gol":
                    c_gol[key] += 1
                elif t == "gol_penalti":
                    c_gol[key] += 1
                    c_pen[key] += 1
                elif t == "gol_propia_puerta":
                    c_pp[key] += 1
                elif t == "amonestacion":
                    c_am[key] += 1
                elif t == "expulsion":
                    c_ro[key] += 1
                    c_dob[key] += int(bool(e["doble_amarilla"]))
        pmap = df_p.set_index("partido_id").to_dict("index")
        emap = {(r["partido_id"], r["equipo"]): r["entrenador"] for r in df_ent.to_dict("records")}
        filas = []
        for a in df_a.to_dict("records"):
            pm = pmap[a["partido_id"]]
            loc = a["equipo"] == pm["equipo_local"]
            gf = pm["goles_local"] if loc else pm["goles_visitante"]
            gc = pm["goles_visitante"] if loc else pm["goles_local"]
            key = (a["partido_id"], a["jugador_id"])
            g, pen, pp, am, ro = c_gol[key], c_pen[key], c_pp[key], c_am[key], c_ro[key]
            filas.append({
                "partido_id": a["partido_id"], "acta_id": a["acta_id"], "temporada": a["temporada"],
                "jornada": a["jornada"], "fecha": a["fecha"], "equipo": a["equipo"], "equipo_id": a["equipo_id"],
                "rival": pm["equipo_visitante"] if loc else pm["equipo_local"],
                "rival_id": pm["equipo_visitante_id"] if loc else pm["equipo_local_id"],
                "condicion": "local" if loc else "visitante", "dorsal": a["dorsal"],
                "jugador": a["jugador"], "jugador_id": a["jugador_id"],
                "rol": a["rol"], "titular": int(a["rol"] == "titular"), "convocado": 1,
                "jugo_confirmado": int(a["rol"] == "titular" or g > 0 or pp > 0 or am > 0 or ro > 0),
                "goles": g, "goles_penalti": pen, "goles_propia_puerta": pp,
                "amarillas": am, "rojas": ro, "dobles_amarillas": c_dob[key],
                "entrenador": emap.get((a["partido_id"], a["equipo"]), ""),
                "goles_equipo": gf, "goles_rival": gc,
                "resultado_equipo": "V" if gf > gc else ("D" if gf < gc else "E"),
                "marcador_fiable": pm["marcador_fiable"],
            })
        df_al = pd.DataFrame(filas)

    # --- Jugadores_Temporada (desglosado por entrenador)
    df_jt = pd.DataFrame()
    if not df_al.empty:
        df_jt = (df_al.groupby(["temporada", "jugador_id", "equipo_id", "entrenador"], dropna=False)
                 .agg(jugador=("jugador", "first"), convocado=("convocado", "sum"), titular=("titular", "sum"),
                      jugo_confirmado=("jugo_confirmado", "sum"), goles=("goles", "sum"),
                      goles_penalti=("goles_penalti", "sum"), goles_propia_puerta=("goles_propia_puerta", "sum"),
                      amarillas=("amarillas", "sum"), rojas=("rojas", "sum"),
                      dobles_amarillas=("dobles_amarillas", "sum"))
                 .reset_index())
        df_jt["suplente"] = df_jt["convocado"] - df_jt["titular"]
        df_jt["pct_titular"] = (df_jt["titular"] / df_jt["convocado"]).round(3)
        df_jt["amarillas_por_convocatoria"] = (df_jt["amarillas"] / df_jt["convocado"]).round(3)
        df_jt = df_jt[["temporada", "jugador_id", "jugador", "equipo_id", "entrenador", "convocado", "titular",
                       "suplente", "pct_titular", "jugo_confirmado", "goles", "goles_penalti",
                       "goles_propia_puerta", "amarillas", "rojas", "dobles_amarillas",
                       "amarillas_por_convocatoria"]]

    # --- Equipos_Temporada
    df_et = pd.DataFrame()
    if not df_p.empty:
        filas = []
        for p in df_p.to_dict("records"):
            for lado, rival in (("local", "visitante"), ("visitante", "local")):
                gf, gc = p[f"goles_{lado}"], p[f"goles_{rival}"]
                filas.append({
                    "temporada": p["temporada"], "equipo_id": p[f"equipo_{lado}_id"], "gf": gf, "gc": gc,
                    "pg": int(gf > gc), "pe": int(gf == gc), "pp": int(gf < gc),
                    "pts": 3 if gf > gc else (1 if gf == gc else 0),
                    "amarillas": p[f"amarillas_{lado}"], "rojas": p[f"rojas_{lado}"],
                    "goles_penalti": p[f"goles_penalti_{lado}"],
                    "propia_puerta_a_favor": p[f"propia_puerta_a_favor_{lado}"],
                    "marcador_dudoso": int(not p["marcador_fiable"]),
                    "entrenador": p[f"entrenador_{lado}"] or "(sin entrenador en acta)",
                })
        long = pd.DataFrame(filas)
        df_et = (long.groupby(["temporada", "equipo_id"])
                 .agg(pj=("pts", "size"), pg=("pg", "sum"), pe=("pe", "sum"), pp=("pp", "sum"),
                      gf=("gf", "sum"), gc=("gc", "sum"), pts=("pts", "sum"),
                      amarillas=("amarillas", "sum"), rojas=("rojas", "sum"),
                      goles_penalti=("goles_penalti", "sum"),
                      propia_puerta_a_favor=("propia_puerta_a_favor", "sum"),
                      partidos_marcador_dudoso=("marcador_dudoso", "sum"))
                 .reset_index())
        df_et["dg"] = df_et["gf"] - df_et["gc"]
        df_et["tarjetas_total"] = df_et["amarillas"] + df_et["rojas"]
        ent_txt = {}
        for (t, e), g in long.groupby(["temporada", "equipo_id"]):
            c = g["entrenador"].value_counts()
            ent_txt[(t, e)] = "; ".join(f"{n} ({k})" for n, k in c.items())
        df_et["entrenadores"] = [ent_txt[(r.temporada, r.equipo_id)] for r in df_et.itertuples()]
        df_et = df_et.sort_values(["temporada", "pts", "dg", "gf"], ascending=[True, False, False, False])
        df_et["posicion_aprox"] = df_et.groupby("temporada").cumcount() + 1
        df_et = df_et[["temporada", "posicion_aprox", "equipo_id", "pj", "pg", "pe", "pp", "gf", "gc", "dg", "pts",
                       "amarillas", "rojas", "tarjetas_total", "goles_penalti", "propia_puerta_a_favor",
                       "entrenadores", "partidos_marcador_dudoso"]]

    # --- Arbitros y Arbitro_Jugador (los dos arbitros de pista de cada acta)
    df_arb, df_aj = pd.DataFrame(), pd.DataFrame()
    if not df_p.empty:
        ev_part = {}
        if not df_e.empty:
            for pid, g in df_e.groupby("partido_id"):
                ev_part[pid] = g
        filas = []
        for p in df_p.to_dict("records"):
            g = ev_part.get(p["partido_id"])
            am = int((g["tipo_evento"] == "amonestacion").sum()) if g is not None else 0
            ro = int((g["tipo_evento"] == "expulsion").sum()) if g is not None else 0
            pen = int((g["tipo_evento"] == "gol_penalti").sum()) if g is not None else 0
            for rol in ("arbitro_1", "arbitro_2", "arbitro_3", "cronometrador", "tecnico_video"):
                if p[rol]:
                    filas.append({"arbitro": p[rol], "arbitro_id": K(p[rol]), "temporada": p["temporada"],
                                  "rol": rol, "partido_id": p["partido_id"], "amarillas": am, "rojas": ro,
                                  "goles_penalti": pen})
        if filas:
            la = pd.DataFrame(filas)
            pista = la[la["rol"].isin(["arbitro_1", "arbitro_2"])]
            if not pista.empty:
                df_arb = (pista.groupby(["arbitro_id", "temporada"])
                          .agg(arbitro=("arbitro", "first"), partidos=("partido_id", "nunique"),
                               amarillas=("amarillas", "sum"), rojas=("rojas", "sum"),
                               goles_penalti=("goles_penalti", "sum")).reset_index())
                otros = (la[~la["rol"].isin(["arbitro_1", "arbitro_2"])]
                         .groupby(["arbitro_id", "temporada"])["partido_id"].nunique().rename("partidos_otro_rol"))
                df_arb = df_arb.merge(otros, on=["arbitro_id", "temporada"], how="left")
                df_arb["partidos_otro_rol"] = df_arb["partidos_otro_rol"].fillna(0).astype(int)
                df_arb["amarillas_por_partido"] = (df_arb["amarillas"] / df_arb["partidos"]).round(3)
                df_arb["rojas_por_partido"] = (df_arb["rojas"] / df_arb["partidos"]).round(3)
                df_arb = df_arb[["temporada", "arbitro_id", "arbitro", "partidos", "partidos_otro_rol", "amarillas",
                                 "rojas", "amarillas_por_partido", "rojas_por_partido", "goles_penalti"]]
                df_arb = df_arb.sort_values(["temporada", "partidos"], ascending=[True, False])

                # pares arbitro-jugador: partidos en que coinciden y tarjetas
                arb_partido = pista.groupby("partido_id")[["arbitro_id", "arbitro"]].apply(
                    lambda d: list(zip(d["arbitro_id"], d["arbitro"]))).to_dict()
                tarj = Counter()
                if not df_e.empty:
                    for e in df_e[(df_e["rol"] == "jugador") & df_e["tipo_evento"].isin(["amonestacion", "expulsion"])
                                  ].to_dict("records"):
                        tarj[(e["partido_id"], e["persona_id"], e["tipo_evento"])] += 1
                pares = defaultdict(lambda: {"jugador": "", "arbitro": "", "coinciden": 0, "jugo": 0,
                                             "am": 0, "ro": 0, "temps": set()})
                for a in df_al.to_dict("records"):
                    for aid, anom in set(arb_partido.get(a["partido_id"], [])):
                        d = pares[(aid, a["jugador_id"])]
                        d["jugador"], d["arbitro"] = a["jugador"], anom
                        d["coinciden"] += 1
                        d["jugo"] += a["jugo_confirmado"]
                        d["am"] += tarj[(a["partido_id"], a["jugador_id"], "amonestacion")]
                        d["ro"] += tarj[(a["partido_id"], a["jugador_id"], "expulsion")]
                        d["temps"].add(a["temporada"])
                df_aj = pd.DataFrame([
                    {"arbitro_id": k[0], "arbitro": v["arbitro"], "jugador_id": k[1], "jugador": v["jugador"],
                     "partidos_coinciden": v["coinciden"], "partidos_jugo_confirmado": v["jugo"],
                     "amarillas": v["am"], "rojas": v["ro"],
                     "amarillas_por_partido_coincidido": round(v["am"] / v["coinciden"], 3),
                     "temporadas": ", ".join(sorted(v["temps"]))} for k, v in pares.items()
                ]).sort_values(["amarillas", "partidos_coinciden"], ascending=False)

    # --- controles de completitud
    ctrl_j, ctrl_e, matrices, faltantes = [], [], {}, []
    jornada_por_carpeta = {k: v for k, v in jornadas_json.items() if v}
    if not df_p.empty:
        cod_por_carpeta = df_p.groupby("carpeta")["acta_id"].apply(set).to_dict()
        for temp, dfp in df_p.groupby("temporada"):
            equipos = sorted(set(dfp["equipo_local_id"]) | set(dfp["equipo_visitante_id"]))
            n_eq = len(equipos)
            esp_def = n_eq // 2
            n_j = 2 * (n_eq - 1)
            for j in range(1, max(n_j, int(dfp["jornada"].max())) + 1):
                sub = dfp[dfp["jornada"] == j]
                carpetas = list(sub["carpeta"].unique())
                tot = [jornada_por_carpeta[c]["total"] for c in carpetas if c in jornada_por_carpeta]
                if carpetas and len(tot) == len(carpetas):
                    esp, fuente = sum(tot), "_jornada.json"
                else:
                    esp, fuente = esp_def, "equipos/2"
                n = len(sub)
                est = "OK" if n == esp else ("SIN ACTAS" if n == 0 else ("INCOMPLETA" if n < esp else "SOBRAN"))
                ctrl_j.append({"temporada": temp, "jornada": j, "actas_encontradas": n, "actas_esperadas": esp,
                               "fuente_esperadas": fuente, "estado": est})
            pares_c = Counter(zip(dfp["equipo_local_id"], dfp["equipo_visitante_id"]))
            for loc in equipos:
                for vis in equipos:
                    if loc != vis:
                        c = pares_c.get((loc, vis), 0)
                        ctrl_e.append({"temporada": temp, "local": loc, "visitante": vis, "n_actas": c,
                                       "estado": "OK" if c == 1 else ("FALTA" if c == 0 else "DUPLICADO")})
            mat = pd.DataFrame(0, index=equipos, columns=equipos)
            for (loc, vis), c in pares_c.items():
                mat.loc[loc, vis] = c
            for e in equipos:
                mat.loc[e, e] = None
            mat.index.name = "local \\ visitante"
            matrices[temp] = mat
        for c, info in jornada_por_carpeta.items():
            hallados = cod_por_carpeta.get(c, set())
            temp = df_p[df_p["carpeta"] == c]["temporada"].mode()
            for cod, url in info["codigos"].items():
                if cod not in hallados:
                    faltantes.append({"carpeta": c, "temporada": temp.iloc[0] if len(temp) else "",
                                      "jornada": info["jornada"], "acta_id": cod, "url": url})
    df_cj = pd.DataFrame(ctrl_j, columns=["temporada", "jornada", "actas_encontradas", "actas_esperadas",
                                          "fuente_esperadas", "estado"])
    df_ce = pd.DataFrame(ctrl_e, columns=["temporada", "local", "visitante", "n_actas", "estado"])
    df_fal = pd.DataFrame(faltantes, columns=["carpeta", "temporada", "jornada", "acta_id", "url"])

    # --- resumen por temporada
    df_res = pd.DataFrame()
    if not df_p.empty:
        g = df_p.groupby("temporada")
        df_res = pd.DataFrame({
            "competicion": g["competicion"].agg(lambda s: " / ".join(sorted(set(s)))),
            "actas": g.size(),
            "jornadas": g["jornada"].nunique(),
            "equipos": g.apply(lambda d: len(set(d["equipo_local_id"]) | set(d["equipo_visitante_id"])),
                               include_groups=False),
            "actas_sin_algun_arbitro_pista": g.apply(
                lambda d: int((d["arbitro_1"].eq("") | d["arbitro_2"].eq("")).sum()), include_groups=False),
            "equipos_sin_entrenador": g.apply(lambda d: int(d["entrenador_local"].eq("").sum()
                                                             + d["entrenador_visitante"].eq("").sum()),
                                              include_groups=False),
            "actas_sin_html": g["html"].apply(lambda s: int((~s).sum())),
            "marcador_dudoso": g["marcador_fiable"].apply(lambda s: int((~s).sum())),
            "actas_con_avisos": g["n_avisos"].apply(lambda s: int((s > 0).sum())),
        }).reset_index()

    df_jug = pd.DataFrame()
    if not df_al.empty:
        df_jug = (df_al.groupby("jugador_id")
                  .agg(jugador=("jugador", "first"),
                       temporadas=("temporada", lambda s: ", ".join(sorted(set(s)))),
                       equipos=("equipo_id", lambda s: ", ".join(sorted(set(s)))),
                       partidos_convocado=("partido_id", "nunique")).reset_index())

    df_err = pd.DataFrame(errores, columns=["archivo", "error"])
    df_dup = pd.DataFrame(duplicados, columns=["temporada", "jornada", "local", "visitante", "archivo", "duplicado_de"])
    df_av = pd.DataFrame(avisos_l, columns=["partido_id", "archivo", "aviso"])
    tablas = {
        "LEEME": None,
        "Partidos": df_p, "Equipos_Temporada": df_et, "Entrenadores": df_ent, "Jugadores_Temporada": df_jt,
        "Alineaciones": df_al, "Eventos": df_e, "Arbitros": df_arb, "Arbitro_Jugador": df_aj,
        "Jugadores": df_jug, "resumen_temporadas": df_res,
        "control_jornadas": df_cj, "control_actas_faltantes": df_fal, "control_enfrentamientos": df_ce,
        "avisos": df_av, "errores_lectura": df_err, "duplicados": df_dup, "alias_equipos": df_alias,
    }
    return tablas, matrices


LEEME = [
    "BASE DE DATOS DE ACTAS (RFEF, futbol sala)",
    "",
    "HOJAS",
    "Partidos: un registro por partido. El resultado se calcula contando goles (el marcador de la web esta ofuscado).",
    "Equipos_Temporada: clasificacion calculada a partir de las actas leidas (posicion_aprox: puntos, dif. goles, goles a favor).",
    "Entrenadores: entrenador de cada equipo en cada partido (vacio = 'No presenta' en el acta).",
    "Jugadores_Temporada: por temporada, jugador, equipo y entrenador (permite separar cambios de entrenador).",
    "Alineaciones: un registro por jugador y partido (convocado, titular/suplente y sus eventos).",
    "Eventos: goles (normal, penalti, propia puerta), amonestaciones y expulsiones, con minuto y motivo.",
    "Arbitros / Arbitro_Jugador: tarjetas en los partidos de cada arbitro de pista (arbitro 1 y 2).",
    "control_*, avisos, errores_lectura, duplicados: calidad y completitud de los datos.",
    "alias_equipos: unifica nombres de equipo entre temporadas (se edita en alias_equipos.csv).",
    "",
    "LIMITACIONES (para la memoria)",
    "- No hay minutos jugados ni cambios: 'suplente' = esta en la lista del banquillo, no que haya jugado.",
    "  jugo_confirmado = 1 solo si es titular, marca gol o ve tarjeta.",
    "- El acta no dice que arbitro saca cada tarjeta: en Arbitros y Arbitro_Jugador se atribuye a los dos de pista.",
    "- Goles de penalti: solo se conocen los que acaban en gol; los penaltis fallados no constan.",
    "- Algunas actas listan solo 4 titulares; entonces no se sabe quien era el quinto.",
    "- Los nombres de personas se normalizan (sin acentos, mayusculas) pero pueden variar entre temporadas.",
    "- No se importan textos libres (observaciones, medicos, delegados, DNI/NIE): contienen datos personales.",
    "- Si faltan actas, la clasificacion calculada es parcial: revisa control_jornadas y control_actas_faltantes.",
]


# ----------------------------------------------------------------------------
# Escritura de Excel / CSV
# ----------------------------------------------------------------------------


def escribir_excel(tablas, matrices, salida):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    rojo = PatternFill("solid", fgColor="F8CBAD")
    verde = PatternFill("solid", fgColor="C6E0B4")
    with pd.ExcelWriter(salida, engine="openpyxl") as xw:
        for nombre, df in tablas.items():
            if nombre == "LEEME":
                pd.DataFrame({"": LEEME}).to_excel(xw, sheet_name="LEEME", index=False, header=False)
            else:
                (df if df is not None else pd.DataFrame()).to_excel(xw, sheet_name=nombre, index=False)
        for temp, mat in matrices.items():
            mat.to_excel(xw, sheet_name=f"matriz_{temp}"[:31])
        for ws in xw.book.worksheets:
            if ws.title == "LEEME":
                ws.column_dimensions["A"].width = 120
                ws["A1"].font = Font(bold=True, size=13)
                continue
            for c in ws[1]:
                c.font = Font(bold=True)
            es_matriz = ws.title.startswith("matriz_")
            ws.freeze_panes = "B2" if es_matriz else "A2"
            if ws.max_row > 1 and not es_matriz:
                ws.auto_filter.ref = ws.dimensions
            for i, col in enumerate(ws.columns, start=1):
                largo = max((len(str(c.value)) for c in col if c.value is not None), default=8)
                ws.column_dimensions[get_column_letter(i)].width = min(max(10, largo + 2), 60)
            if es_matriz:
                for fila in ws.iter_rows(min_row=2, min_col=2):
                    for c in fila:
                        if c.value == 0:
                            c.fill = rojo
                        elif c.value == 1:
                            c.fill = verde
            elif ws.title in ("control_jornadas", "control_enfrentamientos") and ws.max_row > 1:
                col_estado = [c.column for c in ws[1] if c.value == "estado"][0]
                for fila in ws.iter_rows(min_row=2):
                    c = fila[col_estado - 1]
                    c.fill = verde if c.value == "OK" else rojo


# ----------------------------------------------------------------------------
# Programa principal
# ----------------------------------------------------------------------------


def main():
    base = Path(__file__).resolve().parent
    defecto = base / "futsal" if (base / "futsal").is_dir() else base
    ap = argparse.ArgumentParser(description="Convierte actas JSON/HTML de la RFEF en una base de datos Excel/CSV")
    ap.add_argument("--carpeta", default=str(defecto),
                    help="carpeta con las temporadas (por defecto ./futsal si existe; si no, la carpeta del script)")
    ap.add_argument("--salida", default=str(base / "futsal_db.xlsx"), help="archivo Excel de salida")
    ap.add_argument("--alias", default=str(base / "alias_equipos.csv"), help="CSV de alias de equipos")
    ap.add_argument("--sin-csv", action="store_true", help="no generar la carpeta de CSV")
    args = ap.parse_args()

    carpeta = Path(args.carpeta).resolve()
    if not carpeta.is_dir():
        sys.exit(f"No existe la carpeta de actas: {carpeta}")
    salida = Path(args.salida).resolve()
    jsons = sorted(p for p in carpeta.rglob("*.json") if not p.name.startswith("_"))
    if not jsons:
        sys.exit(f"No se encontraron actas JSON dentro de {carpeta}")
    print(f"Leyendo {len(jsons)} actas JSON de {carpeta} ...")

    resultados = []
    for i, p in enumerate(jsons, start=1):
        resultados.append(trabajo(str(p)))
        if i % 100 == 0:
            print(f"  {i}/{len(jsons)}")

    jornadas_json = {}
    for p in carpeta.rglob("_jornada.json"):
        jornadas_json[str(p.parent.relative_to(carpeta))] = leer_jornada_json(p)

    tablas, matrices = construir(resultados, carpeta, jornadas_json, Path(args.alias).resolve())
    escribir_excel(tablas, matrices, salida)
    if not args.sin_csv:
        dir_csv = salida.parent / (salida.stem + "_csv")
        dir_csv.mkdir(exist_ok=True)
        for nombre, df in tablas.items():
            if df is not None:
                df.to_csv(dir_csv / f"{nombre}.csv", index=False, encoding="utf-8-sig")

    dfp = tablas["Partidos"]
    print("\n===== RESUMEN =====")
    print(f"Actas leidas correctamente : {len(dfp)}")
    print(f"Actas con error de lectura : {len(tablas['errores_lectura'])}")
    print(f"Actas duplicadas ignoradas : {len(tablas['duplicados'])}")
    if not dfp.empty:
        print(f"Actas con avisos           : {(dfp['n_avisos'] > 0).sum()}")
        print(f"Actas sin HTML             : {(~dfp['html']).sum()}  (sin HTML no se distinguen penaltis ni propias puertas)")
        for temp, g in dfp.groupby("temporada"):
            print(f"  Temporada {temp}: {len(g)} actas, {g['jornada'].nunique()} jornadas")
        cj, ce = tablas["control_jornadas"], tablas["control_enfrentamientos"]
        print(f"Jornadas no OK             : {(cj['estado'] != 'OK').sum()}")
        print(f"Actas que faltan (_jornada): {len(tablas['control_actas_faltantes'])}")
        print(f"Enfrentamientos sin acta   : {(ce['estado'] == 'FALTA').sum()}")
    print(f"\nExcel: {salida}")
    print(f"Alias de equipos (editable): {Path(args.alias).resolve()}")


if __name__ == "__main__":
    main()