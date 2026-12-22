import os
import time
import base64
from playwright.sync_api import sync_playwright

def validar_pdf(filepath):
    """Comprueba que el archivo PDF existe y tiene un tamaño válido (mayor a 200 KB)."""
    if os.path.exists(filepath):
        tamaño = os.path.getsize(filepath)
        if tamaño > 200000:
            return True
    return False

def esperar_tiempo(minutos=20):
    """Pausa la ejecución durante el tiempo especificado mostrando la cuenta atrás en consola."""
    print(f"\n⏳ Posible bloqueo o caída del servidor. Esperando {minutos} minutos antes de reintentar...")
    for min_restantes in range(minutos, 0, -5):
        print(f"   --> Tiempo restante de espera: {min_restantes} minutos...")
        time.sleep(300)
    print("✓ Tiempo de pausa cumplido. Reintentando acceso a la web...\n")


# PONER EN POWERSHELL  & "C:\Users\curro\AppData\Local\Programs\Opera\opera.exe" --remote-debugging-port=9222


def descargar_actas_rfef():
    CARPETA_TEMPORADA = "23-24"
    
    # URL Inicial
    URL_INICIAL = "https://marcadores.rfef.es/pnfg/NPcd/NFG_CmpJornada?cod_primaria=1000120&CodCompeticion=23289361&CodGrupo=23289362&CodTemporada=21&cod_agrupacion=&CodJornada=2&Sch_Codigo_Delegacion=&Sch_Tipo_Juego="

    with sync_playwright() as p:
        print("Conectando con la sesión abierta de Opera...")
        try:
            browser = p.chromium.connect_over_cdp("http://localhost:9222")
        except Exception as e:
            print("\n❌ Error: No se pudo conectar a Opera.")
            print("Asegúrate de haber iniciado Opera con: --remote-debugging-port=9222")
            return

        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()

        # 1. CARGA INICIAL DE LA PÁGINA WEB
        print("\nCargando la página inicial...")
        page.goto(URL_INICIAL, wait_until="domcontentloaded", timeout=60000)
        
        print("👀 Pausa de 3 segundos para observar la carga inicial...")
        time.sleep(3)

        while True:
            # Detectar en qué jornada estamos leyendo el título de la web
            try:
                page.wait_for_selector("h3.jornada, .header_resultados", timeout=15000)
                texto_jornada = page.locator("h3.jornada, .header_resultados").first.inner_text().strip()
            except Exception:
                texto_jornada = "Jornada Desconocida"

            print(f"\n==========================================")
            print(f" PROCESANDO: {texto_jornada.upper()}")
            print(f"==========================================")

            nombre_carpeta = texto_jornada.replace(" ", "_")
            carpeta_jornada = os.path.join(CARPETA_TEMPORADA, nombre_carpeta)
            os.makedirs(carpeta_jornada, exist_ok=True)

            # Extraer los enlaces de las actas presentes en la página actual
            actas_locators = page.locator("a[title='Acta del partido'], a[href*='NFG_CmpPartido']").all()
            urls_actas = []
            for btn in actas_locators:
                href = btn.get_attribute("href")
                if href and href not in urls_actas:
                    urls_actas.append(href)

            total_actas = len(urls_actas)

            if total_actas == 0:
                print(f"No se encontraron actas en esta jornada. ¡Proceso finalizado!")
                break

            print(f"Se encontraron {total_actas} actas en la página.")

            pdfs_validos = [
                f for f in os.listdir(carpeta_jornada) 
                if f.endswith(".pdf") and validar_pdf(os.path.join(carpeta_jornada, f))
            ]

            if len(pdfs_validos) >= total_actas:
                print(f" -> La jornada ya está completa con PDFs válidos ({len(pdfs_validos)}/{total_actas}).")
            else:
                for i, rel_href in enumerate(urls_actas, start=1):
                    futa_pdf = os.path.join(carpeta_jornada, f"Acta_Partido_{i}.pdf")
                    
                    if validar_pdf(futa_pdf):
                        print(f" [{i}/{total_actas}] 'Acta_Partido_{i}.pdf' ya existe y es válido. Saltando...")
                        continue

                    url_completa = rel_href if rel_href.startswith("http") else f"https://resultados.rfef.es{rel_href}"
                    
                    print(f"👀 Esperando 3 segundos antes de procesar el acta {i}...")
                    time.sleep(3)
                    
                    print(f" [{i}/{total_actas}] Descargando PDF...")

                    acta_page = context.new_page()
                    acta_page.emulate_media(media="screen")
                    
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

                    # Ocultar cabeceras y elementos sobrantes
                    acta_page.evaluate("""() => {
                        const style = document.createElement('style');
                        style.innerHTML = `
                            header, footer, .header, #navigation1, .btn_pdf, 
                            .page-prefooter, .page-toolbar, #botontop, .nav-menus-wrapper,
                            .dropdown, .dropdown-menu {
                                display: none !important;
                            }
                            body, main, .container {
                                padding-top: 0 !important;
                                margin-top: 0 !important;
                            }
                        `;
                        document.head.appendChild(style);
                    }""")

                    acta_page.wait_for_timeout(1000)

                    cdp = acta_page.context.new_cdp_session(acta_page)
                    pdf_data = cdp.send("Page.printToPDF", {
                        "printBackground": True,
                        "preferCSSPageSize": True
                    })

                    with open(futa_pdf, "wb") as f:
                        f.write(base64.b64decode(pdf_data['data']))

                    acta_page.close()

                    if validar_pdf(futa_pdf):
                        print(f"   ✓ 'Acta_Partido_{i}.pdf' verificado correctamente.")
                    else:
                        print(f"   ⚠️ PDF incompleto. Se elimina el archivo corrupto.")
                        if os.path.exists(futa_pdf):
                            os.remove(futa_pdf)

                # Verificación final de la jornada actual
                pdfs_validos_fin = [
                    f for f in os.listdir(carpeta_jornada) 
                    if f.endswith(".pdf") and validar_pdf(os.path.join(carpeta_jornada, f))
                ]
                
                if len(pdfs_validos_fin) < total_actas:
                    print(f"\n⚠️ Jornada incompleta ({len(pdfs_validos_fin)}/{total_actas} PDFs válidos).")
                    esperar_tiempo(minutos=20)
                    continue

            # 2. AVANZAR A LA SIGUIENTE JORNADA
            print(f"\nBuscando el botón 'Siguiente' en la página...")
            
            btn_siguiente = page.locator("a").filter(has_text="Siguiente").first

            if btn_siguiente.count() > 0 and btn_siguiente.is_visible():
                texto_actual = texto_jornada

                print("👀 Esperando 3 segundos en pantalla antes de pulsar 'Siguiente'...")
                time.sleep(3)

                print("✓ Pulsando botón 'Siguiente'...")
                try:
                    btn_siguiente.scroll_into_view_if_needed()
                    btn_siguiente.click(force=True)
                except Exception:
                    print("Ejecutando clic directo vía JavaScript...")
                    btn_siguiente.evaluate("el => el.click()")

                print("Esperando actualización por AJAX...")
                try:
                    page.wait_for_function(
                        "prev => document.querySelector('h3.jornada, .header_resultados')?.innerText.strip() !== prev",
                        arg=texto_actual,
                        timeout=15000
                    )
                except Exception:
                    print("⚠️ La página tardó en responder o no cambió el texto de la jornada.")

                try:
                    page.wait_for_selector("a[title='Acta del partido'], a[href*='NFG_CmpPartido']", timeout=10000)
                except Exception:
                    print("⚠️ No se detectaron enlaces de actas tras la espera.")

                print("👀 Esperando 3 segundos adicionales para ver la nueva jornada cargada en pantalla...")
                time.sleep(3)
            else:
                print("❌ No se encontró el botón 'Siguiente' o se ha alcanzado la última jornada. Fin del scraping.")
                break

if __name__ == "__main__":
    descargar_actas_rfef()