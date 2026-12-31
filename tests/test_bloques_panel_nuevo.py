"""Compinche y Ready4Drive: los avisos no paran la corrida.

Mismos avisos que en Paripe, con dos diferencias: el flujo se abre en un iframe
de `paripe.io/imhere-light`, y ahi dentro tambien pueden salir.
"""

from __future__ import annotations

import pytest

from automation.compinche_site import CompincheSite
from automation.ready4drive_site import Ready4DriveSite
from tests.test_paripe_panel_nuevo import CARTEL, HORARIO, PAGINA, SELFIE, _abrir_sin_x, navegador  # noqa: F401

LISTO = "<button onclick='cerrar(this)'>Listo</button>"
FLUJO = "https://paripe.io/imhere-light"
DENTRO = PAGINA.split("</main>")[1] + "<script>abrir(`" + SELFIE + "`)</script>"


@pytest.fixture(params=[CompincheSite, Ready4DriveSite])
def sitio(request):
    return request.param()


@pytest.fixture
def page(navegador):  # noqa: F811
    contexto = navegador.new_context()
    pagina = contexto.new_page()
    pagina.route(FLUJO, lambda ruta: ruta.fulfill(body=DENTRO, content_type="text/html"))
    pagina.set_content(PAGINA)
    pagina.evaluate(
        """(url) => { window.abrirFlujo = () => {
            const f = document.createElement('iframe'); f.src = url; f.title = 'He llegado';
            f.style = 'position:fixed;inset:0;width:100%;height:100%'; document.body.append(f); };
            window.alMarcar = window.abrirFlujo; }""",
        FLUJO,
    )
    yield pagina
    contexto.close()


def _hasta_la_foto(sitio, page) -> None:
    accion = sitio._get_action_spec("He llegado")
    cuadros = len(page.frames)
    sitio._click_action_card(page, accion)
    flujo = sitio._wait_for_flow_root(page, accion, timeout_ms=8_000, expected_min_frame_count=cuadros + 1)
    assert flujo.is_iframe
    assert flujo.root.locator("input[type=file]").count() == 1


def test_los_avisos_en_cadena_no_paran_la_corrida(sitio, page) -> None:
    page.evaluate("([a, b]) => { abrir(a); window.cola = [b]; }", [CARTEL, HORARIO])

    _hasta_la_foto(sitio, page)

    assert page.evaluate("window.clicks") == 1
    assert not page.evaluate("window.auto")


def test_el_aviso_sin_x_se_cierra(sitio, page) -> None:
    _abrir_sin_x(page, HORARIO + LISTO)

    _hasta_la_foto(sitio, page)

    assert page.evaluate("window.clicks") == 1


@pytest.mark.parametrize("aviso", [CARTEL, "<h2>Nuevo: verificamos tu foto más rápido</h2>", None])
def test_un_click_perdido_se_repite(sitio, page, aviso) -> None:
    page.evaluate(
        "(a) => { window.alMarcar = () => { window.alMarcar = window.abrirFlujo; if (a) abrir(a); }; }", aviso
    )

    _hasta_la_foto(sitio, page)

    assert page.evaluate("window.clicks") == 2


def test_con_el_flujo_abierto_no_se_repite_el_click(sitio, page) -> None:
    page.evaluate("window.abrirFlujo()")

    assert not sitio._repetir_accion_inicial(page, sitio._get_action_spec("He llegado"))
    assert page.evaluate("window.clicks") == 0


@pytest.mark.parametrize(
    ("cuerpo", "se_cierra"),
    [
        (CARTEL, True),
        (HORARIO + LISTO, True),
        (SELFIE, False),
        ("<h2>Ocurrió un error, intenta de nuevo</h2>", False),
        ("<p>No hay bloque disponible</p>", False),
    ],
)
def test_avisos_dentro_del_recuadro(sitio, page, cuerpo, se_cierra) -> None:
    page.evaluate("window.abrirFlujo()")
    recuadro = page.frame(url=FLUJO) or page.wait_for_event("framenavigated")
    recuadro.wait_for_function("window.cola !== undefined && document.querySelector('[role=dialog]')")
    recuadro.evaluate("(c) => abrir(c)", cuerpo)

    sitio._cerrar_dialogos_ajenos(page, momento="espera_bloque")

    assert recuadro.locator("[role=dialog]").count() == (0 if se_cierra else 1)


@pytest.mark.parametrize(
    ("accion", "boton"),
    [
        ("He llegado", "Marcar He llegado"),
        ("He llegado Instantaneas", "Oferta instantánea"),
        ("Selfie en ruta", "Selfie en ruta"),
    ],
)
def test_cada_accion_encuentra_su_boton(sitio, page, accion, boton) -> None:
    page.evaluate("document.querySelector('main').prepend(document.querySelector('main').lastElementChild)")

    encontrado, puntos, _ = sitio._buscar_tarjeta_de_accion(page, sitio._get_action_spec(accion))

    assert encontrado.inner_text() == boton
    assert puntos >= 80
