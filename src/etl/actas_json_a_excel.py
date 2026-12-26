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
* Los goles se dividen en 'gol' (normal), 'gol_penalti' y 'gol_propia_puerta'. El tipo solo esta en el
  HTML (atributo title del icono). Un gol en propia puerta cuenta para el equipo CONTRARIO al del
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
from datetime import date, datetime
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
    if K(local).startswith("CARGANDO") or K(visit).startswith("CARGANDO"):
        raise ValueError("la pagina no termino de cargar al descargar el acta (equipo 'Cargando'): "
                         "hay que volver a descargarla")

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
            m = next((x for x in (RE_MIN.match(limpia(c)) for c in reversed(r or [])) if x), None)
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
            avisos.append("sin HTML: no se distinguen los goles en propia puerta")
    else:
        gh = goles_desde_html(ruta_html)
        if gh and not goles_j:  # el JSON no trae goles pero el HTML si: se usan los del HTML
            goles_j = [(m, n) for m, n, _ in gh]
            avisos.append(f"el JSON no trae goles: se usan los del HTML ({len(gh)})")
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
        "propia_puerta_a_favor_local": cuenta("gol_propia_puerta", local),
        "propia_puerta_a_favor_visitante": cuenta("gol_propia_puerta", visit),
        "html": not sin_html,
    }
    return {"partido": partido, "alineacion": alineacion, "eventos": eventos, "avisos": avisos}


# ---------------------------------------------------------------------------
# Fichas de partido de la web nueva (futsal.rfef.es): solo HTML, temporada 2024-25
# ---------------------------------------------------------------------------
MESES = {"ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6, "JUL": 7, "AGO": 8,
         "SEP": 9, "SET": 9, "OCT": 10, "NOV": 11, "DIC": 12}


def clasificar_icono(alt):
    """Tipo de evento a partir del texto (alt) del icono de la ficha."""
    a = K(alt)
    if not a:
        return "vacio"
    if "ENTRENADOR" in a:
        return "amonestacion_tec" if "AMARILLA" in a else ("expulsion_tec" if "ROJA" in a else "desconocido")
    if "PROPIA" in a:
        return "gol_propia_puerta"
    if "FALLAD" in a or "FALLO" in a:
        return "ignorar"  # penaltis fallados: no se guardan
    if a.startswith("GOL"):
        if "ANULAD" in a or "TANDA" in a:
            return "ignorar"
        return "gol"  # penalti, falta... todos son goles
    if "2A AMARILLA" in a or "SEGUNDA AMARILLA" in a:
        return "doble_amarilla"
    if "ROJA" in a:
        return "expulsion"
    if "AMARILLA" in a:
        return "amonestacion"
    if a in ("FALTA", "QUINTA FALTA", "LESIONADO", "FIN DEL ENCUENTRO", "DESCANSO"):
        return "ignorar"
    return "desconocido"


