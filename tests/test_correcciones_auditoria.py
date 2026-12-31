"""Regresiones de la auditoria: borrados sin permiso, cortes a medias y sql/025.

Los dobles devuelven lo que devuelve el servicio real: `[]` al borrar sin
permiso (RLS), 23514 cuando el CHECK no admite 'failed'.
"""

from __future__ import annotations

import base64
import json
import shutil
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.enums import PhotoStatus
from core.exceptions import ConfigurationError, RepositoryError
from services.access_service import AccessService
from services.auth_context import AuthSession, set_current_session
from services.local_config_service import LocalConfigService
from services.photo_cleanup_service import PhotoCleanupService
from services.photo_review_service import PhotoReviewService
from services.process_photo_service import ProcessPhotoService
from services.uploader_service import UploaderService
from services.user_access_admin_service import UserAccessAdminService
from services.video_contribution_service import VideoContributionService
from storage.supabase_client import SupabaseClientProvider
from tests import test_photo_cleanup_service as limpieza
from tests import test_photo_review_service as revision
from tests import test_uploader_service as subida

ADMIN = AuthSession(user_id="admin-1", email="a@example.com", access_token="a", refresh_token="r")


# -- aprobar por tandas y sin duplicar ---------------------------------------


def _revision_service(tmp_path, provider, repository=None) -> PhotoReviewService:
    return PhotoReviewService(
        client_provider=provider,
        photos_repository=repository or revision.StubPhotosRepository(),
        pool_policy_service=subida.StubPoolPolicyService(),
        settings=revision.build_settings(tmp_path),
    )


def test_un_corte_a_mitad_de_tanda_registra_lo_ya_movido(tmp_path, monkeypatch) -> None:
    class Provider(revision.StubClientProvider):
        def move_file(self, **kwargs):
            if len(self.moves) == 27:
                raise RuntimeError("corte de red")
            super().move_file(**kwargs)

    provider = Provider()
    repository = revision.StubPhotosRepository()
    service = _revision_service(tmp_path, provider, repository)
    candidatas = [revision.make_candidate(f"c{i}") for i in range(60)]
    monkeypatch.setattr(service, "_get_candidates_by_ids", lambda _ids: candidatas)
    monkeypatch.setattr(service, "_refresh_many_batch_counts", lambda _ids: None)

    with pytest.raises(RuntimeError, match="corte de red"):
        service.approve_candidates([c.id for c in candidatas], reviewer=ADMIN)

    assert [len(tanda) for tanda in repository.bulk_created] == [25, 2]
    assert len(provider.updates) == 27


def test_si_no_se_registran_las_aprobadas_los_archivos_vuelven_a_su_sitio(tmp_path, monkeypatch) -> None:
    class SinInsert(revision.StubPhotosRepository):
        def bulk_create(self, photos):
            raise RuntimeError("insert rechazado")

    provider = revision.StubClientProvider()
    service = _revision_service(tmp_path, provider, SinInsert())
    candidatas = [revision.make_candidate(f"c{i}") for i in range(2)]
    monkeypatch.setattr(service, "_get_candidates_by_ids", lambda _ids: candidatas)
    monkeypatch.setattr(service, "_refresh_many_batch_counts", lambda _ids: None)

    with pytest.raises(RuntimeError, match="insert rechazado"):
        service.approve_candidates([c.id for c in candidatas], reviewer=ADMIN)

    # Dos idas y dos vueltas; ninguna candidata marcada.
    assert len(provider.moves) == 4
    assert provider.updates == []


@pytest.mark.parametrize("estado_al_releer", ["approved", "rejected"])
def test_aprobar_dos_veces_no_duplica_la_foto(tmp_path, monkeypatch, estado_al_releer) -> None:
    class Provider(revision.StubClientProvider):
        def download_binary(self, **_kwargs):
            return b"jpg"

        def upload_binary(self, **_kwargs):
            raise AssertionError("no debe copiar si ya no esta pendiente")

    service = _revision_service(tmp_path, Provider())
    lecturas = [revision.make_candidate("c1")]
    lecturas.append(replace(lecturas[0], status=estado_al_releer))
    monkeypatch.setattr(service, "get_candidate", lambda _id: lecturas.pop(0))

    with pytest.raises(RuntimeError, match="ya no esta pendiente"):
        service.approve_candidate("c1", reviewer=ADMIN)


