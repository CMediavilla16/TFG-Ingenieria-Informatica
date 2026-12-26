import os
import re
import json
import time
from datetime import datetime
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright

# PONER EN POWERSHELL:
# & "C:\Users\curro\AppData\Local\Programs\Opera\opera.exe" --remote-debugging-port=9222

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CARPETA_TEMPORADA = os.path.join(ROOT_DIR, "data", "raw", "24-25")
GUARDAR_HTML = True   # Guarda tambien el HTML crudo de cada acta (util para afinar el parser despues)

#22-23:  https://marcadores.rfef.es/pnfg/NPcd/NFG_CmpJornada?cod_primaria=1000120&CodCompeticion=11415&CodGrupo=44015&CodTemporada=18&cod_agrupacion=&CodJornada=1&Sch_Codigo_Delegacion=&Sch_Tipo_Juego=
#23-24: https://marcadores.rfef.es/pnfg/NPcd/NFG_CmpJornada?cod_primaria=1000120&CodCompeticion=900164109&CodGrupo=900164110&CodTemporada=19&cod_agrupacion=&CodJornada=1&Sch_Codigo_Delegacion=&Sch_Tipo_Juego=
#24-25:  "https://marcadores.rfef.es/pnfg/NPcd/NFG_CmpJornada?cod_primaria=1000120&CodCompeticion=901769752&CodGrupo=901769753&CodTemporada=20&cod_agrupacion=&CodJornada=1&Sch_Codigo_Delegacion=&Sch_Tipo_Juego="
#25-26: "https://marcadores.rfef.es/pnfg/NPcd/NFG_CmpJornada?cod_primaria=1000120&CodCompeticion=23289361&CodGrupo=23289362&CodTemporada=21&cod_agrupacion=&CodJornada=1&Sch_Codigo_Delegacion=&Sch_Tipo_Juego="


URL_INICIAL = (
    "https://marcadores.rfef.es/pnfg/NPcd/NFG_CmpJornada?cod_primaria=1000120&CodCompeticion=901769752&CodGrupo=901769753&CodTemporada=20&cod_agrupacion=&CodJornada=1&Sch_Codigo_Delegacion=&Sch_Tipo_Juego="

   )

