"""
anadir_partidos_faltantes.py
----------------------------
Completa a mano los partidos sin acta de la base de datos.

1. Lee futsal_db.xlsx (hoja control_enfrentamientos) y busca los cruces con estado FALTA.
2. Te pregunta de cada uno la jornada y el marcador (Enter = saltar, q = salir).
3. Guarda lo que escribes en partidos_manuales.json (para no volver a preguntarlo).
4. NO toca el Excel: el siguiente 'python actas_json_a_excel.py' lee ese JSON y mete los partidos
   (fuente = MANUAL, sin goleadores ni tarjetas) en las tablas de partidos, equipos y clasificacion.

Uso (con el Excel cerrado, desde cualquier carpeta):
    python src/etl/anadir_partidos_faltantes.py

Orden: 1) actas_json_a_excel.py  2) este script (pregunta los que falten)  3) actas_json_a_excel.py otra vez.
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
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    root = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="Anade a mano los partidos sin acta a la base de datos")
    ap.add_argument("--excel", default=str(root / "data" / "processed" / "futsal_db.xlsx"))
    ap.add_argument("--manuales", default=str(root / "data" / "reference" / "partidos_manuales.json"))
    ap.add_argument("--alias", default=str(root / "data" / "reference" / "alias_equipos.csv"))
    args = ap.parse_args()

    excel = Path(args.excel).resolve()
    ruta_man = Path(args.manuales).resolve()
    if not excel.exists():
        sys.exit(f"No existe {excel}. Primero ejecuta actas_json_a_excel.py")

    hojas = pd.read_excel(excel, sheet_name=None)
    if "control_enfrentamientos" not in hojas:
        sys.exit("Falta la hoja control_enfrentamientos en el Excel. Genera el Excel con la ultima version de actas_json_a_excel.py")
    df_ce = hojas["control_enfrentamientos"]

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

    print(f"\nPartidos manuales guardados en total: {len(manuales)}  ({ruta_man})")
    print("Para que entren en el Excel, vuelve a ejecutar actas_json_a_excel.py")
    print("(lo lee de data/reference/partidos_manuales.json)")

if __name__ == "__main__":
    main()
