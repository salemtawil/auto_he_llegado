"""Dialogo del propietario: verificacion por video si se puede, omitir si no.

Caso real (Paripe, 2026-11-20): el dialogo "Verificacion del propietario de la
cuenta" trae tres opciones de acordeon. Al desplegar "Verificacion automatica
de video" aparece la fila "Elegir 3 fotos" y un "Continuar":

- con las 3 selfies del dueno ya guardadas, "Continuar" esta activo: se pulsa,
  el sitio verifica y despues pide la selfie normal;
- sin ellas, "Continuar" sale apagado con "Guarda las 3 selfies para
  continuar": hay que elegir "Omitir verificacion" y su "Continuar con selfie".

La estructura es la del DOM capturado en el diagnostico: cada opcion es un
<button aria-expanded> dentro de un <div>, y su panel es hermano del boton.
"""

from __future__ import annotations

import pytest

from automation.compinche_site import CompincheSite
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


def _opcion(clave: str, titulo: str, sub: str, expandida: bool = False) -> str:
    return f"""
      <div class="opcion">
        <button type="button" aria-expanded="{'true' if expandida else 'false'}" data-clave="{clave}"
                style="display:block;width:300px;height:48px">
          <span><svg width="10" height="10"></svg></span>
          <span><span>{titulo}</span><span>{sub}</span></span>
          <span aria-hidden="true"></span>
        </button>
        <div class="panel" data-panel="{clave}"></div>
      </div>"""


def dialogo_del_propietario(
    *, con_fotos: bool, apagado_solo_por_texto: bool = False, demora_ms: int = 400
) -> str:
    """El dialogo del sitio. `con_fotos` decide si el Continuar del video se enciende."""

    if con_fotos:
        panel_video = (
            '<button type="button" id="elegir_fotos">Las 3 fotos guardadas'
            "<span>Toca para revisarlos o cambiarlas</span></button>"
            '<button type="button" id="continuar_video">Continuar <svg width="8" height="8"></svg></button>'
        )
    elif apagado_solo_por_texto:
        panel_video = (
            '<button type="button" id="elegir_fotos">Elegir 3 fotos</button>'
            '<button type="button" id="continuar_video" class="opacity-50">Continuar</button>'
            "<p>Guarda las 3 selfies para continuar.</p>"
        )
    else:
        panel_video = (
            '<button type="button" id="elegir_fotos">Elegir 3 fotos</button>'
            '<button type="button" id="continuar_video" disabled>Continuar</button>'
            "<p>Guarda las 3 selfies para continuar.</p>"
        )
    paneles = {
        "enlace": '<input value="https://ejemplo/verify/x"><button type="button" id="copiar">Copiar enlace</button>',
        "video": panel_video,
        "omitir": '<button type="button" id="continuar_selfie">Continuar con selfie</button>',
    }
    return f"""
    <div id="dlg" role="dialog" aria-modal="true" data-headlessui-state="open">
      <div style="position:fixed;inset:0;background:rgba(0,0,0,.4)"></div>
      <div style="position:fixed;inset:0;overflow:auto">
        <div id="panel" style="margin:20px auto;width:340px;background:#fff;padding:10px">
          <button type="button" id="cerrar" style="width:20px;height:20px"><svg width="8" height="8"></svg></button>
          <h3>Verificación del propietario de la cuenta</h3>
          <p>Elige cómo continuar</p>
          {_opcion("enlace", "Enviar enlace al dueño", "El dueño se verifica desde su propio teléfono.", True)}
          {_opcion("video", "Verificación automática de video", "Sube tres selfies del dueño.")}
          {_opcion("omitir", "Omitir verificación", "Continúa solo con tu selfie.")}
        </div>
      </div>
    </div>
    <script>
      window.pulsados = [];
      const PANELES = {__import__("json").dumps(paneles)};
      function selfie(texto) {{
        document.querySelector('#panel').innerHTML = '<p>' + texto + '</p>' +
          '<form><input type="file" id="user_avatar"><button type="button">Continuar</button></form>';
      }}
      function abrir(clave) {{
        for (const b of document.querySelectorAll('[data-clave]')) {{
          b.setAttribute('aria-expanded', b.dataset.clave === clave ? 'true' : 'false');
        }}
        for (const p of document.querySelectorAll('[data-panel]')) {{
          p.innerHTML = p.dataset.panel === clave ? PANELES[clave] : '';
        }}
      }}
      abrir('enlace');
      document.addEventListener('click', (e) => {{
        const b = e.target.closest('button');
        if (!b) return;
        window.pulsados.push(b.id || b.dataset.clave);
        if (b.dataset.clave) {{ abrir(b.dataset.clave); return; }}
        if (b.id === 'continuar_video' && !b.disabled && !b.classList.contains('opacity-50')) {{
          document.querySelector('#panel').innerHTML = '<p>Verificando video...</p>';
          setTimeout(() => selfie('Verificación de video completada'), {demora_ms});
        }}
        if (b.id === 'continuar_selfie') selfie('Para continuar, tómate una foto tipo selfie');
      }}, true);
    </script>"""


