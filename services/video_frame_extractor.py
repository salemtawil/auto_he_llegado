"""Saca de un video las fotos que de verdad sirven para el pool.

El orden de prioridad importa y no es obvio: **primero la cara, despues la
calidad**. Una foto sin cara no sirve NUNCA -el proceso la usa como selfie-,
mientras que una foto un poco blanda pero con la cara clara se usa
perfectamente. Por eso la cara es la condicion para entrar, y la nitidez y la
luz solo deciden cuales de las que tienen cara son las mejores.

Antes era al reves: se filtraba por nitidez y brillo, asi que un fotograma
del techo, nitido y bien iluminado, pasaba; y uno algo movido con la cara
perfecta se tiraba.

Dos reglas que no se pueden romper, porque el video es la prueba de trabajo
semanal del agente:

* Nunca devolver cero fotos por ser exigentes. Si ninguna tiene cara, se
  devuelven las mejores por calidad marcadas con `has_face=False`, y que
  decida quien revise. Dejar al agente sin lote por un filtro nuestro seria
  cobrarle a el nuestra exigencia.
* Si los clasificadores de cara no estan disponibles en esta instalacion, se
  trabaja como antes en vez de fallar.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import statistics
import tempfile

from dataclasses import dataclass
from pathlib import Path

from config.paths import BUNDLE_ROOT


@dataclass(frozen=True)
class ExtractedFrame:
    path: Path
    frame_index: int
    timestamp_seconds: float
    blur_score: float
    brightness_score: float
    # Ancho de la cara mas grande dividido por el ancho del fotograma. 0 si no
    # se vio ninguna.
    face_score: float = 0.0
    has_face: bool = False
    # Cuanto parpadea (0 abiertos, 1 cerrados), el MENOS cerrado de los dos
    # ojos: un guino no cuenta. None si no se pudo medir (sin MediaPipe, sin
    # modelo o sin cara que el detector de puntos reconozca).
    ojos_cerrados: float | None = None


@dataclass(frozen=True)
class _Medicion:
    """Lo que se sabe de un fotograma ANTES de decidir si se guarda."""

    frame_index: int
    timestamp_seconds: float
    blur_score: float
    brightness_score: float
    face_score: float


class VideoFrameExtractor:
    # Una cara mas pequena que esto es alguien de fondo, no el agente.
    MIN_FACE_RATIO = 0.07
    # Para buscar caras no hace falta la resolucion entera: a 480 px de ancho
    # se detecta igual y cuesta una fraccion.
    ANCHO_DE_ANALISIS = 480
    #: Cada cuantos fotogramas se busca la cara de verdad. Detectarla es el
    #: 75% del tiempo de procesar un video, y una cara no aparece y desaparece
    #: entre dos fotogramas seguidos: a 30 fps esto son seis comprobaciones
    #: por segundo, de sobra para notar que alguien se giro. Los fotogramas de
    #: en medio heredan la ultima medida.
    DETECTAR_CARA_CADA = 5
    #: Tamano de cara con el que se busca en la primera pasada.
    #:
    #: El umbral hace dos trabajos: decide que fotogramas cuentan, y le dice
    #: al detector lo pequena que puede ser una cara. Lo segundo se paga caro
    #: -con un 7% se rastrean tamanos diminutos buscando caras que el filtro
    #: iba a tirar igual-, pero subirlo sin mas seria cambiar lo primero, y
    #: eso no se puede decidir con un solo video de muestra.
    #:
    #: Asi que no se cambia el umbral: se busca rapido primero y, si no
    #: aparece ni una cara, se vuelve a mirar con el umbral de verdad. En un
    #: selfie normal -la cara ocupa del 60% para arriba- gana la primera
    #: pasada. En un video grabado de lejos la segunda lo arregla, y lo unico
    #: que cuesta es tiempo en el video raro, no fotos en todos los demas.
    UMBRAL_DE_BUSQUEDA_RAPIDA = 0.20
    #: Un fotograma con menos nitidez que esta fraccion de la mediana de SU
    #: video se considera movido. Ver `_sin_movidas`.
    FRACCION_MINIMA_DE_NITIDEZ = 0.5

    _CASCADAS = ("haarcascade_frontalface_alt2.xml", "haarcascade_profileface.xml")

    #: Modelo de puntos de la cara de MediaPipe (Apache 2.0), de
    #: https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task
    MODELO_DE_OJOS = BUNDLE_ROOT / "assets" / "models" / "face_landmarker.task"
    #: Para medir los ojos sobra con este ancho, y a resolucion completa
    #: tarda el triple.
    ANCHO_PARA_OJOS = 720

    def __init__(self) -> None:
        self._detectores = None
        self.version_opencv = ""
        # None: aun no se intento. False: no hay forma (se salta el filtro).
        self._detector_de_ojos = None

    @property
    def detector_de_caras_disponible(self) -> bool:
        """False si se intento cargar el detector de caras y no hubo forma.

        Sin detector ninguna foto tiene cara, y TODAS acaban en revision. Pasa
        con OpenCV 5, que dejo de traer los clasificadores: quien sube el
        video tiene que enterarse, no descubrirlo despues.
        """

        return self._detectores is None or bool(self._detectores)

    def extract(
        self,
        video_path: str | Path,
        output_dir: str | Path,
        *,
        interval_seconds: float,
        max_frames: int,
        jpeg_quality: int,
        min_blur_score: float = 30.0,
        min_brightness: float = 35.0,
        max_brightness: float = 230.0,
        min_face_ratio: float | None = None,
        tamano_de_huella: int = 0,
    ) -> list[ExtractedFrame]:
        try:
            import cv2
        except Exception as exc:
            raise RuntimeError(
                "OpenCV no esta instalado. Instala opencv-python-headless para procesar videos."
            ) from exc

        source = Path(video_path)
        if not source.is_file():
            raise FileNotFoundError(f"Video no encontrado: {source}")
        destination = Path(output_dir)
        destination.mkdir(parents=True, exist_ok=True)
        umbral_cara = self.MIN_FACE_RATIO if min_face_ratio is None else float(min_face_ratio)

        capture = cv2.VideoCapture(str(source))
        if not capture.isOpened():
            raise ValueError(f"No se pudo abrir el video: {source.name}")

        try:
            umbral_rapido = max(umbral_cara, self.UMBRAL_DE_BUSQUEDA_RAPIDA)
            mediciones = self._medir(
                cv2,
                capture,
                interval_seconds=interval_seconds,
                max_frames=max_frames,
                tamano_de_huella=tamano_de_huella,
                umbral_cara=umbral_rapido,
            )
            if umbral_rapido > umbral_cara and not any(
                medicion.face_score >= umbral_cara for medicion in mediciones
            ):
                # Ni una cara con la busqueda rapida. Puede ser un video sin
                # caras, o uno grabado de lejos: mirar otra vez con el umbral
                # de verdad es lo que distingue una cosa de la otra.
                capture.release()
                capture = cv2.VideoCapture(str(source))
                if not capture.isOpened():
                    raise ValueError(f"No se pudo abrir el video: {source.name}")
                mediciones = self._medir(
                    cv2,
                    capture,
                    interval_seconds=interval_seconds,
                    max_frames=max_frames,
                    tamano_de_huella=tamano_de_huella,
                    umbral_cara=umbral_cara,
                )
            elegidas = self._elegir(
                mediciones,
                max_frames=max_frames,
                umbral_cara=umbral_cara,
                min_blur_score=min_blur_score,
                min_brightness=min_brightness,
                max_brightness=max_brightness,
            )
            return self._guardar(
                cv2,
                capture,
                elegidas,
                destination=destination,
                jpeg_quality=jpeg_quality,
                umbral_cara=umbral_cara,
            )
        finally:
            capture.release()
            self._cerrar_detector_de_ojos()

    # -- paso 1: mirar sin escribir -------------------------------------

    def _medir(
        self,
        cv2,
        capture,
        *,
        interval_seconds: float,
        max_frames: int,
        tamano_de_huella: int = 0,
        umbral_cara: float = 0.0,
    ) -> list[_Medicion]:
        """Recorre el video midiendo. NO escribe ningun JPG todavia.

        Antes se escribia cada fotograma al disco y se borraba si no pasaba el
        filtro. Con la cara como condicion eso serian decenas de escrituras y
        borrados por video para nada.
        """

        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
        if fps <= 0:
            fps = 30.0
        intervalo = float(interval_seconds)
        paso = 1 if intervalo <= 0 else max(int(round(fps * intervalo)), 1)
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        # Cuantos fotogramas se MIRAN como mucho. Sin tope, un video largo con
        # un intervalo pequeno tardaria una eternidad.
        tope_de_muestras = max(int(max_frames), 1) * 8

        mediciones: list[_Medicion] = []
        vistos: set[str] = set()
        # El filtro de repetidos ya NO depende del intervalo. Estaban atados
        # -`filtrar_repetidos = intervalo > 0`- y eso convertia "mirar todos
        # los fotogramas" en "mirar todos Y quedarselos todos", de donde
        # salian miles de fotos casi identicas. Son dos decisiones distintas:
        # cada cuanto se mira, y si se guardan dos fotogramas iguales. Con
        # esto, mirar mas de cerca ya no castiga a quien revisa.
        indice = 0
        medidos = 0
        ultima_cara = 0.0
        while total <= 0 or indice < total:
            if len(mediciones) >= tope_de_muestras:
                break
            # Saltar cuesta: pedirle al decodificador que se coloque en un
            # fotograma concreto lo obliga a rebobinar al keyframe anterior y
            # volver a decodificar hasta ahi. Cuando se miran todos -que es lo
            # normal ahora- no hay nada que saltar, asi que se lee seguido.
            if paso > 1:
                capture.set(cv2.CAP_PROP_POS_FRAMES, indice)
            ok, frame = capture.read()
            if not ok:
                break
            huella = self._simple_frame_hash(
                cv2, frame, tamano_de_huella=tamano_de_huella
            )
            if huella in vistos:
                indice += paso
                continue
            vistos.add(huella)
            gris = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if medidos % max(int(self.DETECTAR_CARA_CADA), 1) == 0:
                ultima_cara = self._ratio_de_cara(cv2, gris, umbral_cara)
            medidos += 1
            mediciones.append(
                _Medicion(
                    frame_index=indice,
                    timestamp_seconds=round(float(indice / fps), 2),
                    blur_score=round(float(cv2.Laplacian(gris, cv2.CV_64F).var()), 2),
                    brightness_score=round(float(gris.mean()), 2),
                    face_score=round(ultima_cara, 4),
                )
            )
            indice += paso
        return mediciones

    # -- paso 2: decidir ------------------------------------------------

    def _elegir(
        self,
        mediciones: list[_Medicion],
        *,
        max_frames: int,
        umbral_cara: float,
        min_blur_score: float,
        min_brightness: float,
        max_brightness: float,
    ) -> list[_Medicion]:
        if not mediciones:
            raise ValueError("No se generaron fotos utiles desde el video.")

        # LA CONDICION: que haya cara. Si ninguna la tiene, no se devuelve
        # vacio: se sigue con todas y quien revise decidira.
        con_cara = [m for m in mediciones if m.face_score >= umbral_cara]
        candidatas = con_cara or mediciones

        # La calidad solo descarta lo irrecuperable, y solo si queda algo.
        utiles = [
            m
            for m in candidatas
            if m.blur_score >= min_blur_score
            and min_brightness <= m.brightness_score <= max_brightness
        ]
        if utiles:
            candidatas = utiles

        candidatas = self._sin_movidas(candidatas)
        return self._repartir(candidatas, max_frames=max_frames)

    def _sin_movidas(self, candidatas: list[_Medicion]) -> list[_Medicion]:
        """Tira los fotogramas movidos comparandolos con SU video.

        La nitidez (varianza del Laplaciano) no es comparable entre videos:
        depende de la resolucion y de lo que haya detras. Medido en videos
        reales: en uno, el fotograma MENOS nitido (57) se ve perfecto; en
        otro, 57 estaria entre los mejores y los movidos de verdad dan 14.
        Un umbral fijo o no tira nada o tira videos enteros. Contra la mediana
        del propio video, el movido queda en ~0,35x y el peor aceptable en
        ~0,7x.
        """

        if not candidatas:
            return candidatas
        mediana = statistics.median(m.blur_score for m in candidatas)
        if mediana <= 0:
            return candidatas
        umbral = mediana * self.FRACCION_MINIMA_DE_NITIDEZ
        nitidas = [m for m in candidatas if m.blur_score >= umbral]
        return nitidas or candidatas

    @staticmethod
    def _repartir(candidatas: list[_Medicion], *, max_frames: int) -> list[_Medicion]:
        """Las `max_frames` fotos, repartidas por todo el video.

        Antes se ordenaba por tamano de cara y la nitidez solo desempataba.
        Como el tamano de cara casi nunca empata, la nitidez no decidia nada,
        y las elegidas se amontonaban donde el agente se acerco a la camara
        (en un video de 41 s, cinco segundos seguidos sin ni una foto). Ahora
        el video se parte en tramos iguales y de cada tramo sale el fotograma
        mas nitido. Salen en orden del video, que es como tiene sentido
        revisarlas.
        """

        ordenadas = sorted(candidatas, key=lambda m: m.frame_index)
        tope = max(int(max_frames), 1)
        total = len(ordenadas)
        if total <= tope:
            return ordenadas
        elegidas = []
        for tramo in range(tope):
            inicio = tramo * total // tope
            fin = (tramo + 1) * total // tope
            elegidas.append(max(ordenadas[inicio:fin], key=lambda m: m.blur_score))
        return elegidas

    # -- paso 3: escribir solo las elegidas ------------------------------

    def _guardar(
        self,
        cv2,
        capture,
        elegidas: list[_Medicion],
        *,
        destination: Path,
        jpeg_quality: int,
        umbral_cara: float,
    ) -> list[ExtractedFrame]:
        guardadas: list[ExtractedFrame] = []
        for medicion in elegidas:
            capture.set(cv2.CAP_PROP_POS_FRAMES, medicion.frame_index)
            ok, frame = capture.read()
            if not ok:
                continue
            path = destination / f"frame_{medicion.frame_index:08d}.jpg"
            # `cv2.imwrite` devuelve False sin error si la ruta tiene tildes
            # (Windows): se codifica en memoria y escribe Python.
            ok, encoded = cv2.imencode(
                ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)]
            )
            if not ok:
                continue
            path.write_bytes(encoded.tobytes())
            ojos_cerrados = self._ojos_cerrados(cv2, frame)
            guardadas.append(
                ExtractedFrame(
                    path=path,
                    frame_index=medicion.frame_index,
                    timestamp_seconds=medicion.timestamp_seconds,
                    blur_score=medicion.blur_score,
                    brightness_score=medicion.brightness_score,
                    face_score=medicion.face_score,
                    has_face=medicion.face_score >= umbral_cara,
                    ojos_cerrados=ojos_cerrados,
                )
            )
        if not guardadas:
            raise ValueError("No se generaron fotos utiles desde el video.")
        return guardadas

    # -- la cara ---------------------------------------------------------

    def _ratio_de_cara(self, cv2, gris, umbral: float = 0.0) -> float:
        """Ancho de la cara mas grande / ancho del fotograma. 0 si no hay.

        Se prueba de frente y, si no, de perfil en los dos sentidos: el
        clasificador de perfil solo mira hacia un lado, asi que la imagen
        espejada es la unica forma de ver el otro.

        `umbral` es el tamano minimo que luego se va a exigir. Decirselo al
        clasificador le ahorra recorrer las escalas pequenas buscando caras
        que de todas formas se iban a descartar, y eso era el 78% del tiempo
        de procesar un video. No cambia el resultado: lo que se poda es justo
        lo que `_elegir` tiraba despues.
        """

        detectores = self._cargar_detectores(cv2)
        if not detectores:
            return 0.0
        alto, ancho = gris.shape[:2]
        if ancho <= 0:
            return 0.0
        escala = min(1.0, self.ANCHO_DE_ANALISIS / float(ancho))
        pequeno = (
            cv2.resize(gris, (int(ancho * escala), max(int(alto * escala), 1)))
            if escala < 1.0
            else gris
        )
        try:
            pequeno = cv2.equalizeHist(pequeno)
        except Exception:  # noqa: BLE001 - si no se puede igualar, se busca igual
            pass
        ancho_analisis = float(pequeno.shape[1]) or 1.0
        # Con un margen por debajo del umbral: un clasificador no mide al
        # pixel, y no vale la pena perder una cara que esta justo en el
        # limite por apurar la poda.
        minimo = max(int(ancho_analisis * max(float(umbral), 0.0) * 0.9), 24)

        frontal, perfil = detectores
        intentos = [(frontal, pequeno)]
        if perfil is not None:
            intentos.append((perfil, pequeno))
            intentos.append((perfil, cv2.flip(pequeno, 1)))
        for clasificador, imagen in intentos:
            try:
                caras = clasificador.detectMultiScale(
                    imagen, scaleFactor=1.1, minNeighbors=5, minSize=(minimo, minimo)
                )
            except Exception:  # noqa: BLE001 - un clasificador roto no tumba el video
                continue
            if len(caras):
                return max(float(w) for (_x, _y, w, _h) in caras) / ancho_analisis
        return 0.0

    # -- los ojos --------------------------------------------------------

    @property
    def detector_de_ojos_disponible(self) -> bool:
        """False si se intento cargar MediaPipe o su modelo y no hubo forma."""

        return self._detector_de_ojos is not False

    def _cargar_detector_de_ojos(self):
        """El detector de puntos de MediaPipe, una vez. False si no esta.

        Es opcional: sin el, el filtro de ojos cerrados no corre y todo lo
        demas sigue igual. Nunca tumba un video.
        """

        if self._detector_de_ojos is not None:
            return self._detector_de_ojos
        self._detector_de_ojos = False
        try:
            if not Path(self.MODELO_DE_OJOS).is_file():
                return False
            from mediapipe.tasks.python import BaseOptions, vision

            opciones = vision.FaceLandmarkerOptions(
                # En memoria: MediaPipe no abre rutas con tildes en Windows.
                base_options=BaseOptions(model_asset_buffer=Path(self.MODELO_DE_OJOS).read_bytes()),
                output_face_blendshapes=True,
                num_faces=1,
            )
            self._detector_de_ojos = vision.FaceLandmarker.create_from_options(opciones)
        except Exception:  # noqa: BLE001 - opcional: sin el se trabaja como antes
            self._detector_de_ojos = False
        return self._detector_de_ojos

    def _cerrar_detector_de_ojos(self) -> None:
        """Cierra el detector AHORA, en este hilo. Al acabar cada video.

        No se puede dejar al recolector de basura: el `__del__` de MediaPipe
        cierra mandando trabajo a un hilo y esperandolo, y si el recolector
        salta justo dentro de un `ThreadPoolExecutor.submit` -la subida de
        fotos usa uno- los dos se esperan para siempre. Paso en la suite: la
        subida de un video se quedo colgada. Cerrado aqui, `__del__` ya no
        tiene nada que hacer. Cargarlo de nuevo en el proximo video cuesta
        una fraccion de segundo.
        """

        detector = self._detector_de_ojos
        if not detector:
            return
        self._detector_de_ojos = None
        try:
            detector.close()
        except Exception:  # noqa: BLE001 - cerrar no debe tumbar el video
            pass

    def _ojos_cerrados(self, cv2, frame) -> float | None:
        """Puntuacion de parpadeo del ojo MENOS cerrado. None si no se mide."""

        detector = self._cargar_detector_de_ojos()
        if not detector:
            return None
        try:
            import mediapipe as mp

            alto, ancho = frame.shape[:2]
            if ancho > self.ANCHO_PARA_OJOS:
                escala = self.ANCHO_PARA_OJOS / float(ancho)
                frame = cv2.resize(frame, (self.ANCHO_PARA_OJOS, max(int(alto * escala), 1)))
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            resultado = detector.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
            if not resultado.face_blendshapes:
                return None
            puntos = {c.category_name: c.score for c in resultado.face_blendshapes[0]}
            return round(
                float(min(puntos["eyeBlinkLeft"], puntos["eyeBlinkRight"])), 3
            )
        except Exception:  # noqa: BLE001 - una foto que no se mide no tumba el video
            return None

    def _cargar_detectores(self, cv2):
        """Los clasificadores, una vez. Lista vacia si no estan disponibles.

        OpenCV 5 dejo de incluirlos. `requirements.txt` fija <5.0 justo por
        esto, pero si alguna instalacion se sale de ahi se trabaja como antes
        -por calidad- en vez de fallar.
        """

        if self._detectores is not None:
            return self._detectores
        self._detectores = []
        self.version_opencv = str(getattr(cv2, "__version__", "") or "")
        try:
            base = cv2.data.haarcascades
            cargados = []
            for nombre in self._CASCADAS:
                clasificador = _cargar_cascada(cv2, base + nombre)
                cargados.append(None if clasificador.empty() else clasificador)
            if cargados and cargados[0] is not None:
                self._detectores = cargados
        except Exception:  # noqa: BLE001
            self._detectores = []
        return self._detectores

    @staticmethod
    def _simple_frame_hash(cv2, frame, *, tamano_de_huella: int = 0) -> str:
        """La huella con la que se decide si dos fotogramas son el mismo.

        Con `tamano_de_huella` en 0 -lo normal- se compara el fotograma ENTERO:
        solo caen los identicos de verdad, que los hay y tirarlos es ganancia
        pura.

        Con un numero se usa una huella perceptual de NxN, que agrupa los
        PARECIDOS. Eso era lo que habia antes, fijo en 12x12, y es un techo
        durisimo: una persona quieta se reduce a unas quince fotos por mucho
        que se mire. Para un pool de selfies ese criterio esta mal planteado
        -dos fotos casi iguales de la misma cara son dos selfies validas, y
        cada una se gasta una sola vez-, pero se deja a mano por si algun dia
        hay que apretar el grifo.
        """

        if tamano_de_huella and tamano_de_huella > 0:
            small = cv2.resize(frame, (tamano_de_huella, tamano_de_huella))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            average = float(gray.mean())
            return "".join("1" if value > average else "0" for row in gray for value in row)
        return hashlib.blake2b(frame.tobytes(), digest_size=16).hexdigest()


# -- rutas con tildes --------------------------------------------------------


def _cargar_cascada(cv2, ruta: str):
    """`cv2.CascadeClassifier` que tambien funciona con tildes en la ruta.

    En Windows OpenCV no abre rutas no ASCII (un usuario "José") y devuelve un
    clasificador vacio. Se carga desde una copia temporal en una ruta ASCII; el
    XML queda en memoria, asi que la copia se borra enseguida.
    """

    if ruta.isascii() or not Path(ruta).is_file():
        return cv2.CascadeClassifier(ruta)
    bases = (tempfile.gettempdir(), os.environ.get("ProgramData"), os.environ.get("PUBLIC"))
    for base in bases:
        if not base or not base.isascii():
            continue
        try:
            with tempfile.TemporaryDirectory(dir=base, prefix="ahl_cascada_") as carpeta:
                copia = shutil.copyfile(ruta, os.path.join(carpeta, "cascada.xml"))
                return cv2.CascadeClassifier(str(copia))
        except OSError:
            continue
    return cv2.CascadeClassifier(_nombre_corto(ruta))


def _nombre_corto(ruta: str) -> str:
    """El nombre 8.3 de Windows, que es ASCII. Si no lo hay, la ruta tal cual."""

    try:
        import ctypes

        buffer = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(ruta, buffer, len(buffer)):
            return buffer.value
    except Exception:  # noqa: BLE001 - fuera de Windows no existe
        pass
    return ruta


# -- apta o dudosa ---------------------------------------------------------
#
# Lo que pasa todos los filtros entra solo a la reserva; lo demas va a
# revision humana. Ninguna foto se tira aqui: el extractor ya descarto lo
# que no servia, y lo que queda en duda lo decide una persona.

#: Una cara que ocupa menos que esto del ancho es dudosa: puede ser alguien
#: de fondo o un video grabado de lejos. En un selfie normal pasa del 60%.
CARA_CLARA = 0.20
NITIDEZ_MINIMA = 30.0
BRILLO_MINIMO = 35.0
BRILLO_MAXIMO = 230.0
#: Parpadeo (MediaPipe) a partir del cual los ojos se dan por cerrados.
#: Medido en videos reales: los ojos cerrados dan 0.37-0.62 y los abiertos
#: no pasan de 0.33, ni en alguien de ojos rasgados.
OJOS_CERRADOS = 0.35


@dataclass(frozen=True)
class Clasificacion:
    aptas: list[ExtractedFrame]
    dudosas: list[ExtractedFrame]
    #: Por que cada dudosa no paso, por nombre de archivo. Para el registro.
    motivos: dict[str, str]


def motivo_de_duda(frame: ExtractedFrame, *, nitidez_del_video: float) -> str | None:
    """None si la foto es apta; si no, el primer filtro que no paso."""

    if not frame.has_face or frame.face_score <= 0:
        return "sin_cara"
    if frame.face_score < CARA_CLARA:
        return "cara_pequena"
    if frame.ojos_cerrados is not None and frame.ojos_cerrados >= OJOS_CERRADOS:
        return "ojos_cerrados"
    if frame.blur_score < NITIDEZ_MINIMA:
        return "borrosa"
    if not BRILLO_MINIMO <= frame.brightness_score <= BRILLO_MAXIMO:
        return "luz"
    # Movida respecto a SU video: misma regla que `_sin_movidas`. El
    # extractor ya las quita, salvo cuando quitarlas lo dejaba sin nada.
    if nitidez_del_video > 0 and frame.blur_score < (
        nitidez_del_video * VideoFrameExtractor.FRACCION_MINIMA_DE_NITIDEZ
    ):
        return "movida"
    return None


def clasificar_fotogramas(frames: list[ExtractedFrame]) -> Clasificacion:
    """Separa las fotos de un video en aptas (a la reserva) y dudosas (a revision)."""

    if not frames:
        return Clasificacion(aptas=[], dudosas=[], motivos={})
    mediana = statistics.median(frame.blur_score for frame in frames)
    aptas: list[ExtractedFrame] = []
    dudosas: list[ExtractedFrame] = []
    motivos: dict[str, str] = {}
    for frame in frames:
        motivo = motivo_de_duda(frame, nitidez_del_video=mediana)
        if motivo is None:
            aptas.append(frame)
        else:
            dudosas.append(frame)
            motivos[frame.path.name] = motivo
    return Clasificacion(aptas=aptas, dudosas=dudosas, motivos=motivos)