def parsear_partido_futsal(ruta_html):
    """Lee una ficha HTML de futsal.rfef.es y devuelve el mismo formato que parsear_acta."""
    from bs4 import BeautifulSoup

    sp = BeautifulSoup(Path(ruta_html).read_text(encoding="utf-8", errors="replace"), "html.parser")
    avisos = []
    cab = next((m for m in sp.select("div.match-header") if m.select_one(".content-match")), None)
    if cab is None or sp.select_one("#list_events_live") is None:
        raise ValueError("no parece una ficha de partido completa (faltan cabecera o eventos)")
    txt_cab = limpia(cab.get_text(" ", strip=True))
    mj = re.search(r"Jornada\s*(\d+)", txt_cab)
    if not mj:
        raise ValueError("no se encuentra la jornada")
    jornada = int(mj.group(1))
    b = cab.select_one("b.t-uc")
    competicion = limpia(b.get_text()) if b else ""
    nombres = [limpia(h.get_text()) for h in cab.select(".content-match h2.name")]
    if len(nombres) != 2 or not all(nombres):
        raise ValueError("no se pueden leer los nombres de los equipos")
    local, visit = nombres
    if K(local).startswith("CARGANDO") or K(visit).startswith("CARGANDO"):
        raise ValueError("ficha incompleta ('Cargando'): hay que volver a descargarla")

    dh = cab.select_one(".date-hour")
    md = re.search(r"(\d{1,2})\s+([A-Za-z\u00c0-\u00ff]{3})\w*\s+(\d{4}),?\s*(\d{1,2}:\d{2})?", dh.get_text(" ") if dh else "")
    if not md or K(md.group(2)) not in MESES:
        raise ValueError("no se encuentra la fecha")
    fecha = date(int(md.group(3)), MESES[K(md.group(2))], int(md.group(1)))
    hora = md.group(4) or ""
    temporada = f"{fecha.year}-{fecha.year + 1}" if fecha.month >= 7 else f"{fecha.year - 1}-{fecha.year}"

    arb = {"arbitro_1": "", "arbitro_2": "", "arbitro_3": "", "cronometrador": "", "tecnico_video": ""}
    estadio = ""
    for li in cab.select("ul.data-m li"):
        p_ = li.find("p")
        etiqueta = K(p_.get_text()) if p_ else ""
        valor = limpia(li.get_text(" ", strip=True).replace(p_.get_text(), "", 1)).strip(" ,") if p_ else ""
        m_ = re.search(r"ARBITRO\s*(\d)", etiqueta)
        if m_ and f"arbitro_{m_.group(1)}" in arb:
            arb[f"arbitro_{m_.group(1)}"] = valor
        elif "PABELLON" in etiqueta or "ESTADIO" in etiqueta:
            estadio = valor

    # --- plantillas y cuerpo tecnico: cuatro bloques (Cinco inicial, Suplentes, Convocados, Entrenador)
    roles = {"CINCO INICIAL": "titular", "SUPLENTES": "suplente", "CONVOCADOS": "convocado", "ENTRENADOR": "entrenador"}
    alineacion, entren = [], {local: [], visit: []}
    nombre_eq = {"team_local": local, "team_visitor": visit}
    otro = {local: visit, visit: local}
    roster = {}            # id de la web -> (equipo, nombre, dorsal, pid)
    crudos = []            # eventos leidos en las fichas de jugador y en el cuerpo tecnico
    vistos = set()
    for h in sp.select("div.table-detail-match > div.bg3"):
        rol = roles.get(K(h.get_text()))
        fila = h.find_next_sibling("div")
        if rol is None or fila is None:
            continue
        for clase, eq in nombre_eq.items():
            col = fila.select_one("div." + clase)
            if col is None:
                continue
            for bl in col.select("a.block, div.block"):
                nombre = limpia((bl.select_one(".name p.bold") or bl).get_text(" ", strip=True))
                if not nombre:
                    continue
                dors = bl.select_one(".r-dorsal")
                dorsal = int(dors.get_text(strip=True)) if dors and dors.get_text(strip=True).isdigit() else None
                if dorsal == 0:
                    dorsal = None
                href = bl.get("href", "") if bl.name == "a" else ""
                mid_ = re.search(r"/jugador/[^/]+/(\d+)", href)
                sid = mid_.group(1) if mid_ else ""
                pid = f"{K(nombre)}#{sid}" if sid else K(nombre)
                if rol == "entrenador":
                    entren[eq].append(nombre)
                else:
                    if (eq, pid) in vistos:
                        avisos.append(f"jugador repetido en la ficha: {nombre}")
                        continue
                    vistos.add((eq, pid))
                    pos = bl.select_one(".name div.color-main2")
                    alineacion.append({"equipo": eq, "rol": rol, "dorsal": dorsal, "jugador": nombre, "jugador_id": pid,
                                       "posicion": limpia(pos.get_text()).lower() if pos else ""})
                    if sid:
                        roster[sid] = (eq, nombre, dorsal, pid)
                for ic in bl.select(".actions .ico-actions"):
                    im = ic.find("img")
                    mn = ic.select_one(".minute-actions")
                    alt = im.get("alt", "") if im else ""
                    crudos.append({"alt": alt, "minuto": _minuto_txt(mn.get_text() if mn else ""),
                                   "equipo_ficha": eq, "nombre": nombre, "sid": sid, "pid": pid,
                                   "dorsal": dorsal, "tec": rol == "entrenador", "origen": "ficha"})

    # --- lista cronologica del partido: es la mas completa (hay fichas de jugador sin rellenar)
    tl = sp.select_one("#list_events_live")
    for ec in tl.select(".event-content"):
        mn = ec.select_one(".minute")
        minuto = _minuto_txt(mn.get_text() if mn else "")
        for lado, ev in enumerate(ec.select(".event")[:2]):
            im = ev.select_one("img.event-ico")
            a_ = ev.select_one("a[href*='/jugador/']")
            if im is None or a_ is None:
                continue
            av = ev.select_one(".event-avatar img")
            nombre = limpia((av.get("alt") if av else "") or (ev.select_one("h5.name") or a_).get_text(" "))
            nombre = re.sub(r"\[\d+-\d+\]", "", nombre).strip()
            mid_ = re.search(r"/jugador/[^/]+/(\d+)", a_.get("href", ""))
            sid = mid_.group(1) if mid_ else ""
            crudos.append({"alt": im.get("alt", ""), "minuto": minuto, "equipo_ficha": local if lado == 0 else visit,
                           "nombre": nombre, "sid": sid, "pid": f"{K(nombre)}#{sid}" if sid else K(nombre),
                           "dorsal": None, "tec": False, "origen": "lista"})

    eventos, claves, no_listados = [], set(), set()
    for c in crudos:
        tipo = clasificar_icono(c["alt"])
        if tipo in ("vacio", "ignorar"):
            continue
        if tipo == "desconocido":
            avisos.append(f"icono desconocido '{c['alt']}' ({c['nombre']}, min {c['minuto']})")
            continue
        es_pp = tipo == "gol_propia_puerta"
        sid, pid, nombre, dorsal = c["sid"], c["pid"], c["nombre"], c["dorsal"]
        if c["tec"] or tipo.endswith("_tec"):
            if c["origen"] == "lista":
                continue
            equipo_j, rol_ev = c["equipo_ficha"], "tecnico"
        else:
            rol_ev = "jugador"
            if sid in roster:
                equipo_j, nombre, dorsal, pid = roster[sid][0], roster[sid][1], roster[sid][2], roster[sid][3]
            else:
                # la lista cronologica pone el gol en propia puerta en el lado del equipo que se beneficia
                equipo_j = otro[c["equipo_ficha"]] if (es_pp and c["origen"] == "lista") else c["equipo_ficha"]
                if pid not in no_listados:
                    no_listados.add(pid)
                    alineacion.append({"equipo": equipo_j, "rol": "no_listado", "dorsal": dorsal,
                                       "jugador": nombre, "jugador_id": pid})
                    avisos.append(f"'{nombre}' tiene eventos pero no esta en las alineaciones de la ficha")
        clave = (pid, rol_ev, "amonestacion" if "amonest" in tipo else ("expulsion" if tipo in ("expulsion", "doble_amarilla", "expulsion_tec") else tipo), c["minuto"])
        if clave in claves:
            continue
        claves.add(clave)
        ev = {"minuto": c["minuto"], "equipo": equipo_j, "equipo_jugador": equipo_j, "persona": nombre,
              "persona_id": pid, "rol": rol_ev, "dorsal": dorsal, "motivo": "", "doble_amarilla": False}
        if tipo in ("gol", "gol_propia_puerta"):
            ev["tipo_evento"] = tipo
            if es_pp:
                ev["equipo"] = otro[equipo_j]
            elif "FALTA" in K(c["alt"]):
                ev["motivo"] = "gol de falta"
        elif tipo in ("amonestacion", "amonestacion_tec"):
            ev["tipo_evento"] = "amonestacion"
        elif tipo in ("expulsion", "expulsion_tec"):
            ev["tipo_evento"] = "expulsion"
        elif tipo == "doble_amarilla":
            ev.update(tipo_evento="expulsion", doble_amarilla=True, motivo="doble amarilla")
            avisos.append(f"doble amarilla/roja de {nombre} (min {c['minuto']}): comprobar que no sale ademas como amarilla")
        eventos.append(ev)
    eventos.sort(key=lambda e: (e["minuto"] if e["minuto"] is not None else 99, e["tipo_evento"]))

    tit = {eq: sum(1 for a in alineacion if a["equipo"] == eq and a["rol"] == "titular") for eq in (local, visit)}
    for eq in (local, visit):
        if not 4 <= tit[eq] <= 5:
            avisos.append(f"{tit[eq]} titulares de {eq} (se esperaban 4-5)")

    def cuenta(tipo_ev, eq):
        return sum(1 for e in eventos if e["tipo_evento"] == tipo_ev and e["equipo"] == eq)

    gl = cuenta("gol", local) + cuenta("gol_propia_puerta", local)
    gv = cuenta("gol", visit) + cuenta("gol_propia_puerta", visit)
    fiable = True
    mr = re.search(r"(\d+)\s*-\s*(\d+)", (sp.select_one("#result_match") or cab).get_text(" "))
    if mr:
        if (int(mr.group(1)), int(mr.group(2))) != (gl, gv):
            falta = int(mr.group(1)) + int(mr.group(2)) - gl - gv
            avisos.append(f"marcador de la cabecera {mr.group(1)}-{mr.group(2)} distinto de los goles de la ficha {gl}-{gv}"
                          + (f": faltan {falta} gol(es) sin jugador en la ficha" if falta > 0 else ""))
            fiable = False
            gl, gv = int(mr.group(1)), int(mr.group(2))
    else:
        avisos.append("no se ha podido leer el marcador de la cabecera (se usan los goles de la ficha)")
        fiable = False

    ent = [" ; ".join(entren[local]), " ; ".join(entren[visit])]
    partido = {
        "acta_id": "", "temporada": temporada, "competicion": competicion, "jornada": jornada,
        "fecha": fecha, "hora": hora, "equipo_local": local, "equipo_visitante": visit,
        "goles_local": gl, "goles_visitante": gv,
        "resultado_1x2": "1" if gl > gv else ("2" if gl < gv else "X"),
        "marcador_fiable": fiable, "estadio": estadio, "ciudad": "", **arb,
        "entrenador_local": ent[0], "entrenador_visitante": ent[1],
        "titulares_local": tit[local], "titulares_visitante": tit[visit],
        "convocados_local": sum(1 for a in alineacion if a["equipo"] == local),
        "convocados_visitante": sum(1 for a in alineacion if a["equipo"] == visit),
        "amarillas_local": cuenta("amonestacion", local), "amarillas_visitante": cuenta("amonestacion", visit),
        "rojas_local": cuenta("expulsion", local), "rojas_visitante": cuenta("expulsion", visit),
        "propia_puerta_a_favor_local": cuenta("gol_propia_puerta", local),
        "propia_puerta_a_favor_visitante": cuenta("gol_propia_puerta", visit),
        "html": True,
    }
    return {"partido": partido, "alineacion": alineacion, "eventos": eventos, "avisos": avisos}