PROHIBIDOS = {"elegir_fotos", "copiar", "cerrar"}


def _resolver_paripe(page):
    dialogo = page.locator('[role="dialog"]').first
    return ParipeSite()._complete_owner_verification_selfie_step(  # noqa: SLF001
        dialogo, page=page, progress_callback=None, timeout_ms=8_000
    )


def test_con_fotos_guardadas_se_usa_la_verificacion_por_video(page) -> None:
    page.set_content(dialogo_del_propietario(con_fotos=True))

    resultado = _resolver_paripe(page)

    assert resultado.locator("input[type=file]").count() == 1
    pulsados = page.evaluate("window.pulsados")
    assert pulsados == ["video", "continuar_video"], pulsados
    assert page.evaluate("document.querySelectorAll('[data-ahl-opcion]').length") == 0


def test_sin_fotos_el_continuar_apagado_no_se_toca_y_se_omite(page) -> None:
    page.set_content(dialogo_del_propietario(con_fotos=False))

    resultado = _resolver_paripe(page)

    assert resultado.locator("input[type=file]").count() == 1
    pulsados = page.evaluate("window.pulsados")
    assert "continuar_video" not in pulsados
    assert not PROHIBIDOS & set(pulsados), pulsados
    assert pulsados[-2:] == ["omitir", "continuar_selfie"], pulsados


def test_apagado_solo_por_el_aviso_tambien_cuenta_como_apagado(page) -> None:
    """Si el sitio lo apaga solo con estilo, el aviso de las 3 selfies lo delata."""

    page.set_content(dialogo_del_propietario(con_fotos=False, apagado_solo_por_texto=True))

    _resolver_paripe(page)

    pulsados = page.evaluate("window.pulsados")
    assert "continuar_video" not in pulsados
    assert pulsados[-2:] == ["omitir", "continuar_selfie"], pulsados


def test_el_dialogo_viejo_sin_opcion_de_video_sigue_omitiendo(page) -> None:
    contenido = dialogo_del_propietario(con_fotos=True).replace(
        _opcion("video", "Verificación automática de video", "Sube tres selfies del dueño."), ""
    )
    page.set_content(contenido)

    resultado = _resolver_paripe(page)

    assert resultado.locator("input[type=file]").count() == 1
    assert page.evaluate("window.pulsados")[-2:] == ["omitir", "continuar_selfie"]


@pytest.mark.parametrize("con_fotos", [True, False])
def test_compinche_dentro_de_un_iframe(page, con_fotos) -> None:
    """Compinche y Ready4Drive llevan el flujo en un iframe: la raiz es un Frame."""

    page.route(
        "https://verify.example/owner",
        lambda route: route.fulfill(
            body="<html><body>" + dialogo_del_propietario(con_fotos=con_fotos) + "</body></html>",
            content_type="text/html; charset=utf-8",
        ),
    )
    page.set_content('<iframe title="He llegado" src="https://verify.example/owner" style="width:400px;height:600px"></iframe>')
    frame = page.frames[1]
    frame.locator("[data-clave=omitir]").wait_for()

    resultado = CompincheSite()._complete_owner_verification_selfie_step(  # noqa: SLF001
        frame, page=page, progress_callback=None, timeout_ms=8_000
    )

    assert resultado.locator("input[type=file]").count() == 1
    pulsados = frame.evaluate("window.pulsados")
    assert not PROHIBIDOS & set(pulsados), pulsados
    if con_fotos:
        assert pulsados == ["video", "continuar_video"], pulsados
    else:
        assert "continuar_video" not in pulsados
        assert pulsados[-2:] == ["omitir", "continuar_selfie"], pulsados


