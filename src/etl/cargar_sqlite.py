"""Carga futsal_db.xlsx en una base de datos SQLite (data/processed/futsal.db) con claves e indices.

Uso (desde la raiz del proyecto):   python src/etl/cargar_sqlite.py
Opciones:  --excel RUTA   --db RUTA

La base se RECONSTRUYE entera cada vez (se borra y se vuelve a crear): el Excel es la fuente de verdad.
Nombres de tabla sin el numero inicial (jugadores, partidos...) porque en SQL no conviene empezar por un digito.
"""
import argparse
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ESQUEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE equipos (
    equipo_id   TEXT PRIMARY KEY,
    temporadas  TEXT
);

CREATE TABLE jugadores (
    jugador_id           TEXT PRIMARY KEY,
    jugador              TEXT NOT NULL,
    posicion             TEXT,
    goles_total          INTEGER NOT NULL DEFAULT 0,   -- normales + penaltis (sin autogoles)
    goles_penalti_total  INTEGER NOT NULL DEFAULT 0,   -- de los anteriores, los de penalti
    autogoles_total      INTEGER NOT NULL DEFAULT 0    -- en propia puerta (no suman en goles)
);

CREATE TABLE partidos (
    partido_id        TEXT PRIMARY KEY,
    temporada         TEXT NOT NULL,
    jornada           INTEGER NOT NULL,
    fecha             TEXT,                            -- AAAA-MM-DD
    equipo_local_id      TEXT NOT NULL REFERENCES equipos(equipo_id),
    equipo_visitante_id  TEXT NOT NULL REFERENCES equipos(equipo_id),
    goles_local       INTEGER NOT NULL,
    goles_visitante   INTEGER NOT NULL,
    estadio           TEXT,
    arbitro_1         TEXT,
    arbitro_2         TEXT,
    fuente            TEXT NOT NULL                    -- 'acta' o 'MANUAL' (solo resultado)
);

CREATE TABLE equipo_temporada (
    temporada          TEXT NOT NULL,
    equipo_id          TEXT NOT NULL REFERENCES equipos(equipo_id),
    posicion_calculada INTEGER,
    pj INTEGER, pg INTEGER, pe INTEGER, pp INTEGER, gf INTEGER, gc INTEGER, pts INTEGER,
    PRIMARY KEY (temporada, equipo_id)
);

CREATE TABLE jugador_temporada (
    temporada           TEXT NOT NULL,
    jugador_id          TEXT NOT NULL REFERENCES jugadores(jugador_id),
    equipo_id           TEXT NOT NULL REFERENCES equipos(equipo_id),
    partidos_convocado  INTEGER NOT NULL DEFAULT 0,
    titularidades       INTEGER NOT NULL DEFAULT 0,
    goles               INTEGER NOT NULL DEFAULT 0,
    goles_penalti       INTEGER NOT NULL DEFAULT 0,
    autogoles           INTEGER NOT NULL DEFAULT 0,
    amarillas           INTEGER NOT NULL DEFAULT 0,
    rojas               INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (temporada, jugador_id, equipo_id)
);

CREATE TABLE jugador_partido (
    partido_id     TEXT NOT NULL REFERENCES partidos(partido_id),
    jugador_id     TEXT NOT NULL REFERENCES jugadores(jugador_id),
    equipo_id      TEXT NOT NULL REFERENCES equipos(equipo_id),
    dorsal         INTEGER,
    rol            TEXT NOT NULL CHECK (rol IN ('titular','suplente','convocado','no_listado')),
    goles          INTEGER NOT NULL DEFAULT 0,        -- total del jugador (normales + penaltis)
    goles_penalti  INTEGER NOT NULL DEFAULT 0,        -- de esos, de penalti
    autogoles      INTEGER NOT NULL DEFAULT 0,        -- en propia puerta (aparte)
    amarillas      INTEGER NOT NULL DEFAULT 0,
    rojas          INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (partido_id, jugador_id)
);

