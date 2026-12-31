"""El panel nuevo de Paripe (diagnostico 2026-12-30).

Al entrar sale el cartel "Verificacion facial por video". Habla de fotos y de
verificacion, asi que se tomaba por el dialogo de la selfie y no se cerraba: el
click en "Marcar He llegado" se perdia y el agente tenia que seguir a mano.
"""

from __future__ import annotations

import pytest

from automation.paripe_site import ParipeSite

pytest.importorskip("playwright")
from playwright.sync_api import Error, sync_playwright  # noqa: E402

CARTEL = """<h2>Verificación facial por video</h2><p>No te preocupes, ¡ya la hacemos!</p>
<ul><li>Con foto</li><li>Con video</li></ul><button type="button" onclick="cerrar(this)">¡Perfecto!</button>"""
HORARIO = "<h2>Horario especial de fin de año</h2><p>Nuestro equipo estará disponible.</p>"
SELFIE = """<h2>Para continuar, tómate una foto tipo selfie</h2>
<form><input type="file" id="user_avatar"><button type="submit">Continuar</button></form>"""

PAGINA = """
<main>
  <button onclick="marcar()">Marcar He llegado</button>
  <button>Oferta instantánea</button><button>Selfie en ruta</button>
  <button onclick="window.auto = true">Auto He llegado Paripe marca tu He llegado por ti. Elegir bloques</button>
</main>
<div id="capa"></div>
<script>
  window.clicks = 0; window.cola = [];
  function abrir(cuerpo) {
    document.getElementById('capa').innerHTML =
      `<div role="dialog" aria-modal="true" data-headlessui-state="open">
         <div style="position:fixed;inset:0;background:rgba(0,0,0,.5)"></div>
         <div style="position:fixed;left:300px;top:200px;width:300px;background:#fff">
           <button type="button" aria-label="Cerrar" onclick="cerrar(this)"><svg width="9" height="9"></svg></button>
           ${cuerpo}</div></div>`;
  }
  function cerrar(b) {
    b.closest('[role=dialog]').remove();
    if (window.cola.length) abrir(window.cola.shift());
  }
  function marcar() { window.clicks++; if (window.alMarcar) window.alMarcar(); else abrir(window.selfie); }
</script>
"""


@pytest.fixture(scope="module")
def navegador():
    with sync_playwright() as playwright:
        try:
            instancia = playwright.chromium.launch(headless=True, channel="chrome")
        except Error:
            pytest.skip("hace falta Google Chrome local para estas pruebas")
        yield instancia
        instancia.close()


@pytest.fixture
def page(navegador):
    contexto = navegador.new_context()
    pagina = contexto.new_page()
    pagina.set_content(PAGINA)
    pagina.evaluate("(s) => { window.selfie = s; }", SELFIE)
    yield pagina
    contexto.close()


def _abrir_sin_x(page, cuerpo: str) -> None:
    """Aviso sin X y que ignora Escape, como el del horario de fin de ano."""

    page.evaluate("(c) => { abrir(c); document.querySelector('[aria-label=Cerrar]').remove(); }", cuerpo)


def _hasta_la_foto(page) -> ParipeSite:
    sitio = ParipeSite()
    sitio._click_initial_action(page, "He llegado", timeout_ms=5_000)
    dialogo = sitio._wait_for_photo_phase(
        page, progress_callback=None, timeout_ms=1_000, action_name="He llegado"
    )
    assert dialogo.locator("input[type=file]").count() == 1
    return sitio


def test_los_avisos_en_cadena_no_paran_la_corrida(page) -> None:
    page.evaluate("([a, b]) => { abrir(a); window.cola = [b]; }", [CARTEL, HORARIO])

    _hasta_la_foto(page)

    assert page.evaluate("window.clicks") == 1
    assert not page.evaluate("window.auto")


@pytest.mark.parametrize("aviso", [CARTEL, HORARIO])
def test_si_un_aviso_se_traga_el_click_se_repite(page, aviso) -> None:
    page.evaluate("(a) => { window.alMarcar = () => { window.alMarcar = null; abrir(a); }; }", aviso)

    _hasta_la_foto(page)

    assert page.evaluate("window.clicks") == 2