def test_la_espera_larga_del_video_avisa_y_cierra_avisos_ajenos(page, monkeypatch) -> None:
    """La verificacion real tarda 3-4 minutos: el panel debe ver que sigue viva."""

    page.set_content(dialogo_del_propietario(con_fotos=True, demora_ms=2_500))
    # Un aviso del sitio que sale a mitad de la verificacion.
    page.evaluate("""() => setTimeout(() => {
        document.body.insertAdjacentHTML('beforeend',
          '<div id="aviso" role="dialog" aria-modal="true" data-headlessui-state="open">' +
          '<div style="position:fixed;inset:0;background:#0006"></div>' +
          '<div style="position:fixed;inset:0"><div style="margin:50px;background:#fff">' +
          '<p>Tu suscripcion expira pronto</p>' +
          '<button type="button" id="mas_tarde">Más tarde</button></div></div></div>');
        document.getElementById('mas_tarde').addEventListener('click',
          () => document.getElementById('aviso').remove());
    }, 800)""")
    sitio = ParipeSite()
    monkeypatch.setattr(sitio, "AVISO_ESPERA_VIDEO_S", 0.5)
    mensajes: list[str] = []
    eventos: list[str] = []
    sitio._record_timeline_event = lambda evento, **_d: eventos.append(evento)  # type: ignore[method-assign]  # noqa: SLF001

    resultado = sitio._complete_owner_verification_selfie_step(  # noqa: SLF001
        page.locator("#dlg"),
        page=page,
        progress_callback=lambda _fase, mensaje: mensajes.append(mensaje),
        timeout_ms=8_000,
    )

    assert resultado.locator("input[type=file]").count() == 1
    assert sum("Verificacion por video en curso" in m for m in mensajes) >= 2, mensajes
    assert page.locator("#aviso").count() == 0
    assert "dialogo_ajeno_cerrado" in eventos
    assert "verificacion_por_video_terminada" in eventos


def test_la_espera_reconoce_el_dialogo_abierto_en_enviar_enlace(page) -> None:
    """Diagnostico 2026-11-20: el sitio abre el dialogo con "Enviar enlace al
    dueno" desplegado. Sin "Continuar con selfie" ni input a la vista, la
    espera de la fase de foto no lo reconocia y se quedaba 27 s parada."""

    from time import monotonic

    page.set_content("<main><p>Panel</p></main>")
    page.evaluate(
        "(h) => setTimeout(() => { document.body.insertAdjacentHTML('beforeend', h); }, 300)",
        dialogo_del_propietario(con_fotos=False).split("<script>")[0],
    )
    sitio = ParipeSite()

    empezo = monotonic()
    contexto = sitio._wait_for_photo_phase(page, progress_callback=None, timeout_ms=12_000)  # noqa: SLF001
    tardo = monotonic() - empezo

    assert tardo < 3, f"tardo {tardo:.1f} s en reconocer el dialogo del propietario"
    assert "propietario" in contexto.inner_text()


@pytest.mark.parametrize("sitio", [ParipeSite, CompincheSite])
def test_el_panel_no_se_confunde_con_el_dialogo(page, sitio) -> None:
    """El panel dice "Faltan las fotos del dueno de la cuenta": eso NO es el dialogo."""

    page.set_content("<main><p>Faltan las fotos del dueño de la cuenta</p><button>He llegado</button></main>")

    assert sitio()._find_pre_selfie_context_now(page) is None  # noqa: SLF001


def test_compinche_reconoce_el_dialogo_en_enviar_enlace_dentro_del_iframe(page) -> None:
    page.route(
        "https://verify.example/owner",
        lambda route: route.fulfill(
            body="<html><body>" + dialogo_del_propietario(con_fotos=False) + "</body></html>",
            content_type="text/html; charset=utf-8",
        ),
    )
    page.set_content('<iframe src="https://verify.example/owner" style="width:400px;height:600px"></iframe>')
    page.frames[1].locator("#copiar").wait_for()

    assert CompincheSite()._find_pre_selfie_context_now(page) is not None  # noqa: SLF001