def _minuto_txt(t):
    m = re.match(r"\s*(\d+)", t or "")
    return int(m.group(1)) if m else None


def trabajo_html(ruta_html):
    try:
        return ruta_html, parsear_partido_futsal(ruta_html), None
    except Exception as e:  # noqa: BLE001
        return ruta_html, None, f"{type(e).__name__}: {e}"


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
    """nombres_temporadas: {nombre_en_acta: set(temporadas)}.
    Devuelve ({KT(nombre): equipo_id}, DataFrame). Los nombres se comparan SIN mayusculas,
    tildes, enes ni signos (KT), asi que 'Iluminación' y 'ILUMINACION' son el mismo equipo.
    Mantiene lo que el usuario haya editado y solo anade los nombres nuevos
    (por defecto, equipo_id = nombre tal como sale en el acta)."""
    filas, por_clave = [], {}
    if ruta.is_file():
        try:
            df = pd.read_csv(ruta, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
            for r in df.to_dict("records"):
                n = r.get("nombre_en_acta", "").strip()
                if not n or K(n).startswith("CARGANDO") or KT(n) in por_clave:
                    continue
                por_clave[KT(n)] = r.get("equipo_id", "").strip() or n
                filas.append({"nombre_en_acta": n, "equipo_id": por_clave[KT(n)]})
        except Exception as e:  # noqa: BLE001
            print(f"Aviso: no se pudo leer {ruta.name} ({e}); se ignora.")
    nuevos = False
    for n in sorted(nombres_temporadas):
        if KT(n) not in por_clave:
            por_clave[KT(n)] = n
            filas.append({"nombre_en_acta": n, "equipo_id": n})
            nuevos = True
    temps = defaultdict(set)
    for n, ts in nombres_temporadas.items():
        temps[KT(n)] |= set(ts)
    for f in filas:
        f["temporadas"] = ", ".join(sorted(temps.get(KT(f["nombre_en_acta"]), [])))
    df_out = pd.DataFrame(filas, columns=["nombre_en_acta", "equipo_id", "temporadas"])
    if nuevos or not ruta.is_file():
        df_out.to_csv(ruta, sep=";", index=False, encoding="utf-8-sig")
    return por_clave, df_out


# ----------------------------------------------------------------------------
# Construccion de la base de datos
# ----------------------------------------------------------------------------


def carpeta_coincide(temporada, ruta_rel):
    a, b = temporada.split("-")
    corto = f"{a[2:]}-{b[2:]}"
    return any(temporada in p or corto in p for p in ruta_rel.parts)


# ----------------------------------------------------------------------------
# Alias de jugadores (mismo mecanismo que alias_equipos.csv)
# ----------------------------------------------------------------------------


def _tokens(nombre):
    return [t for t in re.split(r"[^A-Z0-9]+", K(nombre.split("#")[0])) if t]


def cargar_alias_jugadores(ruta, info):
    """info: {id_original: {"nombre", "equipos": set, "temporadas": set}} (lo que hay en las actas).
    Devuelve ({id_original: jugador_id}, DataFrame). Mantiene lo que hayas editado en la columna
    jugador_id y anade los jugadores nuevos (por defecto jugador_id = id_original).
    Para unir dos nombres del mismo jugador, pon en jugador_id de la fila nueva el id de la antigua."""
    previo = {}
    if ruta.is_file():
        try:
            df = pd.read_csv(ruta, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
            for r in df.to_dict("records"):
                o = r.get("id_original", "").strip()
                if o:
                    previo[o] = r.get("jugador_id", "").strip() or o
        except Exception as e:  # noqa: BLE001
            print(f"Aviso: no se pudo leer {ruta.name} ({e}); se ignora.")
    ids = set(info) | set(previo)
    mapa_bruto = {o: previo.get(o, o) for o in ids}

    def resolver(o):  # por si A -> B y B -> C
        for _ in range(10):
            n = mapa_bruto.get(o, o)
            if n == o:
                break
            o = n
        return o

    mapa = {o: resolver(o) for o in ids}

    # sugerencias: ids de la web nueva (con #) que se parecen a nombres antiguos
    antiguos = [(o, _tokens(v["nombre"])) for o, v in info.items() if "#" not in o]
    filas = []
    for o in sorted(ids, key=lambda x: (K((info.get(x) or {}).get("nombre", x.split("#")[0])), x)):
        v = info.get(o, {"nombre": o.split("#")[0], "equipos": set(), "temporadas": set()})
        sug = ""
        if "#" in o and mapa[o] == o:
            tk = _tokens(v["nombre"])
            cand = [a for a, ta in antiguos if tk and all(
                any(x == t or (len(t) >= 3 and x.startswith(t)) for x in ta) for t in tk)]
            if 0 < len(cand) <= 4:
                sug = " | ".join(cand)
            elif cand:
                sug = f"({len(cand)} posibles: demasiados)"
        filas.append({"id_original": o, "jugador_id": mapa_bruto[o], "nombre": v["nombre"],
                      "equipos": ", ".join(sorted(v["equipos"])), "temporadas": ", ".join(sorted(v["temporadas"])),
                      "sugerencias": sug})
    df_out = pd.DataFrame(filas, columns=["id_original", "jugador_id", "nombre", "equipos", "temporadas",
                                          "sugerencias"])
    try:
        df_out.to_csv(ruta, sep=";", index=False, encoding="utf-8-sig")
    except PermissionError:
        print(f"Aviso: no se pudo escribir {ruta.name} (esta abierto en Excel?). Se usa el contenido anterior.")
    return mapa, df_out


# ----------------------------------------------------------------------------
# Esquema relacional basico: 4 bloques (jugadores, equipos, partidos, eventos)
# Solo hay datos que NO se pueden sacar de otras tablas.
# ----------------------------------------------------------------------------


def _moda(s):
    s = s.dropna()
    s = s[s.astype(str) != ""]
    return s.mode().iloc[0] if len(s) else ""


def construir_esquema(df_p, df_al, df_e, eid):
    """Devuelve las tablas de los 4 bloques a partir de las tablas base ya construidas."""
    B = {}
    orden = {pid: i for i, pid in enumerate(df_p["partido_id"])}

    # ================= 4. EVENTOS (goles, autogoles, tarjetas) =================
    cols_ev = ["evento_id", "partido_id", "minuto", "tipo_evento", "equipo_id", "jugador_id", "jugador", "rol",
               "doble_amarilla"]
    if df_e.empty:
        B["4_eventos"] = pd.DataFrame(columns=cols_ev)
    else:
        ev = df_e.copy()
        ev["equipo_id"] = ev["equipo_jugador"].map(lambda n: eid(n) if n else "")  # equipo DEL JUGADOR
        ev["_o"] = ev["partido_id"].map(orden)
        ev["_m"] = pd.to_numeric(ev["minuto"], errors="coerce").fillna(99)
        ev["_i"] = range(len(ev))
        ev = ev.sort_values(["_o", "_m", "_i"]).reset_index(drop=True)
        ev["evento_id"] = ev["partido_id"] + "_e" + (ev.groupby("partido_id").cumcount() + 1).astype(str).str.zfill(2)
        ev["minuto"] = pd.to_numeric(ev["minuto"], errors="coerce").astype("Int64")
        B["4_eventos"] = ev.rename(columns={"persona_id": "jugador_id", "persona": "jugador"})[cols_ev]

    # ================= 3. PARTIDOS =================
    cols_p3 = ["partido_id", "temporada", "jornada", "fecha", "equipo_local_id", "equipo_visitante_id",
               "goles_local", "goles_visitante", "estadio", "arbitro_1", "arbitro_2", "fuente"]
    d3 = df_p.copy()
    d3["fuente"] = d3["fuente"].map(lambda f: "MANUAL" if f == "MANUAL" else "acta") if "fuente" in d3 else "acta"
    d3 = d3[[c for c in cols_p3 if c in d3.columns]]
    B["3_partidos"] = d3.sort_values(["temporada", "jornada", "fecha", "equipo_local_id"]).reset_index(drop=True)

    # ================= 2. EQUIPOS =================
    filas = []
    for p in df_p.to_dict("records"):
        for lado, rival in (("local", "visitante"), ("visitante", "local")):
            gf, gc = p[f"goles_{lado}"], p[f"goles_{rival}"]
            filas.append({"temporada": p["temporada"], "equipo_id": p[f"equipo_{lado}_id"], "gf": gf, "gc": gc,
                          "pg": int(gf > gc), "pe": int(gf == gc), "pp": int(gf < gc),
                          "pts": 3 if gf > gc else (1 if gf == gc else 0)})
    if filas:
        long = pd.DataFrame(filas)
        et = (long.groupby(["temporada", "equipo_id"])
              .agg(pj=("pts", "size"), pg=("pg", "sum"), pe=("pe", "sum"), pp=("pp", "sum"),
                   gf=("gf", "sum"), gc=("gc", "sum"), pts=("pts", "sum")).reset_index())
        et["_dg"] = et["gf"] - et["gc"]
        et = et.sort_values(["temporada", "pts", "_dg", "gf"], ascending=[True, False, False, False])
        et["posicion_calculada"] = et.groupby("temporada").cumcount() + 1
        B["2_equipo_temporada"] = et[["temporada", "posicion_calculada", "equipo_id", "pj", "pg", "pe", "pp",
                                      "gf", "gc", "pts"]].reset_index(drop=True)
        B["2_equipos"] = (et.groupby("equipo_id")["temporada"].agg(lambda s: ", ".join(sorted(s)))
                          .rename("temporadas").reset_index())
    else:
        B["2_equipo_temporada"] = pd.DataFrame()
        B["2_equipos"] = pd.DataFrame()

    # ================= 1. JUGADORES =================
    if not df_al.empty:
        al = df_al.copy()
        al["titular"] = (al["rol"] == "titular").astype(int)
        jt = (al.groupby(["temporada", "jugador_id", "equipo_id"], dropna=False)
              .agg(partidos_convocado=("partido_id", "nunique"), titularidades=("titular", "sum"),
                   goles=("goles", "sum"), goles_penalti=("goles_penalti", "sum"),
                   autogoles=("goles_propia_puerta", "sum"),
                   amarillas=("amarillas", "sum"), rojas=("rojas", "sum"))
              .reset_index().sort_values(["temporada", "equipo_id", "jugador_id"]).reset_index(drop=True))
        B["1_jugador_temporada"] = jt

        ficha = (al.groupby("jugador_id")
                 .agg(jugador=("jugador", "first"), posicion=("posicion", _moda), goles_total=("goles", "sum"),
                      goles_penalti_total=("goles_penalti", "sum"), autogoles_total=("goles_propia_puerta", "sum"))
                 .reset_index().sort_values("jugador").reset_index(drop=True))
        B["1_jugadores"] = ficha

        al["dorsal"] = pd.to_numeric(al["dorsal"], errors="coerce").astype("Int64")
        B["1_jugador_partido"] = al[["partido_id", "equipo_id", "jugador_id", "dorsal", "rol", "goles",
                                     "goles_penalti", "goles_propia_puerta", "amarillas", "rojas"]].rename(
            columns={"goles_propia_puerta": "autogoles"})
    else:
        for k in ("1_jugador_temporada", "1_jugadores", "1_jugador_partido"):
            B[k] = pd.DataFrame()
    return B


def construir(resultados, carpeta, jornadas_json, ruta_alias, ruta_alias_j):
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

    # orden: temporada mas antigua primero y, dentro de cada una, jornada 1, 2, 3...
    validos.sort(key=lambda v: (v[1]["partido"]["temporada"], v[1]["partido"]["jornada"],
                                v[1]["partido"]["fecha"] or date.max, str(v[0])))

    # alias de equipos (se comparan sin mayusculas, tildes, enes ni signos)
    nombres = defaultdict(set)
    for _, res in validos:
        p = res["partido"]
        nombres[p["equipo_local"]].add(p["temporada"])
        nombres[p["equipo_visitante"]].add(p["temporada"])
    por_clave, df_alias = cargar_alias(ruta_alias, nombres)
    eid = lambda n: por_clave.get(KT(n), n)  # noqa: E731

    partidos, alin, eventos, entren, avisos_l = [], [], [], [], []
    ids_usados = set()
    for rel, res in validos:
        p = res["partido"]
        # partido_id: temporada, jornada, id del local e id del visitante
        mid = f"{p['temporada']}_{p['jornada']:02d}_{eid(p['equipo_local'])}_{eid(p['equipo_visitante'])}"
        if mid in ids_usados:
            mid = f"{mid}_{p['acta_id']}"
        ids_usados.add(mid)
        av = list(res["avisos"])
        if not carpeta_coincide(p["temporada"], rel):
            av.append(f"el acta es de la temporada {p['temporada']} pero esta en la carpeta {rel.parent}")
        partidos.append({
            "partido_id": mid, **p,
            "equipo_local_id": eid(p["equipo_local"]), "equipo_visitante_id": eid(p["equipo_visitante"]),
            "n_avisos": len(av), "avisos": " | ".join(av), "archivo": str(rel), "carpeta": str(rel.parent),
            "fuente": p.get("fuente", "acta"),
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
                         "jugador_id": a.get("jugador_id") or K(a["jugador"])})
        for e in res["eventos"]:
            eventos.append({"partido_id": mid, "acta_id": p["acta_id"], "temporada": p["temporada"],
                            "jornada": p["jornada"], **e,
                            "equipo_id": eid(e["equipo"]) if e["equipo"] else "",
                            "persona_id": e.get("persona_id") or K(e["persona"])})
    # --- alias de jugadores: une los distintos nombres de un mismo jugador (alias_jugadores.csv)
    info_j = {}
    for a in alin:
        d = info_j.setdefault(a["jugador_id"], {"nombre": a["jugador"], "equipos": set(), "temporadas": set()})
        d["equipos"].add(a["equipo_id"])
        d["temporadas"].add(a["temporada"])
    for e in eventos:
        if e["rol"] == "jugador":
            d = info_j.setdefault(e["persona_id"], {"nombre": e["persona"], "equipos": set(), "temporadas": set()})
            d["equipos"].add(eid(e["equipo_jugador"]))
            d["temporadas"].add(e["temporada"])
    mapa_j, df_alias_j = cargar_alias_jugadores(ruta_alias_j, info_j)
    for a in alin:
        a["jugador_id"] = mapa_j.get(a["jugador_id"], a["jugador_id"])
    for e in eventos:
        if e["rol"] == "jugador":
            e["persona_id"] = mapa_j.get(e["persona_id"], e["persona_id"])


    cols_p = ["partido_id", "acta_id", "temporada", "competicion", "jornada", "fecha", "hora",
              "equipo_local", "equipo_visitante", "equipo_local_id", "equipo_visitante_id",
              "goles_local", "goles_visitante", "resultado_1x2", "marcador_fiable", "estadio", "ciudad",
              "arbitro_1", "arbitro_2", "arbitro_3", "cronometrador", "tecnico_video",
              "entrenador_local", "entrenador_visitante", "titulares_local", "titulares_visitante",
              "convocados_local", "convocados_visitante", "amarillas_local", "amarillas_visitante",
              "rojas_local", "rojas_visitante",
              "propia_puerta_a_favor_local", "propia_puerta_a_favor_visitante", "html", "fuente",
              "n_avisos", "avisos", "archivo", "carpeta"]
    df_p = pd.DataFrame(partidos)
    df_p = df_p[[c for c in cols_p if c in df_p.columns]] if not df_p.empty else pd.DataFrame(columns=cols_p)
    df_a = pd.DataFrame(alin)
    df_e = pd.DataFrame(eventos)
    df_ent = pd.DataFrame(entren)
    if not df_e.empty:
        df_e["minuto"] = df_e["minuto"].astype("Int64")
        df_e["dorsal"] = df_e["dorsal"].astype("Int64")

    # --- una fila por jugador y partido (con sus goles y tarjetas)
    df_al = pd.DataFrame()
    if not df_a.empty:
        c_gol, c_pen, c_pp, c_am, c_ro = (Counter() for _ in range(5))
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
        filas = []
        for a in df_a.to_dict("records"):
            key = (a["partido_id"], a["jugador_id"])
            filas.append({
                "partido_id": a["partido_id"], "temporada": a["temporada"], "jornada": a["jornada"],
                "equipo_id": a["equipo_id"], "jugador_id": a["jugador_id"], "jugador": a["jugador"],
                "dorsal": a["dorsal"], "posicion": a.get("posicion", ""), "rol": a["rol"],
                "goles": c_gol[key], "goles_penalti": c_pen[key], "goles_propia_puerta": c_pp[key],
                "amarillas": c_am[key], "rojas": c_ro[key],
            })
        df_al = pd.DataFrame(filas)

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

    df_err = pd.DataFrame(errores, columns=["archivo", "error"])
    df_dup = pd.DataFrame(duplicados, columns=["temporada", "jornada", "local", "visitante", "archivo", "duplicado_de"])
    df_av = pd.DataFrame(avisos_l, columns=["partido_id", "archivo", "aviso"])
    esquema = construir_esquema(df_p, df_al, df_e, eid)
    tablas = {
        "LEEME": None,
        **{k: esquema[k] for k in ("1_jugadores", "1_jugador_temporada", "1_jugador_partido",
                                   "2_equipos", "2_equipo_temporada", "3_partidos", "4_eventos")},
        "control_jornadas": df_cj, "control_actas_faltantes": df_fal, "control_enfrentamientos": df_ce,
        "avisos": df_av, "errores_lectura": df_err, "duplicados": df_dup,
        "alias_equipos": df_alias, "alias_jugadores": df_alias_j,
    }
    return tablas, matrices, df_p


HOJAS_BASE = {"LEEME", "1_jugadores", "1_jugador_temporada", "1_jugador_partido", "2_equipos",
              "2_equipo_temporada", "3_partidos", "4_eventos", "control_jornadas", "control_actas_faltantes",
              "control_enfrentamientos", "avisos", "errores_lectura", "duplicados", "alias_equipos",
              "alias_jugadores"}

LEEME = [
    "BASE DE DATOS DE FUTBOL SALA (Primera Division) - BASICA, 4 BLOQUES",
    "Solo guarda lo que sale de las actas y NO se puede sacar de otras tablas (medias, ratios, variaciones... se calculan aparte).",
    "",
    "1_ JUGADORES",
    "  1_jugadores: una fila por jugador (nombre, posicion si se conoce, goles_total, goles_penalti_total y autogoles_total).",
    "  1_jugador_temporada: por temporada y equipo: partidos_convocado, titularidades, goles, autogoles, amarillas, rojas.",
    "  1_jugador_partido: una fila por jugador y partido (rol, dorsal, goles, autogoles, amarillas, rojas). Tabla base.",
    "2_ EQUIPOS",
    "  2_equipos: un registro por club y las temporadas en que aparece.",
    "  2_equipo_temporada: clasificacion calculada (pj, pg, pe, pp, gf, gc, pts y posicion).",
    "3_ PARTIDOS",
    "  3_partidos: temporada, jornada, fecha, equipos local y visitante, goles, estadio, arbitros y fuente.",
    "4_ EVENTOS",
    "  4_eventos: goles, autogoles, amarillas y rojas con minuto, jugador y su equipo.",
    "OTRAS HOJAS",
    "  control_*, avisos, errores_lectura, duplicados: calidad y completitud.",
    "  alias_equipos / alias_jugadores: unifican nombres (se editan en alias_equipos.csv y alias_jugadores.csv).",
    "",
    "CLAVES Y CRITERIOS",
    "  partido_id = temporada_jornada_idLocal_idVisitante. equipo_id sale de alias_equipos.csv.",
    "  jugador_id sale de alias_jugadores.csv: por defecto es el nombre normalizado (en 2024-25 'NOMBRE#id' de la web);",
    "  para unir dos nombres del mismo jugador, escribe en la columna jugador_id de la fila nueva el id de la antigua.",
    "  Los goles se dividen en 'gol' (normal), 'gol_penalti' y 'gol_propia_puerta' (autogol): en 4_eventos el autogol lleva el",
    "  equipo_id del jugador que lo marca y el gol cuenta para el RIVAL.",
    "  goles = TOTAL de goles marcados por el jugador (normales + penaltis, sin autogoles); goles_penalti = cuantos de esos fueron",
    "  de penalti; autogoles = en propia puerta (columna aparte, no suma en goles). Las tarjetas son de JUGADORES (las del cuerpo tecnico no se guardan).",
    "  rol: titular / suplente (banquillo) / convocado / no_listado (solo fichas 2024-25).",
    "  fuente = MANUAL: partido sin acta cuyo resultado se apunto a mano (partidos_manuales.json): sin eventos ni alineaciones.",
    "",
    "LIMITACIONES (para la memoria)",
    "- No hay minutos jugados ni cambios: 'suplente' = esta en la lista del banquillo, no que haya jugado.",
    "  Por eso no hay 'partidos jugados' exactos: solo partidos_convocado y titularidades.",
    "- Algunas actas listan solo 4 titulares; entonces no se sabe quien era el quinto.",
    "- Los nombres de personas se normalizan (sin acentos, mayusculas) pero pueden variar entre temporadas: usa alias_jugadores.csv.",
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
    root = Path(__file__).resolve().parents[2]
    ref = root / "data" / "reference"
    ap = argparse.ArgumentParser(description="Convierte actas JSON/HTML de la RFEF en una base de datos Excel/CSV")
    ap.add_argument("--carpeta", default=str(root / "data" / "raw"),help="carpeta con las temporadas (por defecto ./futsal si existe; si no, la carpeta del script)")
    ap.add_argument("--salida", default=str(root / "data" / "processed" / "futsal_db.xlsx"), help="archivo Excel de salida")
    ap.add_argument("--alias", default=str(ref / "alias_equipos.csv"), help="CSV de alias de equipos")
    ap.add_argument("--alias-jugadores", default=str(ref / "alias_jugadores.csv"), help="CSV de alias de jugadores")
    ap.add_argument("--manuales", default=str(ref / "partidos_manuales.json"), help="JSON con los partidos sin acta (lo genera anadir_partidos_faltantes.py)")
    ap.add_argument("--sin-csv", action="store_true", help="no generar la carpeta de CSV")
    ap.add_argument("--completo", action="store_true", help=argparse.SUPPRESS)  # ya no hace nada (se mantiene por compatibilidad)
    args = ap.parse_args()


    carpeta = Path(args.carpeta).resolve()
    if not carpeta.is_dir():
        sys.exit(f"No existe la carpeta de actas: {carpeta}")
    salida = Path(args.salida).resolve()

    salida.parent.mkdir(parents=True, exist_ok=True)
    for ruta_ref in (args.alias, args.alias_jugadores, args.manuales):
        Path(ruta_ref).resolve().parent.mkdir(parents=True, exist_ok=True)


    ignorar = {"partidos_manuales.json"}
    jsons = sorted(p for p in carpeta.rglob("*.json")
                   if not p.name.startswith("_") and p.name not in ignorar
                   and not any(parte.startswith(".") for parte in p.relative_to(carpeta).parts))
    htmls = sorted(p for p in carpeta.rglob("Partido_*.html")
                   if not any(parte.startswith(".") for parte in p.relative_to(carpeta).parts))
    if not jsons and not htmls:
        sys.exit(f"No se encontraron actas JSON ni fichas Partido_*.html dentro de {carpeta}")
    print(f"Leyendo {len(jsons)} actas JSON y {len(htmls)} fichas HTML (web nueva) de {carpeta} ...")

    resultados = []
    for i, p in enumerate(jsons, start=1):
        resultados.append(trabajo(str(p)))
        if i % 100 == 0:
            print(f"  {i}/{len(jsons)}")
    for p in htmls:
        resultados.append(trabajo_html(str(p)))

    # partidos sin acta publicada: resultado apuntado a mano (lo rellena anadir_partidos_faltantes.py)
    n_manuales = 0
    ruta_man = Path(args.manuales)
    if ruta_man.is_file():
        try:
            for i, m in enumerate(json.loads(ruta_man.read_text(encoding="utf-8")), start=1):
                gl, gv = int(m["goles_local"]), int(m["goles_visitante"])
                part = {
                    "acta_id": "", "temporada": m["temporada"], "competicion": "", "jornada": int(m["jornada"]),
                    "fecha": None, "hora": "", "equipo_local": m["local"], "equipo_visitante": m["visitante"],
                    "goles_local": gl, "goles_visitante": gv,
                    "resultado_1x2": "1" if gl > gv else ("2" if gl < gv else "X"), "marcador_fiable": True,
                    "estadio": "", "ciudad": "", "arbitro_1": "", "arbitro_2": "", "arbitro_3": "",
                    "cronometrador": "", "tecnico_video": "", "entrenador_local": "", "entrenador_visitante": "",
                    "titulares_local": 0, "titulares_visitante": 0, "convocados_local": 0, "convocados_visitante": 0,
                    "amarillas_local": 0, "amarillas_visitante": 0, "rojas_local": 0, "rojas_visitante": 0,
                    "propia_puerta_a_favor_local": 0, "propia_puerta_a_favor_visitante": 0,
                    "html": False, "fuente": "MANUAL",
                }
                resultados.append((str(carpeta / "partidos_manuales" / f"manual_{i}.json"),
                                   {"partido": part, "alineacion": [], "eventos": [],
                                    "avisos": ["sin acta: solo se conoce el resultado (apuntado a mano)"]}, None))
                n_manuales += 1
        except Exception as e:  # noqa: BLE001
            print(f"Aviso: no se pudo leer {ruta_man.name} ({e}); se ignoran los partidos manuales.")
    if n_manuales:
        print(f"  + {n_manuales} partidos con resultado apuntado a mano ({ruta_man.name})")

    jornadas_json = {}
    for p in carpeta.rglob("_jornada.json"):
        jornadas_json[str(p.parent.relative_to(carpeta))] = leer_jornada_json(p)

    tablas, matrices, df_full = construir(resultados, carpeta, jornadas_json, Path(args.alias).resolve(),
                                          Path(args.alias_jugadores).resolve())
    cj, ce = tablas["control_jornadas"], tablas["control_enfrentamientos"]
    tablas = {k: v for k, v in tablas.items() if k in HOJAS_BASE}
    matrices = {}


    salida.parent.mkdir(parents=True, exist_ok=True)

    escribir_excel(tablas, matrices, salida)
    if not args.sin_csv:
        dir_csv = salida.parent / (salida.stem + "_csv")
        dir_csv.mkdir(parents=True, exist_ok=True)
        for nombre, df in tablas.items():
            if df is not None:
                df.to_csv(dir_csv / f"{nombre}.csv", index=False, encoding="utf-8-sig")

    n_man_res = int((df_full["fuente"] == "MANUAL").sum()) if "fuente" in df_full.columns else 0
    dfp = df_full[df_full["fuente"] != "MANUAL"] if n_man_res else df_full
    print("\n===== RESUMEN =====")
    print(f"Actas leidas correctamente : {len(dfp)}   (+ {n_man_res} partidos con resultado apuntado a mano)")
    print(f"Actas con error de lectura : {len(tablas['errores_lectura'])}")
    print(f"Actas duplicadas ignoradas : {len(tablas['duplicados'])}")
    if not dfp.empty:
        print(f"Actas con avisos           : {(dfp['n_avisos'] > 0).sum()}")
        print(f"Actas sin HTML             : {(~dfp['html']).sum()}  (sin HTML no se distinguen las propias puertas)")
        for temp, g in dfp.groupby("temporada"):
            print(f"  Temporada {temp}: {len(g)} actas, {g['jornada'].nunique()} jornadas")
        print(f"Jornadas no OK             : {(cj['estado'] != 'OK').sum()}")
        print(f"Actas que faltan (_jornada): {len(tablas['control_actas_faltantes'])}")
        print(f"Enfrentamientos sin acta   : {(ce['estado'] == 'FALTA').sum()}")
    print(f"\nExcel: {salida}")
    print(f"Alias de equipos (editable): {Path(args.alias).resolve()}")
    print(f"Alias de jugadores (editable): {Path(args.alias_jugadores).resolve()}")


if __name__ == "__main__":
    main()