def test_un_click_perdido_sin_aviso_tambien_se_repite(page) -> None:
    page.evaluate("() => { window.alMarcar = () => { window.alMarcar = null; }; }")

    _hasta_la_foto(page)

    assert page.evaluate("window.clicks") == 2


def test_un_aviso_desconocido_que_parece_del_flujo_no_atasca(page) -> None:
    aviso = "<h2>Nuevo: verificamos tu foto más rápido</h2><button>Ver planes</button>"
    page.evaluate("(a) => { window.alMarcar = () => { window.alMarcar = null; abrir(a); }; }", aviso)

    _hasta_la_foto(page)

    assert page.evaluate("window.clicks") == 2


@pytest.mark.parametrize("texto", ["Listo", "¡Listo!", "Vamos allá"])
def test_un_aviso_sin_x_se_cierra_con_su_unico_boton(page, texto) -> None:
    _abrir_sin_x(page, HORARIO + f"<button onclick='cerrar(this)'>{texto}</button>")

    _hasta_la_foto(page)

    assert page.evaluate("window.clicks") == 1


def test_un_aviso_de_varias_paginas_se_pasa_entero(page) -> None:
    pasar = "this.previousElementSibling.remove(); this.textContent='Listo'; this.onclick=()=>cerrar(this)"
    _abrir_sin_x(page, HORARIO + f'<button>Atrás</button><button onclick="{pasar}">Siguiente</button>')

    _hasta_la_foto(page)

    assert page.evaluate("window.clicks") == 1


@pytest.mark.parametrize("texto", ["Pagar ahora", "Aceptar", "Renovar", "Ver planes"])
def test_nunca_se_pulsa_un_unico_boton_que_haga_algo(page, texto) -> None:
    _abrir_sin_x(page, f"<h2>Oferta de fin de año</h2><button onclick='window.hecho = 1'>{texto}</button>")

    ParipeSite()._despejar_avisos_del_panel(page)

    assert not page.evaluate("window.hecho")


def test_una_carga_en_curso_no_se_cierra(page) -> None:
    page.evaluate("abrir('<h2>Verificación</h2><p>Cargando...</p>')")

    ParipeSite()._despejar_avisos_del_panel(page)

    assert page.locator("[role=dialog]").count() == 1


def test_con_un_dialogo_abierto_no_se_repite_el_click(page) -> None:
    page.evaluate("abrir('<h2>Verificación del propietario de la cuenta</h2>')")

    assert not ParipeSite()._repetir_accion_inicial(page, "He llegado")
    assert page.evaluate("window.clicks") == 0


@pytest.mark.parametrize(
    "cuerpo",
    [
        SELFIE,
        "<h2>Verificación del propietario de la cuenta</h2><button>Verificación por video</button>",
        "<h2>Verificación facial por video</h2><div role='radio'>Con video</div>",
    ],
)
def test_un_dialogo_del_flujo_no_se_cierra_durante_la_corrida(page, cuerpo) -> None:
    page.evaluate("(c) => abrir(c)", cuerpo)

    assert ParipeSite()._cerrar_dialogos_ajenos(page, momento="espera_foto") == 0
    assert page.locator("[role=dialog]").count() == 1


def test_antes_de_empezar_se_cierra_cualquier_aviso_que_no_pida_datos(page) -> None:
    page.evaluate("abrir('<h2>Nuevo: sube tu foto más rápido</h2>')")

    ParipeSite()._despejar_avisos_del_panel(page)

    assert page.locator("[role=dialog]").count() == 0


@pytest.mark.parametrize(
    ("accion", "boton"),
    [
        ("He llegado", "Marcar He llegado"),
        ("He llegado instantáneo", "Oferta instantánea"),
        ("Selfie en ruta", "Selfie en ruta"),
    ],
)
def test_cada_accion_encuentra_su_boton(page, accion, boton) -> None:
    # "Auto He llegado" primero: el orden en la pagina no debe decidir.
    page.evaluate("document.querySelector('main').prepend(document.querySelector('main').lastElementChild)")
    sitio = ParipeSite()

    encontrado, puntos, _ = sitio._buscar_boton_de_accion(page, sitio._get_action_spec(accion))

    assert encontrado.inner_text() == boton
    assert puntos >= 80