CREATE TABLE eventos (
    evento_id       TEXT PRIMARY KEY,
    partido_id      TEXT NOT NULL REFERENCES partidos(partido_id),
    minuto          INTEGER,
    tipo_evento     TEXT NOT NULL CHECK (tipo_evento IN
                    ('gol','gol_penalti','gol_propia_puerta','amonestacion','expulsion')),
    equipo_id       TEXT,                              -- equipo DEL jugador/tecnico que protagoniza el evento
    jugador_id      TEXT,                              -- sin FK: tambien hay tecnicos y delegados (rol)
    jugador         TEXT,
    rol             TEXT,                              -- jugador / tecnico / delegado / participante
    doble_amarilla  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX ix_partidos_temp_jornada ON partidos(temporada, jornada);
CREATE INDEX ix_partidos_local        ON partidos(equipo_local_id);
CREATE INDEX ix_partidos_visitante    ON partidos(equipo_visitante_id);
CREATE INDEX ix_jp_jugador            ON jugador_partido(jugador_id);
CREATE INDEX ix_jp_equipo             ON jugador_partido(equipo_id);
CREATE INDEX ix_jt_jugador            ON jugador_temporada(jugador_id);
CREATE INDEX ix_ev_partido            ON eventos(partido_id);
CREATE INDEX ix_ev_jugador            ON eventos(jugador_id);
CREATE INDEX ix_ev_tipo               ON eventos(tipo_evento);
"""

# hoja del Excel -> (tabla SQL, columnas)
TABLAS = {
    "2_equipos": ("equipos", ["equipo_id", "temporadas"]),
    "1_jugadores": ("jugadores", ["jugador_id", "jugador", "posicion", "goles_total",
                                  "goles_penalti_total", "autogoles_total"]),
    "3_partidos": ("partidos", ["partido_id", "temporada", "jornada", "fecha", "equipo_local_id",
                                "equipo_visitante_id", "goles_local", "goles_visitante", "estadio",
                                "arbitro_1", "arbitro_2", "fuente"]),
    "2_equipo_temporada": ("equipo_temporada", ["temporada", "equipo_id", "posicion_calculada", "pj", "pg",
                                                "pe", "pp", "gf", "gc", "pts"]),
    "1_jugador_temporada": ("jugador_temporada", ["temporada", "jugador_id", "equipo_id", "partidos_convocado",
                                                  "titularidades", "goles", "goles_penalti", "autogoles",
                                                  "amarillas", "rojas"]),
    "1_jugador_partido": ("jugador_partido", ["partido_id", "jugador_id", "equipo_id", "dorsal", "rol", "goles",
                                              "goles_penalti", "autogoles", "amarillas", "rojas"]),
    "4_eventos": ("eventos", ["evento_id", "partido_id", "minuto", "tipo_evento", "equipo_id", "jugador_id",
                              "jugador", "rol", "doble_amarilla"]),
}
ORDEN = ["2_equipos", "1_jugadores", "3_partidos", "2_equipo_temporada", "1_jugador_temporada",
         "1_jugador_partido", "4_eventos"]
NUMERICAS_CERO = {"goles_total", "goles_penalti_total", "autogoles_total", "goles_penalti", "autogoles",
                  "goles", "amarillas", "rojas", "partidos_convocado", "titularidades", "doble_amarilla"}


def preparar(df, columnas):
    for c in columnas:                      # columnas que falten (p. ej. goles_penalti en un Excel antiguo)
        if c not in df.columns:
            df[c] = 0 if c in NUMERICAS_CERO else None
    df = df[columnas].copy()
    for c in df.columns:
        if c == "fecha":
            df[c] = pd.to_datetime(df[c], errors="coerce").dt.strftime("%Y-%m-%d")
        if c in NUMERICAS_CERO:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)
        elif str(df[c].dtype).startswith(("Int", "float")) or c in ("jornada", "minuto", "dorsal"):
            df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")
    if "doble_amarilla" in df.columns:
        df["doble_amarilla"] = df["doble_amarilla"].astype(int)
    return df.astype(object).where(df.notna(), None)


def main():
    raiz = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description="Carga futsal_db.xlsx en SQLite")
    ap.add_argument("--excel", default=str(raiz / "data" / "processed" / "futsal_db.xlsx"))
    ap.add_argument("--db", default=str(raiz / "data" / "processed" / "futsal.db"))
    a = ap.parse_args()
    excel, dbp = Path(a.excel), Path(a.db)
    if not excel.is_file():
        sys.exit(f"No existe el Excel: {excel}\nEjecuta antes actas_json_a_excel.py")
    hojas = pd.read_excel(excel, sheet_name=None)
    faltan = [h for h in ORDEN if h not in hojas]
    if faltan:
        sys.exit(f"Faltan hojas en el Excel: {faltan}")

    dbp.parent.mkdir(parents=True, exist_ok=True)
    if dbp.exists():
        dbp.unlink()
    con = sqlite3.connect(dbp)
    con.executescript(ESQUEMA)
    for hoja in ORDEN:
        tabla, cols = TABLAS[hoja]
        df = preparar(hojas[hoja], cols)
        con.executemany(f"INSERT INTO {tabla} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                        df.itertuples(index=False, name=None))
        print(f"  {tabla:20s} {len(df):7d} filas")
    con.commit()

    print("\n== COMPROBACIONES ==")
    errores = 0
    fk = con.execute("PRAGMA foreign_key_check").fetchall()
    print(f"Claves foraneas rotas      : {len(fk)}")
    errores += len(fk)
    q = {
        "partidos sin jugadores": "SELECT COUNT(*) FROM partidos p WHERE p.fuente='acta' AND NOT EXISTS "
                                  "(SELECT 1 FROM jugador_partido j WHERE j.partido_id=p.partido_id)",
        "jugadores sin partidos": "SELECT COUNT(*) FROM jugadores j WHERE NOT EXISTS "
                                  "(SELECT 1 FROM jugador_partido p WHERE p.jugador_id=j.jugador_id)",
        "goles_penalti > goles": "SELECT COUNT(*) FROM jugador_partido WHERE goles_penalti > goles",
    }
    for nombre, sql in q.items():
        n = con.execute(sql).fetchone()[0]
        print(f"{nombre:27s}: {n}")
        errores += n
    # los goles de los partidos con acta deben coincidir con los de jugador_partido (goles + autogoles)
    d = con.execute("""
        SELECT p.partido_id, p.goles_local + p.goles_visitante AS marcador,
               COALESCE(SUM(j.goles + j.autogoles), 0) AS suma
        FROM partidos p LEFT JOIN jugador_partido j ON j.partido_id = p.partido_id
        WHERE p.fuente = 'acta' GROUP BY p.partido_id HAVING marcador <> suma""").fetchall()
    print(f"Partidos con goles que no cuadran: {len(d)}")
    for fila in d[:10]:
        print("   ", fila)
    tot = con.execute("SELECT temporada, COUNT(*), SUM(goles_local+goles_visitante) FROM partidos "
                      "GROUP BY temporada ORDER BY temporada").fetchall()
    for t, n, g in tot:
        print(f"  {t}: {n} partidos, {g} goles")
    pen = con.execute("SELECT COUNT(*) FROM eventos WHERE tipo_evento='gol_penalti'").fetchone()[0]
    print(f"Goles de penalti en eventos: {pen}  (si es 0 en todas las temporadas, revisa el icono del penalti)")
    con.close()
    print(f"\nBase de datos: {dbp}" + ("" if not errores else f"   (ATENCION: {errores} avisos)"))


if __name__ == "__main__":
    main()