# -- 'failed' y el CHECK sin aplicar ------------------------------------------


@pytest.mark.parametrize("con_sql_025", [True, False])
def test_marcar_fallo_tecnico_con_y_sin_sql_025(tmp_path, con_sql_025) -> None:
    class Provider(revision.StubClientProvider):
        def execute(self, query):
            if query.payload["status"] == "failed" and not con_sql_025:
                raise RepositoryError(
                    "Supabase operation failed: {'code': '23514', 'message': "
                    "'violates check constraint'}"
                )
            self.updates.append(query)
            return []

    provider = Provider()
    _revision_service(tmp_path, provider).mark_batch_failed("lote", "Drive caido")

    assert [u.payload["status"] for u in provider.updates] == ["failed" if con_sql_025 else "rejected"]


def _lote(estado: str, hace: timedelta, lote_id: str = "x") -> dict:
    return {
        "id": lote_id,
        "user_id": "u",
        "status": estado,
        "created_at": (datetime.now(timezone.utc) - hace).isoformat(),
    }


def test_un_fallo_tecnico_no_tapa_un_video_vigente() -> None:
    vigente = _lote("accepted", timedelta(days=1), "bueno")
    filas = [_lote("failed", timedelta(minutes=5)), _lote("processing", timedelta(hours=4)), vigente]

    assert AccessService.batch_that_counts(filas)["id"] == "bueno"
    assert AccessService.batch_that_counts([_lote("rejected", timedelta()), vigente])["status"] == "rejected"
    assert AccessService.batch_that_counts([_lote("processing", timedelta(hours=1)), vigente])["status"] == "processing"
    assert AccessService.batch_that_counts(filas[:2]) is None


def test_el_panel_muestra_falló_la_subida_solo_si_nada_cuenta() -> None:
    fallido = _lote("failed", timedelta(minutes=5), "malo")
    elegida = UserAccessAdminService._row_to_show([fallido, _lote("accepted", timedelta(days=1), "bueno")])

    assert elegida["id"] == "bueno"
    solo = UserAccessAdminService._weekly_video_from_row(UserAccessAdminService._row_to_show([fallido]))
    assert solo.status == "Falló la subida"


# -- borrar sin permiso --------------------------------------------------------


def test_el_proveedor_devuelve_lo_realmente_borrado() -> None:
    class Bucket:
        def remove(self, paths):
            return [{"name": paths[0]}] if len(paths) > 1 else []

    proveedor = SupabaseClientProvider(SimpleNamespace())
    proveedor._client = SimpleNamespace(storage=SimpleNamespace(from_=lambda _b: Bucket()))
    set_current_session(None)

    assert proveedor.remove_file(bucket_name="b", storage_path="available/a.jpg") == []
    assert proveedor.remove_files(bucket_name="b", storage_paths=["a.jpg", "b.jpg"]) == ["a.jpg"]


class _SinPermiso(limpieza.StubClientProvider):
    def remove_file(self, **kwargs):
        super().remove_file(**kwargs)
        return []

    def remove_files(self, **kwargs):
        super().remove_files(**kwargs)
        return []

    def download_binary(self, **_kwargs):
        return b"sigue ahi"


def _consumida() -> object:
    return limpieza.make_photo_record(
        photo_id="550e8400-e29b-41d4-a716-446655440000",
        status=PhotoStatus.CONSUMED,
        consumed_at=datetime.now(timezone.utc),
    )


