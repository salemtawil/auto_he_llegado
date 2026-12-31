"""Avisos sonoros de la interfaz.

El operador no mira la pantalla mientras corre un proceso de varios minutos:
un sonido le dice que termino bien sin tener que vigilar. Nunca lanza ni
bloquea: si el equipo no puede sonar, el proceso no se entera.

El sonido se elige en Ajustes. `exitosocha.wav` es el predeterminado, pero
esta en `.gitignore` -puede tener derechos de terceros y el repositorio es
publico-; los `.spec` lo meten en los instaladores internos si existe. Donde
falte, suena la campanita, que si esta en el repositorio.

Solo WAV: es lo unico que `winsound` sabe reproducir.
"""

from __future__ import annotations

import array
import logging
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from config.paths import BUNDLE_ROOT

_LOGGER = logging.getLogger("auto_he_llegado.ui")

CARPETA_DE_SONIDOS = BUNDLE_ROOT / "assets" / "sounds"

#: clave guardada en config -> (nombre en Ajustes, archivo). None: silencio.
OPCIONES_DE_SONIDO: dict[str, tuple[str, str | None]] = {
    "exitosocha": ("Exitosocha", "exitosocha.wav"),
    "campanita": ("Campanita", "campanita.wav"),
    "marimba": ("Marimba", "marimba.wav"),
    "cristal": ("Cristal", "cristal.wav"),
    "ninguno": ("Sin sonido", None),
}
SONIDO_PREDETERMINADO = "exitosocha"
#: El que suena si falta el archivo del elegido. Siempre esta en el repo.
SONIDO_DE_RESPALDO = "campanita"
VOLUMEN_PREDETERMINADO = 100
#: Copias con el volumen ya aplicado (ver `_con_volumen`).
CARPETA_DE_COPIAS = Path(tempfile.gettempdir()) / "auto_he_llegado_sonidos"


def normalizar_volumen(volumen) -> int:
    """Un entero de 0 a 100; cualquier cosa rara, el predeterminado."""

    try:
        return max(0, min(100, int(round(float(volumen)))))
    except (TypeError, ValueError):
        return VOLUMEN_PREDETERMINADO


def _con_volumen(archivo: Path, volumen: int) -> Path:
    """El WAV con el volumen aplicado, o el original si no hace falta.

    `winsound` no tiene volumen: reproduce el archivo tal cual. Asi que se
    escribe una copia con las muestras escaladas, una vez por archivo y
    volumen, y se reutiliza. Solo PCM de 16 bits -todos los nuestros-; con
    otro formato suena el original antes que no sonar.
    """

    if volumen >= 100:
        return archivo
    marca = int(archivo.stat().st_mtime)
    copia = CARPETA_DE_COPIAS / f"{archivo.stem}_{marca}_{volumen}.wav"
    if copia.is_file():
        return copia
    with wave.open(str(archivo), "rb") as origen:
        if origen.getsampwidth() != 2:
            return archivo
        parametros = origen.getparams()
        muestras = array.array("h", origen.readframes(origen.getnframes()))
    if sys.byteorder == "big":
        muestras.byteswap()
    # Curva cuadratica: el oido no es lineal, y al 50% lineal casi no se
    # nota la diferencia con el 100%.
    factor = (volumen / 100.0) ** 2
    escaladas = array.array("h", (int(m * factor) for m in muestras))
    if sys.byteorder == "big":
        escaladas.byteswap()
    CARPETA_DE_COPIAS.mkdir(parents=True, exist_ok=True)
    temporal = copia.with_suffix(".tmp")
    with wave.open(str(temporal), "wb") as destino:
        destino.setparams(parametros)
        destino.writeframes(escaladas.tobytes())
    temporal.replace(copia)
    return copia


def normalizar_sonido(clave: str | None) -> str:
    """Una clave conocida; cualquier otra cosa, el predeterminado."""

    clave = str(clave or "").strip().lower()
    return clave if clave in OPCIONES_DE_SONIDO else SONIDO_PREDETERMINADO


def nombres_de_sonido() -> list[str]:
    return [nombre for nombre, _archivo in OPCIONES_DE_SONIDO.values()]


def nombre_de_sonido(clave: str | None) -> str:
    return OPCIONES_DE_SONIDO[normalizar_sonido(clave)][0]


def clave_de_sonido(nombre: str | None) -> str:
    """De lo que muestra Ajustes a lo que se guarda."""

    for clave, (etiqueta, _archivo) in OPCIONES_DE_SONIDO.items():
        if etiqueta == nombre:
            return clave
    return normalizar_sonido(nombre)


def sonido_de_exito(clave: str | None = None) -> Path | None:
    """El archivo que va a sonar, o None si es "Sin sonido" o no hay ninguno."""

    clave = normalizar_sonido(clave)
    if OPCIONES_DE_SONIDO[clave][1] is None:
        return None
    for candidata in (clave, SONIDO_DE_RESPALDO):
        ruta = CARPETA_DE_SONIDOS / str(OPCIONES_DE_SONIDO[candidata][1])
        if ruta.is_file():
            return ruta
    return None


def sonar_exito(clave: str | None = None, volumen: int = VOLUMEN_PREDETERMINADO) -> None:
    """Suena una vez, sin esperar a que termine. `volumen` de 0 a 100."""

    clave = normalizar_sonido(clave)
    volumen = normalizar_volumen(volumen)
    if OPCIONES_DE_SONIDO[clave][1] is None or volumen == 0:
        return
    archivo = sonido_de_exito(clave)
    try:
        if sys.platform == "win32":
            import winsound

            if archivo is not None:
                winsound.PlaySound(
                    str(_con_volumen(archivo, volumen)),
                    winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
                )
            else:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
        elif sys.platform == "darwin" and archivo is not None:
            subprocess.Popen(  # noqa: S603 - ruta nuestra, sin shell
                ["/usr/bin/afplay", "-v", f"{(volumen / 100.0) ** 2:.2f}", str(archivo)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception:  # noqa: BLE001 - un aviso que no suena no es un error
        _LOGGER.debug("No se pudo reproducir el sonido de exito.", exc_info=True)
