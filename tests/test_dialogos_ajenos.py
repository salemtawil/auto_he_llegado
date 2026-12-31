"""Los avisos del sitio se cierran; el dialogo del flujo, jamas.

Caso real (diagnostico 2026-11-19, Paripe): tras el login el sitio abrio un
aviso propio -un dialogo de Headless UI con fondo gris a pantalla completa-.
El click en "He llegado" choco con ese fondo, el codigo lo hizo invisible en
vez de cerrar el aviso, la pagina siguio ignorando los clicks y la corrida se
quedo con la pantalla gris. En otra corrida el aviso salio encima del modal
de la selfie y la espera de la foto no avanzo hasta que el agente lo cerro.

La estructura de los dialogos de aqui es la del sitio, tomada del diagnostico:
`div[role=dialog]` > fondo `fixed inset-0` + panel con una X sin texto. El
modal de la selfie tiene LA MISMA X: lo que distingue es el contenido.
"""

from __future__ import annotations

import pytest

from automation.paripe_site import ParipeSite

pytest.importorskip("playwright")
from playwright.sync_api import Error, sync_playwright  # noqa: E402


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch(headless=True, channel="chrome")
        except Error:
            pytest.skip("hace falta Google Chrome local para estas pruebas")
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    contexto = browser.new_context()
    pagina = contexto.new_page()
    yield pagina
    contexto.close()


def _dialogo(id_: str, cuerpo: str) -> str:
    """Un dialogo como los del sitio. La X lo quita del DOM, como Headless UI."""

    return f"""
    <div id="{id_}" class="relative z-10" role="dialog" aria-modal="true" data-headlessui-state="open">
      <div class="fixed inset-0 bg-black bg-opacity-50"
           style="position:fixed;inset:0;background:rgba(0,0,0,.5)"></div>
      <div class="fixed inset-0 overflow-y-auto" style="position:fixed;inset:0">
        <div style="margin:80px auto;width:320px;background:#fff;padding:20px;position:relative">
          <button type="button" class="btn absolute right-3 top-2"
                  onclick="document.getElementById('{id_}').remove()"
                  style="position:absolute;right:8px;top:4px;width:24px;height:24px">
            <svg viewBox="0 0 16 16" width="16" height="16"><path d="M4 4L12 12"/></svg>
          </button>
          {cuerpo}
        </div>
      </div>
    </div>"""


PANEL = """
<main>
  <button id="he-llegado" onclick="window.pulsado = (window.pulsado || 0) + 1"
          style="position:absolute;left:100px;top:150px;width:160px;height:40px">He llegado</button>
</main>
"""

AVISO = "<h2>Tu suscripcion expira pronto</h2><p>Renueva para no perder el servicio.</p>"

SELFIE = """
<h2>Para continuar, tómate una foto tipo selfie</h2>
<form><input type="file"><button type="button">Continuar</button></form>
"""

BLOQUE = """
<p>Pago</p><p>$41.5</p><p>Estación</p><p>Kent (UWA6)</p>
<button type="button" class="btn btn-primary">He llegado</button>
"""


def _abiertos(page) -> list[str]:
    return page.eval_on_selector_all('[role="dialog"]', "ds => ds.map(d => d.id)")


def test_el_aviso_que_tapa_he_llegado_se_cierra_y_el_click_llega(page) -> None:
    page.set_content(PANEL + _dialogo("aviso", AVISO))
    sitio = ParipeSite()
    eventos: list[tuple[str, dict]] = []
    sitio._record_timeline_event = lambda evento, **datos: eventos.append((evento, datos))  # type: ignore[method-assign]  # noqa: SLF001

    sitio._click_locator_resilient(  # noqa: SLF001
        page.locator("#he-llegado"), phase="initial_action", error_message="no se pudo"
    )

    assert _abiertos(page) == []
    assert page.evaluate("window.pulsado") == 1, "el click debe llegar UNA vez al boton"
    cerrados = [datos for evento, datos in eventos if evento == "dialogo_ajeno_cerrado"]
    assert cerrados and cerrados[0]["metodo"] == "x"
    # El texto queda registrado: es lo que dira que aviso saca el sitio.
    assert "expira pronto" in cerrados[0]["texto"]


def test_el_modal_de_la_selfie_no_se_toca(page) -> None:
    page.set_content(PANEL + _dialogo("selfie", SELFIE))

    assert ParipeSite()._cerrar_dialogos_ajenos(page, momento="prueba") == 0  # noqa: SLF001
    assert _abiertos(page) == ["selfie"]


