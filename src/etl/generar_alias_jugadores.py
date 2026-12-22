"""
generar_alias_jugadores.py
--------------------------
Une los jugadores de la web nueva (2024-25, ids tipo 'NOMBRE#10218') con los de las actas antiguas
usando las PLANTILLAS de futsal.rfef.es (nombre completo + id de la web).

Que hace
  1. Lee las plantillas HTML que hayas guardado (carpeta 'plantillas', cualquier temporada).
  2. Compara el nombre completo de cada jugador con los nombres de alias_jugadores.csv.
  3. Escribe en alias_jugadores.csv los enlaces SEGUROS (columna jugador_id).
  4. Crea alias_jugadores_revision.xlsx:
        - primero los enlazados con seguridad (verde)
        - debajo, EN ROJO, los que tienen cualquier duda (con los candidatos)
        - al final, los jugadores nuevos sin coincidencia (gris)
  5. Para resolver una duda: escribe en la columna 'jugador_id' de esa fila el id de la fila que
     quieras (copialo de 'candidatos'), guarda el Excel (cerrado) y vuelve a ejecutar este script.
     Se aplica en alias_jugadores.csv. Lo que ya hayas decidido nunca se sobrescribe.

Uso (con los Excel cerrados):
    python generar_alias_jugadores.py
    python generar_alias_jugadores.py --plantillas "C:\\ruta\\plantillas"

Despues:  python actas_json_a_excel.py   (aplica los alias al generar el Excel maestro)
Ejecuta antes una vez actas_json_a_excel.py para que exista alias_jugadores.csv.
"""
import argparse
import re
import sys
import unicodedata
from pathlib import Path

import pandas as pd


def K(t):
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t).strip().upper()


def tokens(nombre):
    return frozenset(t for t in re.split(r"[^A-Z0-9]+", K(str(nombre).split("#")[0])) if t)


# ----------------------------------------------------------------------------- plantillas
def leer_plantillas(carpeta):
    """{id_web: {"completo", "apodo", "equipos": set, "temporadas": set}}"""
    from bs4 import BeautifulSoup

    personas, n_pag = {}, 0
    for ruta in sorted(carpeta.rglob("*.htm*")):
        sp = BeautifulSoup(ruta.read_text(encoding="utf-8", errors="replace"), "html.parser")
        enlaces = sp.select('div.player-info a[href*="/jugador/"]')
        if not enlaces:
            continue
        n_pag += 1
        h1 = sp.select_one("h1")
        equipo = h1.get_text(" ", strip=True) if h1 else ""
        temp = ""
        for o in sp.select("select option[selected]"):
            m = re.search(r"(\d{4})\s*/\s*(\d{4})", o.get_text(" ", strip=True))
            if m:
                temp = f"{m.group(1)}-{m.group(2)}"
        for a in enlaces:
            m = re.search(r"/jugador/[^/]+/(\d+)", a["href"])
            if not m:
                continue
            completo = a.get_text(" ", strip=True)
            info = a.find_parent("div", class_="player-info")
            ps = info.find_all("p") if info else []
            apodo = ps[1].get_text(" ", strip=True) if len(ps) > 1 else ""
            d = personas.setdefault(m.group(1), {"completo": completo, "apodo": apodo, "equipos": set(),
                                                 "temporadas": set()})
            if equipo:
                d["equipos"].add(equipo)
            if temp:
                d["temporadas"].add(temp)
    print(f"Plantillas leidas: {n_pag} paginas, {len(personas)} jugadores distintos")
    return personas