# JavaScript que se ejecuta dentro de la pagina del acta y devuelve un objeto con todo su contenido
JS_EXTRAER_ACTA = """() => {
    const limpiar = t => (t || "").replace(/\\s+/g, " ").trim();

    // Encabezados de la pagina
    const encabezados = [...document.querySelectorAll("h1,h2,h3,h4,h5")]
        .map(h => ({nivel: h.tagName, texto: limpiar(h.innerText)}))
        .filter(h => h.texto);

    // Tablas
    const tablas = [];
    document.querySelectorAll("table").forEach((t, idx) => {
        if (t.querySelector("table")) return;   // ignorar tablas contenedor (maquetacion)

        // Titulo = ultimo encabezado anterior a la tabla
        let titulo = "";
        let el = t;
        while (el && el !== document.body && !titulo) {
            let prev = el.previousElementSibling;
            while (prev && !titulo) {
                if (/^H[1-6]$/.test(prev.tagName)) {
                    titulo = limpiar(prev.innerText);
                } else if (prev.querySelectorAll) {
                    const hs = prev.querySelectorAll("h1,h2,h3,h4,h5,h6");
                    if (hs.length) titulo = limpiar(hs[hs.length - 1].innerText);
                }
                prev = prev.previousElementSibling;
            }
            el = el.parentElement;
        }

        const trs = [...t.querySelectorAll(":scope > tr, :scope > thead > tr, :scope > tbody > tr, :scope > tfoot > tr")];
        const filas = [];
        let cabeceras = [];
        trs.forEach((tr, i) => {
            const celdas = [...tr.querySelectorAll(":scope > th, :scope > td")].map(c => limpiar(c.innerText));
            if (!celdas.some(c => c)) return;
            const soloTh = tr.querySelectorAll(":scope > td").length === 0;
            if (cabeceras.length === 0 && (soloTh || tr.parentElement.tagName === "THEAD")) {
                cabeceras = celdas;
            } else {
                filas.push(celdas);
            }
        });

        // Filas como diccionario cuando coinciden con las cabeceras
        const registros = [];
        if (cabeceras.length) {
            const usados = {};
            const claves = cabeceras.map((c, i) => {
                let k = c || ("col_" + i);
                usados[k] = (usados[k] || 0) + 1;
                return usados[k] > 1 ? k + "_" + usados[k] : k;
            });
            filas.forEach(f => {
                if (f.length === claves.length) {
                    const o = {};
                    claves.forEach((k, i) => o[k] = f[i]);
                    registros.push(o);
                }
            });
        }

        tablas.push({
            indice: idx,
            titulo: titulo,
            cabeceras: cabeceras,
            filas: filas,
            registros: registros
        });
    });

    // Enlaces
    const enlaces = [...document.querySelectorAll("main a[href], .container a[href], #contenido a[href]")]
        .map(a => ({texto: limpiar(a.innerText), href: a.getAttribute("href")}))
        .filter(a => a.href && !a.href.startsWith("javascript"));

    // Texto completo (sin cabeceras/pies de navegacion)
    const clon = document.body.cloneNode(true);
    clon.querySelectorAll("header, footer, nav, script, style, .nav-menus-wrapper, .dropdown-menu, #botontop")
        .forEach(e => e.remove());
    const textoCompleto = (clon.innerText || "").replace(/\\n{3,}/g, "\\n\\n").trim();

    return {
        titulo_pagina: document.title,
        encabezados: encabezados,
        tablas: tablas,
        enlaces: enlaces,
        texto_completo: textoCompleto
    };
}"""


def validar_json(filepath):
    """Comprueba que el JSON existe, se puede leer y tiene contenido real."""
    if not os.path.exists(filepath):
        return False
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            datos = json.load(f)
        return bool(datos.get("tablas")) or len(datos.get("texto_completo", "")) > 300
    except Exception:
        return False


def esperar_tiempo(minutos=20):
    """Pausa la ejecucion mostrando la cuenta atras en consola."""
    print(f"\n⏳ Posible bloqueo o caida del servidor. Esperando {minutos} minutos antes de reintentar...")
    for min_restantes in range(minutos, 0, -5):
        print(f"   --> Tiempo restante de espera: {min_restantes} minutos...")
        time.sleep(300)
    print("✓ Tiempo de pausa cumplido. Reintentando acceso a la web...\n")


def listar_actas_validas(carpeta):
    return [
        f for f in os.listdir(carpeta)
        if f.startswith("Acta_Partido_") and f.endswith(".json")
        and validar_json(os.path.join(carpeta, f))
    ]


def extraer_acta(acta_page, url, jornada):
    """Extrae el contenido de la acta abierta y lo devuelve como diccionario."""
    datos = acta_page.evaluate(JS_EXTRAER_ACTA)
    parametros = {k: v[0] if len(v) == 1 else v for k, v in parse_qs(urlparse(url).query).items()}
    return {
        "url": url,
        "parametros_url": parametros,
        "jornada": jornada,
        "fecha_extraccion": datetime.now().isoformat(timespec="seconds"),
        **datos,
    }


def guardar_resumen_jornada(carpeta, jornada):
    """Junta todas las actas de la jornada en un unico _jornada.json."""
    actas = []
    for f in sorted(listar_actas_validas(carpeta), key=lambda n: int(re.findall(r"\d+", n)[0])):
        with open(os.path.join(carpeta, f), "r", encoding="utf-8") as fh:
            actas.append(json.load(fh))
    with open(os.path.join(carpeta, "_jornada.json"), "w", encoding="utf-8") as fh:
        json.dump({"jornada": jornada, "total_actas": len(actas), "actas": actas},
                  fh, ensure_ascii=False, indent=2)