def test_limpiar_sin_permiso_no_marca_nada_como_borrado(tmp_path) -> None:
    repositorio = limpieza.StubPhotosRepository(
        consumed_records=[_consumida()], reconcile_records=[_consumida()]
    )
    service = PhotoCleanupService(
        photos_repository=repositorio,
        client_provider=_SinPermiso(),
        settings=limpieza.build_settings(tmp_path),
    )

    limpiadas = service.cleanup_consumed_photos(limit=1)
    reconciliadas = service.reconcile_db_error_after_storage_delete(limit=1)

    assert (limpiadas.deleted_count, limpiadas.error_count) == (0, 1)
    assert reconciliadas.reconciled_count == 0
    assert repositorio.mark_storage_cleaned_many_calls == []
    assert repositorio.mark_storage_cleaned_calls == []
    assert repositorio.mark_cleanup_error_calls


def test_limpiar_una_foto_que_ya_no_estaba_la_cierra(tmp_path) -> None:
    class YaNoEsta(_SinPermiso):
        def download_binary(self, **_kwargs):
            raise RuntimeError("Object not found")

    repositorio = limpieza.StubPhotosRepository(consumed_records=[_consumida()])
    service = PhotoCleanupService(
        photos_repository=repositorio,
        client_provider=YaNoEsta(),
        settings=limpieza.build_settings(tmp_path),
    )

    resultado = service.cleanup_consumed_photos(limit=1)

    assert (resultado.deleted_count, resultado.error_count) == (1, 0)
    assert not repositorio.mark_cleanup_error_calls


def test_huerfanas_sin_permiso_terminan_sin_bucle(tmp_path) -> None:
    fila = {"bucket_name": "photo-pool", "storage_path": "available/o.jpg"}

    class Provider(_SinPermiso):
        client = limpieza.StubRpcClient()

        def execute_response_factory(self, factory):
            factory()
            nombre = self.client.calls[-1][0]
            if nombre == "available_storage_orphan_audit":
                return SimpleNamespace(data=[{"object_count": 50}])
            return SimpleNamespace(data=[fila])

    service = PhotoCleanupService(
        photos_repository=limpieza.StubPhotosRepository(),
        client_provider=Provider(),
        settings=limpieza.build_settings(tmp_path),
    )

    resultado = service.cleanup_all_available_orphan_storage(batch_size=1)

    assert resultado.deleted_count == 0
    assert resultado.error_count == 3


def test_consumir_sin_permiso_no_marca_storage_borrado(tmp_path) -> None:
    cambios = []
    service = ProcessPhotoService(
        photos_repository=SimpleNamespace(update=lambda _id, c: cambios.append(c)),
        client_provider=_SinPermiso(),
        temp_file_service=SimpleNamespace(),
        settings=limpieza.build_settings(tmp_path),
    )
    service._remember_reserved_storage("p", "available/a.jpg", "photo-pool")

    service.consume_photo("p")

    assert cambios[0].status == PhotoStatus.CONSUMED
    assert cambios[0].storage_deleted_at is None


# -- token renovado por otro proveedor ----------------------------------------


def _jwt(nombre: str) -> str:
    cuerpo = json.dumps({"exp": 4102444800, "n": nombre}).encode()
    return "h." + base64.urlsafe_b64encode(cuerpo).decode().rstrip("=") + ".s"


def test_el_token_nuevo_llega_a_otros_proveedores_y_a_la_consulta_ya_hecha() -> None:
    viejo, nuevo = _jwt("viejo"), _jwt("nuevo")
    set_current_session(replace(ADMIN, access_token=viejo))
    proveedor = SupabaseClientProvider(SimpleNamespace())
    proveedor._client = SimpleNamespace(
        options=SimpleNamespace(headers={}), auth=SimpleNamespace(_headers={})
    )
    proveedor._applied_token = viejo
    set_current_session(replace(ADMIN, access_token=nuevo))
    consulta = SimpleNamespace(
        request=SimpleNamespace(headers={"Authorization": f"Bearer {viejo}"}),
        execute=lambda: "ok",
    )
    try:
        assert proveedor.execute_response(consulta) == "ok"
    finally:
        set_current_session(None)

    assert proveedor._client.options.headers["Authorization"] == f"Bearer {nuevo}"
    assert consulta.request.headers["Authorization"] == f"Bearer {nuevo}"


# -- liberar la reserva sin tapar el error -------------------------------------


