-- 024: las fotos aptas de un video entran solas a la reserva.
--
-- Hasta ahora todo fotograma de un video quedaba como candidato pendiente en
-- `candidates/<agente>/...` y solo un admin podia pasarlo a la reserva. Ahora
-- la app clasifica cada foto: las que pasan todos los filtros (cara clara,
-- nitida, buena luz) entran directas; las dudosas siguen yendo a revision.
--
-- Un agente NO puede escribir en `photos` (solo admins) ni subir a
-- `available/`. Este archivo le da exactamente lo necesario y nada mas:
--
--   1. Subir (insertar, no leer de otros, no borrar, no sobrescribir) a
--      `available/<uuid>.jpg` del bucket activo, con las mismas condiciones
--      que ya se le piden para subir candidatos.
--   2. Una funcion SECURITY DEFINER que registra esas fotos en `photos`
--      SOLO si el lote es suyo y sigue abierto, y cada archivo existe y lo
--      subio el mismo agente. Todo o nada.
--
-- Sin aplicar este SQL la app sigue funcionando: las aptas se mandan a
-- revision como antes.
--
-- Deshacer: ver el bloque "ROLLBACK" al final.

begin;

drop policy if exists "video_frame_available_insert" on storage.objects;
create policy "video_frame_available_insert"
on storage.objects for insert
to authenticated
with check (
    bucket_id = public.active_photo_pool_bucket()
    and name ~ '^available/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jpg$'
    and public.can_submit_weekly_video(auth.uid())
);

create or replace function public.registrar_fotos_de_video(
    p_batch_id uuid,
    p_fotos jsonb
)
returns integer
language plpgsql
security definer
set search_path = public
as $$
declare
    v_uid uuid := auth.uid();
    v_bucket text := public.active_photo_pool_bucket();
    v_foto jsonb;
    v_id uuid;
    v_path text;
    v_total integer := 0;
begin
    if v_uid is null or not public.can_submit_weekly_video(v_uid) then
        raise exception 'registrar_fotos_de_video: no autorizado' using errcode = '42501';
    end if;

    if not exists (
        select 1
        from public.photo_ingest_batches b
        where b.id = p_batch_id
          and b.user_id = v_uid
          and b.status = 'processing'
    ) then
        raise exception 'registrar_fotos_de_video: el lote no es tuyo o ya esta cerrado'
            using errcode = '42501';
    end if;

    if p_fotos is null
       or jsonb_typeof(p_fotos) <> 'array'
       or jsonb_array_length(p_fotos) = 0
       or jsonb_array_length(p_fotos) > 200 then
        raise exception 'registrar_fotos_de_video: lista de fotos invalida';
    end if;

    for v_foto in select value from jsonb_array_elements(p_fotos) loop
        v_id := (v_foto ->> 'id')::uuid;
        v_path := 'available/' || v_id::text || '.jpg';

        -- El archivo tiene que estar subido, y por ESTE agente.
        if not exists (
            select 1
            from storage.objects o
            where o.bucket_id = v_bucket
              and o.name = v_path
              and (o.owner_id = v_uid::text or o.owner = v_uid)
        ) then
            raise exception 'registrar_fotos_de_video: % no esta subida por ti', v_path
                using errcode = '42501';
        end if;

        insert into public.photos (id, original_name, file_path, status, storage_bucket)
        values (
            v_id,
            left(coalesce(nullif(v_foto ->> 'original_name', ''), 'frame.jpg'), 200),
            v_path,
            'available',
            v_bucket
        );

        -- Rastro en el lote: misma tabla que la revision, ya aprobada.
        insert into public.photo_candidates (
            id, batch_id, user_id, storage_path, original_name,
            frame_index, timestamp_seconds, blur_score, brightness_score,
            status, reviewed_at, approved_photo_id
        )
        values (
            gen_random_uuid(),
            p_batch_id,
            v_uid,
            v_path,
            left(coalesce(nullif(v_foto ->> 'original_name', ''), 'frame.jpg'), 200),
            coalesce((v_foto ->> 'frame_index')::integer, 0),
            coalesce((v_foto ->> 'timestamp_seconds')::numeric, 0),
            (v_foto ->> 'blur_score')::numeric,
            (v_foto ->> 'brightness_score')::numeric,
            'approved',
            timezone('utc', now()),
            v_id
        );

        v_total := v_total + 1;
    end loop;

    return v_total;
end;
$$;

revoke all on function public.registrar_fotos_de_video(uuid, jsonb) from public, anon;
grant execute on function public.registrar_fotos_de_video(uuid, jsonb) to authenticated;

commit;

-- ROLLBACK (solo si hay que deshacerlo; la app vuelve a mandar todo a revision):
--
-- begin;
-- drop policy if exists "video_frame_available_insert" on storage.objects;
-- drop function if exists public.registrar_fotos_de_video(uuid, jsonb);
-- commit;