def numero_jornada(texto):
    m = re.search(r"(\d+)", texto or "")
    return int(m.group(1)) if m else None


def leer_texto_jornada(page):
    try:
        page.wait_for_selector("h3.jornada", timeout=15000)
        return page.locator("h3.jornada").first.inner_text().strip()
    except Exception:
        return "Jornada Desconocida"


def buscar_boton_siguiente(page):
    """
    Devuelve el locator del boton 'Siguiente' o None.
    En la web es: <a href="javascript:IrA(N);">Siguiente <i class="fa-chevron-right"></i></a>
    Se exige que el texto EMPIECE por 'Siguiente' (nunca 'Anterior') y que el href sea IrA(...).
    Aparece dos veces (arriba y abajo de la pagina); se usa el primero.
    """
    cand = page.locator("a[href^='javascript:IrA']").filter(
        has_text=re.compile(r"^\s*Siguiente", re.I)
    )
    return cand.first if cand.count() > 0 else None


def urls_de_actas(page):
    urls = []
    for a in page.locator("a[title='Acta del partido'], a[href*='NFG_CmpPartido']").all():
        href = a.get_attribute("href")
        if href and href not in urls:
            urls.append(href)
    return urls


def descargar_actas_rfef():
    with sync_playwright() as p:
        print("Conectando con la sesión abierta de Opera...")
        try:
            browser = p.chromium.connect_over_cdp("http://localhost:9222")
        except Exception:
            print("\n❌ Error: No se pudo conectar a Opera.")
            print("Asegúrate de haber iniciado Opera con: --remote-debugging-port=9222")
            return

        context = browser.contexts[0]
        # Pagina PRINCIPAL: se queda siempre visible, solo se usa para ver la jornada y pulsar 'Siguiente'
        page = context.pages[0] if context.pages else context.new_page()

        print("\nCargando la página inicial...")
        page.goto(URL_INICIAL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(3)

        jornadas_esperadas = 30    

        while True:
            texto_jornada = leer_texto_jornada(page)
            num_jornada = numero_jornada(texto_jornada)

            print("\n==========================================")
            print(f" PROCESANDO: {texto_jornada.upper()}")
            print("==========================================")

            nombre_carpeta = re.sub(r'[\\/:*?"<>|]', "", texto_jornada).replace(" ", "_")
            carpeta_jornada = os.path.join(CARPETA_TEMPORADA, nombre_carpeta)
            os.makedirs(carpeta_jornada, exist_ok=True)

            urls_actas = urls_de_actas(page)
            total_actas = len(urls_actas)
            if total_actas == 0:
                print("No se encontraron actas en esta jornada. ¡Proceso finalizado!")
                break

            print(f"Se encontraron {total_actas} actas en la página.")

            if len(listar_actas_validas(carpeta_jornada)) >= total_actas:
                print(f" -> La jornada ya está completa con JSON válidos ({total_actas}/{total_actas}).")
            else:
                for i, rel_href in enumerate(urls_actas, start=1):
                    ruta_json = os.path.join(carpeta_jornada, f"Acta_Partido_{i}.json")
                    ruta_html = os.path.join(carpeta_jornada, f"Acta_Partido_{i}.html")

                    if validar_json(ruta_json):
                        print(f" [{i}/{total_actas}] 'Acta_Partido_{i}.json' ya existe y es válido. Saltando...")
                        continue

                    url_completa = rel_href if rel_href.startswith("http") else f"https://resultados.rfef.es{rel_href}"

                    time.sleep(3)
                    print(f" [{i}/{total_actas}] Abriendo acta en una pestaña nueva...")

                    # Pestaña nueva: la principal NO se toca
                    acta_page = context.new_page()

                    acta_cargada = False
                    for intento_acta in range(1, 3):
                        try:
                            acta_page.goto(url_completa, timeout=30000)
                            acta_page.wait_for_load_state("networkidle")
                            acta_cargada = True
                            break
                        except Exception:
                            print(f"   ⚠️ Error cargando el acta {i}. Reintentando ({intento_acta}/2)...")
                            time.sleep(3)

                    if not acta_cargada:
                        print(f"   ❌ Fallo de red en el acta {i}. Interrumpiendo jornada para reintento automático.")
                        acta_page.close()
                        break

                    acta_page.wait_for_timeout(1000)

                    try:
                        datos = extraer_acta(acta_page, url_completa, texto_jornada)
                        with open(ruta_json, "w", encoding="utf-8") as f:
                            json.dump(datos, f, ensure_ascii=False, indent=2)
                        if GUARDAR_HTML:
                            with open(ruta_html, "w", encoding="utf-8") as f:
                                f.write(acta_page.content())
                    except Exception as e:
                        print(f"   ⚠️ Error extrayendo el acta {i}: {e}")

                    acta_page.close()
                    page.bring_to_front()   # vuelve a mostrar la pagina principal

                    if validar_json(ruta_json):
                        n_tablas = len(json.load(open(ruta_json, encoding="utf-8")).get("tablas", []))
                        print(f"   ✓ 'Acta_Partido_{i}.json' guardado ({n_tablas} tablas).")
                    else:
                        print("   ⚠️ JSON incompleto. Se elimina el archivo.")
                        if os.path.exists(ruta_json):
                            os.remove(ruta_json)

                # Verificacion: ¿estan TODAS las actas de la jornada?
                if len(listar_actas_validas(carpeta_jornada)) < total_actas:
                    print(f"\n⚠️ Jornada incompleta ({len(listar_actas_validas(carpeta_jornada))}/{total_actas} JSON válidos).")
                    esperar_tiempo(minutos=5)
                    page.reload(wait_until="domcontentloaded")
                    continue

            guardar_resumen_jornada(carpeta_jornada, texto_jornada)
            print(f"✅ {texto_jornada}: {total_actas}/{total_actas} actas descargadas.")

            # ---- AVANZAR: solo cuando estan todas las actas ----
            btn_siguiente = buscar_boton_siguiente(page)

            if btn_siguiente is None:
                print("\n🏁 No hay botón 'Siguiente': es la última jornada.")
                if jornadas_esperadas and num_jornada != jornadas_esperadas:
                    print(f"   ⚠️ Ojo: esperadas {jornadas_esperadas} jornadas por los cruces y la última fue la {num_jornada}.")
                else:
                    print(f"   ✓ Coincide con las {jornadas_esperadas} jornadas calculadas por equipos y cruces.")
                break

            if jornadas_esperadas and num_jornada and num_jornada >= jornadas_esperadas:
                print(f"\n🏁 Jornada {num_jornada} = última calculada ({jornadas_esperadas}). Fin.")
                break

            page.bring_to_front()
            time.sleep(3)
            print("➡️ Pulsando 'Siguiente'...")
            try:
                btn_siguiente.scroll_into_view_if_needed()
                btn_siguiente.click()
            except Exception:
                btn_siguiente.evaluate("el => el.click()")

            # Esperar a que cambie la jornada (AJAX o recarga completa)
            cambio = False
            for _ in range(30):
                time.sleep(0.5)
                try:
                    nuevo = page.locator("h3.jornada").first.inner_text().strip()
                    if nuevo and nuevo != texto_jornada:
                        cambio = True
                        break
                except Exception:
                    pass  # la pagina se esta recargando
            if not cambio:
                print("⚠️ La jornada no cambió tras pulsar 'Siguiente'. Fin para evitar bucle.")
                break

            try:
                page.wait_for_selector("a[title='Acta del partido'], a[href*='NFG_CmpPartido']", timeout=10000)
            except Exception:
                print("⚠️ No se detectaron enlaces de actas tras la espera.")
            time.sleep(2)


if __name__ == "__main__":
    descargar_actas_rfef()