def test_si_liberar_falla_se_reintenta_y_sale_el_error_original(tmp_path) -> None:
    intentos, esperas = [], []

    def update(_id, _cambios):
        intentos.append(1)
        raise RepositoryError("liberar fallo")

    foto = SimpleNamespace(
        id="p", storage_path="available/a.jpg", original_filename="a.jpg",
        storage_bucket="photo-pool", reserved_by_process_id=None,
    )

    def download_binary(**_kwargs):
        raise RuntimeError("timeout al descargar")

    service = ProcessPhotoService(
        photos_repository=SimpleNamespace(claim_available=lambda **_k: foto, update=update),
        client_provider=SimpleNamespace(download_binary=download_binary),
        temp_file_service=SimpleNamespace(),
        pool_policy_service=subida.StubPoolPolicyService(),
        settings=limpieza.build_settings(tmp_path),
        sleep=esperas.append,
    )
    service._atomic_claim_support_validated = True

    with pytest.raises(RuntimeError, match="timeout al descargar"):
        service.reserve_photo()

    assert (len(intentos), len(esperas)) == (3, 2)


# -- configuracion local rota --------------------------------------------------


@pytest.mark.parametrize("contenido", ["", '{"agent_name": "Ca', "[1]", '{"max_selfie_retries": "x"}'])
def test_configuracion_rota_se_aparta_y_la_app_abre(tmp_path, contenido) -> None:
    service = LocalConfigService()
    service._config_dir = tmp_path
    service._config_path = tmp_path / "main_app_config.json"
    service._config_path.write_text(contenido, encoding="utf-8")

    config = service.load()

    assert config.flow_engine == "traditional"
    assert (tmp_path / "main_app_config.json.corrupto").read_text(encoding="utf-8") == contenido
    assert json.loads(service._config_path.read_text(encoding="utf-8"))
    assert not list(tmp_path.glob("*.tmp"))


# -- insert que entro pero perdio la respuesta ---------------------------------


@pytest.mark.parametrize("varios", [False, True])
def test_insert_con_respuesta_perdida_no_borra_el_archivo_bueno(tmp_path, varios) -> None:
    class Repo(subida.StubPhotosRepository):
        def get_by_id(self, photo_id):
            return subida.StubPhotoRecord(photo_id=photo_id, storage_path="available/x.jpg")

    origen = tmp_path / "a.jpg"
    origen.write_bytes(b"jpg")
    provider = subida.StubClientProvider()
    service = UploaderService(
        photos_repository=Repo(create_error=RuntimeError("duplicate key")),
        client_provider=provider,
        pool_policy_service=subida.StubPoolPolicyService(),
        settings=subida.build_settings(tmp_path),
    )

    if varios:
        resultado = service.upload_files([origen], target_bucket="photo-pool")[0]
    else:
        resultado = service.upload_file(origen, target_bucket="photo-pool")

    assert resultado.success
    assert provider.remove_calls == []


# -- reserva por tandas y modo de video ----------------------------------------


def test_las_aptas_se_suben_y_registran_de_cien_en_cien(tmp_path) -> None:
    eventos = []

    class Revision:
        def upload_candidate_binary(self, **_kwargs):
            eventos.append("subir")

        def registrar_fotos_de_video(self, _batch, fotos):
            eventos.append(f"registrar {len(fotos)}")
            if sum(e.startswith("registrar") for e in eventos) == 2:
                raise RuntimeError("corte")
            return len(fotos)

    foto = tmp_path / "f.jpg"
    foto.write_bytes(b"jpg")
    frames = [
        SimpleNamespace(path=foto, frame_index=i, timestamp_seconds=0.0, blur_score=1.0, brightness_score=1.0)
        for i in range(250)
    ]
    service = VideoContributionService.__new__(VideoContributionService)
    service._review_service = Revision()

    registradas, a_revision = service._subir_aptas_a_la_reserva(frames, batch_id="b", progress_callback=None)

    assert eventos[100] == "registrar 100" and eventos[-1] == "registrar 50"
    assert registradas == 150
    assert a_revision == frames[100:200]


