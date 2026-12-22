"""
descargar_futsal_rfef.py
------------------------
Descarga las fichas de partido de la Primera Division de futsal (Liga Prime Futsal) desde
https://futsal.rfef.es  -> temporada 2024-25 (en la URL es el año 2025).

Guarda SOLO el HTML de cada partido (unos 200 KB), no imagenes ni videos ni publicidad:
se bloquean dentro del navegador, asi cada pagina baja de ~10 MB a unos pocos cientos de KB.

Estructura de salida (igual que las otras temporadas):
    24-25/Jornada_1/Partido_1.html ... Partido_8.html
    24-25/Jornada_1/_jornada.json      (lista de URLs de la jornada)

Uso (PowerShell):
    & "C:\\Users\\curro\\AppData\\Local\\Programs\\Opera\\opera.exe" --remote-debugging-port=9222
    python .\\descargar_futsal_rfef.py --prueba          # solo la jornada 1, para comprobar
    python .\\descargar_futsal_rfef.py                   # las 30 jornadas
Se puede parar y volver a lanzar: salta lo que ya esta descargado y completo.
"""
import argparse
import json
import re
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL_RESULTADOS = "https://futsal.rfef.es/competicion/liga-prime-futsal/{anio}/resultados/1"
BLOQUEAR_TIPOS = {"image", "media", "font"}
BLOQUEAR_HOSTS = ("doubleclick", "googlesyndication", "googletagmanager", "google-analytics", "youtube",
                  "ytimg", "facebook", "twitter", "tiktok", "instagram", "adservice", "adform", "criteo",
                  "taboola", "outbrain", "hotjar", "choice.js", "quantserve", "scorecardresearch")


def filtro(route):
    r = route.request
    if r.resource_type in BLOQUEAR_TIPOS or any(h in r.url for h in BLOQUEAR_HOSTS):
        return route.abort()
    return route.continue_()


def html_valido(ruta):
    """El HTML esta completo si tiene la alineacion y la lista de eventos."""
    try:
        s = ruta.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return False
    return "Alineación inicial" in s and 'id="list_events_live"' in s


def enlaces_jornada(page, anio):
    """URLs de los partidos de la jornada que se ve ahora (se ignoran los destacados de otras temporadas)."""
    hrefs = page.eval_on_selector_all(
        "a[href*='/partido/']", "els => els.map(e => e.href)")
    vistos, res = set(), []
    for h in hrefs:
        if re.search(rf"/partido/[^/]+/[^/]+/\d+/{anio}$", h) and h not in vistos:
            vistos.add(h)
            res.append(h)
    return res


def ir_a_jornada(page, anio, jornada, previos):
    """Selecciona la jornada en el desplegable y espera a que cambien los partidos."""
    valor = page.eval_on_selector_all(
        "#select_round_competition option", "(os, j) => { const o = os.find(x => x.textContent.trim() === 'Jornada ' + j);"
        " return o ? o.value : null; }", jornada)
    if not valor:
        raise RuntimeError(f"No encuentro la Jornada {jornada} en el desplegable")
    page.select_option("#select_round_competition", valor)
    for _ in range(40):
        time.sleep(0.5)
        nuevos = enlaces_jornada(page, anio)
        if nuevos and set(nuevos) != set(previos):
            return nuevos
    return enlaces_jornada(page, anio)


def main():
    root = Path(__file__).resolve().parents[2]  # raiz del proyecto (TFG/)
    ap = argparse.ArgumentParser()
    ap.add_argument("--anio", type=int, default=2025, help="año de la URL (2025 = temporada 2024-25)")
    ap.add_argument("--salida", default=str(root / "data" / "raw" / "respaldo_futsal_rfef" / "24-25"))
    ap.add_argument("--prueba", action="store_true", help="solo descarga la jornada 1")
    ap.add_argument("--puerto", type=int, default=9222)
    args = ap.parse_args()
    salida = Path(args.salida)

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(f"http://localhost:{args.puerto}")
        except Exception:  # noqa: BLE001
            print("No se pudo conectar al navegador. Abre Opera con --remote-debugging-port=9222")
            return
        ctx = browser.contexts[0]
        ctx.route("**/*", filtro)          # sin imagenes, videos, fuentes ni publicidad
        page = ctx.new_page()
        page.goto(URL_RESULTADOS.format(anio=args.anio), wait_until="domcontentloaded", timeout=60000)
        page.wait_for_selector("#select_round_competition", timeout=30000)
        total = int(page.input_value("#total_rounds"))
        print(f"Temporada {args.anio}: {total} jornadas")

        previos = []
        jornadas = [1] if args.prueba else list(range(1, total + 1))
        for j in jornadas:
            urls = ir_a_jornada(page, args.anio, j, previos)
            previos = urls
            carpeta = salida / f"Jornada_{j}"
            carpeta.mkdir(parents=True, exist_ok=True)
            print(f"\nJornada {j}: {len(urls)} partidos")
            if len(urls) != 8:
                print(f"   AVISO: se esperaban 8 partidos y hay {len(urls)}")
            for k, url in enumerate(urls, start=1):
                ruta = carpeta / f"Partido_{k}.html"
                if html_valido(ruta):
                    print(f"   [{k}/{len(urls)}] ya descargado")
                    continue
                for intento in range(1, 4):
                    pg = ctx.new_page()
                    try:
                        pg.goto(url, wait_until="domcontentloaded", timeout=45000)
                        pg.wait_for_selector("#list_events_live", timeout=20000)
                        pg.wait_for_timeout(500)
                        ruta.write_text(pg.content(), encoding="utf-8")
                    except Exception as e:  # noqa: BLE001
                        print(f"   [{k}] intento {intento}/3 fallido: {str(e)[:80]}")
                    finally:
                        pg.close()
                    if html_valido(ruta):
                        print(f"   [{k}/{len(urls)}] OK  {ruta.stat().st_size // 1024} KB")
                        break
                    ruta.unlink(missing_ok=True)
                    time.sleep(3)
                else:
                    print(f"   [{k}] NO se pudo descargar: {url}")
                time.sleep(1.5)
            (carpeta / "_jornada.json").write_text(
                json.dumps({"jornada": j, "total_actas": len(urls), "urls": urls}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        print("\nTerminado.")


if __name__ == "__main__":
    main()