def test_el_dialogo_del_bloque_no_se_toca(page) -> None:
    page.set_content(PANEL + _dialogo("bloque", BLOQUE))

    assert ParipeSite()._cerrar_dialogos_ajenos(page, momento="prueba") == 0  # noqa: SLF001
    assert _abiertos(page) == ["bloque"]


def test_un_dialogo_con_iframe_es_del_flujo(page) -> None:
    # Compinche y Ready4Drive llevan el flujo dentro de un iframe.
    page.set_content(PANEL + _dialogo("iframe", '<iframe title="x" srcdoc="hola"></iframe>'))

    assert ParipeSite()._cerrar_dialogos_ajenos(page, momento="prueba") == 0  # noqa: SLF001
    assert _abiertos(page) == ["iframe"]


def test_el_aviso_encima_de_la_selfie_se_cierra_y_la_selfie_sigue(page) -> None:
    page.set_content(PANEL + _dialogo("selfie", SELFIE) + _dialogo("aviso", AVISO))

    assert ParipeSite()._cerrar_dialogos_ajenos(page, momento="prueba") == 1  # noqa: SLF001
    assert _abiertos(page) == ["selfie"]


def test_nunca_se_pulsa_un_boton_que_haga_algo(page) -> None:
    cuerpo = """
      <h2>Tu suscripcion expira en 5 dias</h2>
      <button type="button" onclick="window.pagar = true">Pagar ahora</button>
      <button type="button" onclick="document.getElementById('aviso').remove()">Más tarde</button>
    """
    page.set_content(PANEL + _dialogo("aviso", cuerpo).replace(
        "onclick=\"document.getElementById('aviso').remove()\"\n                  style",
        "onclick=\"window.x = true\"\n                  style",
    ))

    ParipeSite()._cerrar_dialogos_ajenos(page, momento="prueba")  # noqa: SLF001

    assert page.evaluate("window.pagar") is None
    assert _abiertos(page) == [], "debe cerrarse con 'Más tarde'"


def test_sin_botones_se_usa_escape_solo_si_es_el_de_arriba(page) -> None:
    sin_botones = """
    <div id="aviso" role="dialog" aria-modal="true" data-headlessui-state="open"
         style="position:fixed;inset:0;background:rgba(0,0,0,.5)">
      <p>Novedades de la semana</p>
    </div>
    <script>
      window.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') document.getElementById('aviso')?.remove();
      });
    </script>"""
    page.set_content(PANEL + sin_botones)

    ParipeSite()._cerrar_dialogos_ajenos(page, momento="prueba")  # noqa: SLF001

    assert _abiertos(page) == []


def test_escape_nunca_se_manda_si_arriba_esta_el_flujo(page) -> None:
    # Escape cierra el dialogo de mas arriba. Si ese es la selfie, no se manda.
    aviso_sin_botones = """
    <div id="aviso" role="dialog" aria-modal="true" data-headlessui-state="open"
         style="position:fixed;inset:0"><p>Novedades de la semana</p></div>"""
    escuchador = """<script>window.escapes = 0;
      window.addEventListener('keydown', (e) => { if (e.key === 'Escape') window.escapes++; });</script>"""
    page.set_content(PANEL + aviso_sin_botones + _dialogo("selfie", SELFIE) + escuchador)

    ParipeSite()._cerrar_dialogos_ajenos(page, momento="prueba")  # noqa: SLF001

    assert page.evaluate("window.escapes") == 0
    assert "selfie" in _abiertos(page)


def test_el_fondo_de_un_dialogo_ya_no_se_oculta(page) -> None:
    """Ocultar el fondo gris fue lo que dejo la pantalla trabada."""

    page.set_content(PANEL + _dialogo("selfie", SELFIE))

    assert ParipeSite()._apartar_lo_que_tape(page.locator("#he-llegado")) is None  # noqa: SLF001
    visibilidad = page.eval_on_selector(
        "#selfie .bg-black", "el => getComputedStyle(el).visibility"
    )
    assert visibilidad == "visible"


def test_la_burbuja_del_chat_se_sigue_apartando(page) -> None:
    """Lo que no es un dialogo -el chat- se sigue apartando como antes."""

    chat = """<div id="chat" style="position:fixed;left:90px;top:140px;width:200px;height:80px;
              background:#09f"><iframe srcdoc="chat"></iframe></div>"""
    page.set_content(PANEL + chat)

    assert ParipeSite()._apartar_lo_que_tape(page.locator("#he-llegado")) is not None  # noqa: SLF001
