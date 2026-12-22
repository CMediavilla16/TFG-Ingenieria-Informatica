"""
anadir_partidos_faltantes.py
----------------------------
Completa a mano los partidos sin acta de la base de datos.

1. Lee futsal_db.xlsx (hoja control_enfrentamientos) y busca los cruces con estado FALTA.
2. Te pregunta de cada uno la jornada y el marcador (Enter = saltar, q = salir).
3. Guarda lo que escribes en partidos_manuales.json (para no volver a preguntarlo).
4. Anade esos partidos a la hoja Partidos (columna 'fuente' = MANUAL, sin goleadores ni tarjetas)
   y marca el cruce como MANUAL en control_enfrentamientos.

Uso (con el Excel cerrado):
    python anadir_partidos_faltantes.py

Si vuelves a generar el Excel con actas_json_a_excel.py, ejecuta este script otra vez:
reaplica lo guardado sin preguntar de nuevo.
"""
import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

import pandas as pd


def KT(t):
    """Sin mayusculas, tildes, enes ni signos (igual que en actas_json_a_excel.py)."""
    t = unicodedata.normalize("NFKD", str(t))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]", "", t.upper())


def cargar_alias(ruta):
    """{KT(nombre_en_acta o equipo_id): equipo_id} segun alias_equipos.csv (si existe)."""
    mapa = {}
    if ruta.exists():
        try:
            df = pd.read_csv(ruta, sep=";", encoding="utf-8-sig", dtype=str).fillna("")
            for n, i in zip(df["nombre_en_acta"], df["equipo_id"]):
                i = i.strip() or n.strip()
                mapa[KT(n)] = i
                mapa.setdefault(KT(i), i)
        except Exception as e:  # noqa: BLE001
            print(f"Aviso: no se pudo leer {ruta.name} ({e}); se ignora.")
    return mapa


def pedir_entero(texto):
    """Devuelve un entero, None si Enter (saltar) o 'q' si quiere salir."""
    while True:
        r = input(texto).strip().lower()
        if r == "":
            return None
        if r == "q":
            return "q"
        if r.isdigit():
            return int(r)
        print("   Escribe solo un numero (Enter = saltar este partido, q = salir).")


def cargar_manuales(ruta):
    if ruta.exists():
        try:
            return json.loads(ruta.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            sys.exit(f"No se puede leer {ruta}. Revisalo o borralo.")
    return []


def guardar_manuales(ruta, datos):
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")


def estilo_hoja(ws, colorear_estado=False):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    rojo = PatternFill("solid", fgColor="F8CBAD")
    verde = PatternFill("solid", fgColor="C6E0B4")
    amarillo = PatternFill("solid", fgColor="FFE699")
    for c in ws[1]:
        c.font = Font(bold=True)
    ws.freeze_panes = "A2"
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions
    for i, col in enumerate(ws.columns, start=1):
        largo = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(i)].width = min(max(10, largo + 2), 60)
    if colorear_estado and ws.max_row > 1:
        idx = [c.column for c in ws[1] if c.value == "estado"][0]
        for fila in ws.iter_rows(min_row=2):
            c = fila[idx - 1]
            c.fill = verde if c.value == "OK" else (amarillo if c.value == "MANUAL" else rojo)