def test_modo_de_video_con_errata_da_error_de_configuracion(monkeypatch) -> None:
    from config.settings import get_settings

    monkeypatch.setenv("VIDEO_SUBMISSION_MODE", "frame")
    get_settings.cache_clear()
    try:
        with pytest.raises(ConfigurationError, match="VIDEO_SUBMISSION_MODE"):
            get_settings()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# -- rutas con tildes -----------------------------------------------------------


def test_video_cascadas_y_modelo_desde_una_carpeta_con_tilde(tmp_path, monkeypatch) -> None:
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    from services.video_frame_extractor import VideoFrameExtractor

    carpeta = tmp_path / "José"
    carpeta.mkdir()
    origen = tmp_path / "v.avi"
    escritor = cv2.VideoWriter(str(origen), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 120))
    ruido = np.random.default_rng(1)
    for _ in range(5):
        escritor.write(ruido.integers(60, 200, (120, 160, 3), dtype=np.uint8))
    escritor.release()
    video = shutil.copy(origen, carpeta / "vídeo.avi")
    cascadas = carpeta / "cascadas"
    cascadas.mkdir()
    for nombre in VideoFrameExtractor._CASCADAS:
        shutil.copy(cv2.data.haarcascades + nombre, cascadas / nombre)
    monkeypatch.setattr(cv2.data, "haarcascades", str(cascadas) + "/")
    extractor = VideoFrameExtractor()
    modelo = Path(VideoFrameExtractor.MODELO_DE_OJOS)
    hay_modelo = modelo.is_file()
    if hay_modelo:
        monkeypatch.setattr(extractor, "MODELO_DE_OJOS", Path(shutil.copy(modelo, carpeta)))

    frames = extractor.extract(video, carpeta / "salida", interval_seconds=0.0, max_frames=3, jpeg_quality=80)

    assert frames and all(f.path.stat().st_size > 0 for f in frames)
    assert extractor._detectores and not extractor._detectores[0].empty()
    try:
        import mediapipe  # noqa: F401
    except ImportError:
        return
    if hay_modelo:
        assert extractor.detector_de_ojos_disponible


# -- contrasena con tildes y scripts que simulan ---------------------------------


def test_contrasena_con_ene_y_tilde() -> None:
    from ui.admin_auth import is_admin_password_valid

    ajustes = SimpleNamespace(admin_access_password="contraseña-á")

    assert is_admin_password_valid("contraseña-á", ajustes) is True
    assert is_admin_password_valid("contrasena-a", ajustes) is False


def test_el_script_csv_simula_por_defecto_y_pide_confirmacion(tmp_path, monkeypatch) -> None:
    from scripts import cleanup_supabase_storage_paths_csv as script

    archivo = tmp_path / "h.csv"
    archivo.write_text("bucket_name,storage_path\nb,available/a.jpg\n", encoding="utf-8")
    monkeypatch.setattr(script, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(script, "_delete_storage_paths", lambda **_k: pytest.fail("no debe borrar"))

    for extra, codigo in (([], 0), (["--dry-run"], 0), (["--apply"], 2)):
        monkeypatch.setattr(sys, "argv", ["x", str(archivo), *extra])
        assert script.main() == codigo


def test_el_script_de_huerfanas_simula_por_defecto(monkeypatch) -> None:
    from scripts import cleanup_supabase_storage_orphans as script

    class Cliente:
        storage = None  # tocarlo fallaria

        def rpc(self, *_args):
            fila = {"bucket_name": "b", "storage_path": "available/a.jpg"}
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=[fila]))

    monkeypatch.setattr(script, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(script, "_require_env", lambda _n: "x")
    monkeypatch.setattr(script, "create_client", lambda *_a: Cliente())
    monkeypatch.setattr(script, "_remove_bucket_paths", lambda *_a: pytest.fail("no debe borrar"))

    for extra, codigo in (([], 0), (["--apply", "--confirm", "mal"], 2)):
        monkeypatch.setattr(sys, "argv", ["x", *extra])
        assert script.main() == codigo