# ----------------------------------------------------------------------------- principal
def main():
    root = Path(__file__).resolve().parents[2]  # raiz del proyecto (TFG/)
    ref = root / "data" / "reference"
    ap = argparse.ArgumentParser(description="Enlaza jugadores de 2024-25 con los antiguos usando las plantillas")
    ap.add_argument("--plantillas", default=str(root / "data" / "raw" / "plantillas"))
    ap.add_argument("--csv", default=str(ref / "alias_jugadores.csv"))
    ap.add_argument("--excel", default=str(ref / "alias_jugadores_revision.xlsx"))
    a = ap.parse_args()
    ruta_csv, ruta_xl, carp = Path(a.csv), Path(a.excel), Path(a.plantillas)
    if not ruta_csv.is_file():
        sys.exit(f"No existe {ruta_csv.name}. Ejecuta antes: python actas_json_a_excel.py")
    if not carp.is_dir():
        sys.exit(f"No existe la carpeta de plantillas: {carp}")
    personas = leer_plantillas(carp)
    if not personas:
        sys.exit("No se encontro ninguna plantilla valida (HTML con jugadores) en la carpeta.")

    df = pd.read_csv(ruta_csv, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
    df["jugador_id"] = df["jugador_id"].where(df["jugador_id"] != "", df["id_original"])
    decidido = dict(zip(df["id_original"], df["jugador_id"]))  # lo que ya hay en el CSV

    # decisiones que hayas escrito en el Excel de revision
    if ruta_xl.is_file():
        try:
            prev = pd.read_excel(ruta_xl, dtype=str).fillna("")
            for r in prev.to_dict("records"):
                o, j = r.get("id_original", "").strip(), r.get("jugador_id", "").strip()
                if o and j and o in decidido and decidido[o] == o:
                    decidido[o] = j
        except Exception as e:  # noqa: BLE001
            print(f"Aviso: no se pudo leer {ruta_xl.name} ({e}); se ignoran sus decisiones.")

    info = {r["id_original"]: r for r in df.to_dict("records")}
    antiguos = {o: tokens(r["nombre"] or o) for o, r in info.items() if "#" not in o}
    eq_antiguo = {o: set(filter(None, info[o]["equipos"].split(", "))) for o in antiguos}
    nuevos = {}  # id_web -> [id_original]
    for o in info:
        if "#" in o:
            nuevos.setdefault(o.rsplit("#", 1)[1], []).append(o)

    def equipos_nuevo(ids):
        s = set()
        for o in ids:
            s |= set(filter(None, info[o]["equipos"].split(", ")))
        return s

    filas, usados_old = [], set()
    # ---- 1) personas con plantilla
    for idw, ids in nuevos.items():
        p = personas.get(idw)
        if p is None:
            continue
        tk = tokens(p["completo"])
        eqs = equipos_nuevo(ids)
        exactos = [o for o, t in antiguos.items() if t == tk]
        parciales = [o for o, t in antiguos.items() if o not in exactos and len(t & tk) >= 2 and (t <= tk or tk <= t)
                     and (eq_antiguo[o] & eqs)]
        for o in ids:
            ya = decidido[o] != o
            if ya:
                estado, final, motivo, cand = "OK", decidido[o], "ya enlazado (tuyo o de una ejecucion anterior)", ""
            elif len(exactos) == 1 and not parciales:
                estado, final, motivo, cand = "OK", exactos[0], "nombre completo identico", ""
            elif not exactos and len(parciales) == 1:
                estado, final, motivo, cand = "OK", parciales[0], "nombre parecido y mismo equipo", ""
            elif exactos or parciales:
                estado, final, cand = "DUDA", "", " | ".join(exactos + parciales)
                motivo = ("varios nombres antiguos identicos" if len(exactos) > 1
                          else "ademas del identico hay otro parecido en el mismo equipo" if exactos
                          else "varios parecidos en el mismo equipo")
            else:
                # sin coincidencia: miramos si sobran antiguos del mismo equipo que compartan algun apellido
                resto = [o for o, t in antiguos.items() if (eq_antiguo[o] & eqs) and (t & tk - {"DE", "DEL", "LA", "LOS", "LAS", "DA", "DOS"})
                         and not any(o == f["_final"] for f in filas)]
                if resto:
                    estado, final, cand, motivo = "DUDA", "", " | ".join(resto[:6]), "sin nombre identico; comparten algun apellido y equipo"
                else:
                    estado, final, cand, motivo = "NUEVO", o, "", "sin coincidencia: se mantiene como jugador nuevo"
            if estado == "OK":
                usados_old.add(final)
            filas.append({"estado": estado, "id_original": o, "jugador_id": final if estado != "DUDA" else "",
                          "nombre_completo": p["completo"], "apodo_web": p["apodo"],
                          "equipos": info[o]["equipos"], "temporadas": info[o]["temporadas"],
                          "motivo": motivo, "candidatos": cand, "_final": final})
    # ---- 2) ids nuevos cuya plantilla no se ha descargado
    con_plantilla = {o for ids in (nuevos[i] for i in nuevos if i in personas) for o in ids}
    sin = [o for o in info if "#" in o and o not in con_plantilla]
    for o in sin:
        tk = tokens(info[o]["nombre"])
        eqs = set(filter(None, info[o]["equipos"].split(", ")))
        cand = [x for x, t in antiguos.items() if tk and all(any(a_ == b or (len(a_) >= 3 and b.startswith(a_)) for b in t) for a_ in tk)]
        ya = decidido[o] != o
        filas.append({"estado": "OK" if ya else "DUDA", "id_original": o, "jugador_id": decidido[o] if ya else "",
                      "nombre_completo": "", "apodo_web": info[o]["nombre"], "equipos": info[o]["equipos"],
                      "temporadas": info[o]["temporadas"],
                      "motivo": "ya enlazado" if ya else "su equipo no tiene plantilla descargada",
                      "candidatos": "" if ya else " | ".join(cand[:6]), "_final": decidido[o]})
    # ---- 3) antiguos que pueden ser el mismo jugador con distinta grafia (misma persona de la web)
    # (ya cubierto arriba: 'varios nombres antiguos identicos')

    orden = {"OK": 0, "DUDA": 1, "NUEVO": 2}
    filas.sort(key=lambda f: (orden[f["estado"]], f["equipos"], f["nombre_completo"] or f["apodo_web"]))
    cols = ["estado", "id_original", "jugador_id", "nombre_completo", "apodo_web", "equipos", "temporadas",
            "motivo", "candidatos"]
    out = pd.DataFrame(filas)[cols] if filas else pd.DataFrame(columns=cols)

    # ---- CSV: aplicar enlaces seguros y tus decisiones
    nuevo_map = {f["id_original"]: f["jugador_id"] for f in filas if f["jugador_id"]}
    for o, j in decidido.items():
        if j != o:
            nuevo_map.setdefault(o, j)
    df["jugador_id"] = [nuevo_map.get(o, j) for o, j in zip(df["id_original"], df["jugador_id"])]
    df.to_csv(ruta_csv, sep=";", index=False, encoding="utf-8-sig")

    # ---- Excel de revision
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    ruta_xl.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(ruta_xl, engine="openpyxl") as xw:
        out.to_excel(xw, sheet_name="alias_jugadores", index=False)
        ws = xw.sheets["alias_jugadores"]
        col = {"OK": "E2F0D9", "DUDA": "F4B6B6", "NUEVO": "E7E6E6"}
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F3B5C")
        for fila in ws.iter_rows(min_row=2):
            rel = PatternFill("solid", fgColor=col[fila[0].value])
            for c in fila:
                c.fill = rel
            if fila[0].value == "DUDA":
                for c in fila:
                    c.font = Font(color="9C0006")
                fila[2].fill = PatternFill("solid", fgColor="FFFFFF")  # aqui escribes tu decision
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for i, w in enumerate([8, 30, 34, 30, 18, 30, 22, 44, 70], 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        for fila in ws.iter_rows(min_row=2):
            for c in fila:
                c.alignment = Alignment(vertical="top", wrap_text=True)

    n = out["estado"].value_counts().to_dict() if len(out) else {}
    print(f"\nEnlazados con seguridad : {n.get('OK', 0)}")
    print(f"En duda (en rojo)       : {n.get('DUDA', 0)}")
    print(f"Nuevos sin coincidencia : {n.get('NUEVO', 0)}")
    print(f"\nRevisa: {ruta_xl}")
    print("Para resolver una duda: escribe en 'jugador_id' el id de 'candidatos', guarda y ejecuta de nuevo este script.")
    print(f"CSV actualizado: {ruta_csv}  ->  ahora ejecuta: python actas_json_a_excel.py")


if __name__ == "__main__":
    main()