def main():
    base = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="Anade a mano los partidos sin acta a la base de datos")
    ap.add_argument("--excel", default=str(base / "futsal_db.xlsx"))
    ap.add_argument("--manuales", default=str(base / "partidos_manuales.json"))
    ap.add_argument("--alias", default=str(base / "alias_equipos.csv"))
    args = ap.parse_args()

    excel = Path(args.excel).resolve()
    ruta_man = Path(args.manuales).resolve()
    if not excel.exists():
        sys.exit(f"No existe {excel}. Primero ejecuta actas_json_a_excel.py")

    hojas = pd.read_excel(excel, sheet_name=None)
    for h in ("Partidos", "control_enfrentamientos"):
        if h not in hojas:
            sys.exit(f"Falta la hoja {h} en el Excel. Genera el Excel con la ultima version de actas_json_a_excel.py")
    df_p, df_ce = hojas["Partidos"], hojas["control_enfrentamientos"]

    manuales = cargar_manuales(ruta_man)
    # si has cambiado equipo_id en alias_equipos.csv, ponemos al dia los partidos ya guardados
    alias = cargar_alias(Path(args.alias).resolve())
    for m in manuales:
        m["local"] = alias.get(KT(m["local"]), m["local"])
        m["visitante"] = alias.get(KT(m["visitante"]), m["visitante"])
    # sin repetidos: un mismo cruce solo puede estar una vez (si esta repetido, vale el ultimo)
    unicos = {}
    for m in manuales:
        unicos[(m["temporada"], m["local"], m["visitante"])] = m
    manuales = list(unicos.values())
    guardar_manuales(ruta_man, manuales)
    hechos = {(m["temporada"], m["local"], m["visitante"]) for m in manuales}

    pendientes = df_ce[(df_ce["estado"] == "FALTA")]
    pendientes = [r for r in pendientes.itertuples(index=False) if (r.temporada, r.local, r.visitante) not in hechos]

    if pendientes:
        print(f"\nHay {len(pendientes)} partido(s) sin acta. Enter = saltar, q = salir.\n")
    salir = False
    for r in pendientes:
        print(f"[{r.temporada}]  {r.local}  (local)  vs  {r.visitante}  (visitante)")
        jor = pedir_entero("   Jornada: ")
        if jor == "q":
            break
        if jor is None:
            continue
        gl = pedir_entero(f"   Goles de {r.local}: ")
        if gl == "q":
            break
        if gl is None:
            continue
        gv = pedir_entero(f"   Goles de {r.visitante}: ")
        if gv == "q":
            break
        if gv is None:
            continue
        manuales.append({"temporada": r.temporada, "local": r.local, "visitante": r.visitante,
                         "jornada": jor, "goles_local": gl, "goles_visitante": gv})
        guardar_manuales(ruta_man, manuales)
        print("   Guardado.\n")

    # --- aplicar al Excel (idempotente: se quitan antes las filas MANUAL que hubiera)
    if "fuente" not in df_p.columns:
        df_p["fuente"] = ""
    df_p["fuente"] = df_p["fuente"].fillna("")
    df_p = df_p[df_p["fuente"] != "MANUAL"]

    nuevas = []
    for m in manuales:
        gl, gv = int(m["goles_local"]), int(m["goles_visitante"])
        fila = {c: None for c in df_p.columns}
        fila.update({
            "partido_id": f"{m['temporada']}_{int(m['jornada']):02d}_{m['local']}_{m['visitante']}",
            "temporada": m["temporada"], "jornada": int(m["jornada"]),
            "equipo_local_id": m["local"], "equipo_visitante_id": m["visitante"],
            "goles_local": gl, "goles_visitante": gv,
            "resultado_1x2": "1" if gl > gv else ("2" if gl < gv else "X"),
            "n_avisos": 1, "avisos": "sin acta: resultado introducido a mano", "fuente": "MANUAL",
        })
        nuevas.append(fila)
    if nuevas:
        df_p = pd.concat([df_p, pd.DataFrame(nuevas)], ignore_index=True)
    df_p = df_p.sort_values(["temporada", "jornada", "equipo_local_id"], kind="stable").reset_index(drop=True)

    claves = {(m["temporada"], m["local"], m["visitante"]) for m in manuales}
    marca = [(t, l, v) in claves for t, l, v in zip(df_ce["temporada"], df_ce["local"], df_ce["visitante"])]
    df_ce.loc[[m and e == "FALTA" for m, e in zip(marca, df_ce["estado"])], "estado"] = "MANUAL"

    with pd.ExcelWriter(excel, engine="openpyxl", mode="a", if_sheet_exists="replace") as xw:
        df_p.to_excel(xw, sheet_name="Partidos", index=False)
        df_ce.to_excel(xw, sheet_name="control_enfrentamientos", index=False)
        estilo_hoja(xw.book["Partidos"])
        estilo_hoja(xw.book["control_enfrentamientos"], colorear_estado=True)

    quedan = int((df_ce["estado"] == "FALTA").sum())
    print(f"\nPartidos anadidos a mano en el Excel: {len(manuales)}")
    print(f"Cruces que siguen sin acta ni resultado: {quedan}")
    print(f"Excel actualizado: {excel}")
    print(f"Datos guardados en: {ruta_man}")


if __name__ == "__main__":
    main()
