"""API de Splitter."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import config, enlaces, media
from .dependencies import usuario_opcional
from .engine import build_engine
from .jobs import DONE, ERROR, Job, JobManager
from .mantenimiento import Mantenimiento, limpiar_base
from .models.tablas import Usuario
from .ratelimit import RateLimiter
from .routes import admin as rutas_admin
from .routes import auth as rutas_auth
from .routes import social as rutas_social
from .routes import suscripcion as rutas_suscripcion
from .routes import trabajos as rutas_trabajos
from .seed import preparar_base
from .seguridad import CabecerasSeguridad
from .services import cuotas, invitados

from .registro import preparar_registro  # noqa: E402

preparar_registro()
log = logging.getLogger("splitter.api")

engine = build_engine()
manager = JobManager(engine)
mantenimiento = Mantenimiento()
# Tope de trabajos al día entre todos
daily_limiter = RateLimiter(config.MAX_JOBS_PER_DAY, 24 * 3600, config.DATA_DIR / "limite_dia.json")
ALL_USERS = "todos"


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not config.SECRET_KEY:
        log.warning("Falta SPLITTER_SECRET_KEY en .env: los enlaces de correo y de descarga dejan de servir al reiniciar")
    preparar_base()
    await run_in_threadpool(limpiar_base)
    manager.start()
    mantenimiento.start()
    log.info("Splitter listo — motor: %s", engine.device_info())
    yield
    manager.stop()
    mantenimiento.stop()


app = FastAPI(title="Splitter API", version="1.0.0", lifespan=lifespan)
app.state.manager = manager
if config.ALLOWED_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.ALLOWED_ORIGINS,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
_frontend = os.getenv("SPLITTER_FRONTEND_DIR") or str(Path(__file__).resolve().parent.parent / "frontend")
app.add_middleware(CabecerasSeguridad, carpeta_front=Path(_frontend))
app.include_router(rutas_auth.router)
app.include_router(rutas_social.router)
app.include_router(rutas_suscripcion.router)
app.include_router(rutas_trabajos.router)
app.include_router(rutas_admin.router)


# Utilidades
def _safe_base_name(filename: str) -> str:
    stem = Path(filename).stem
    cleaned = re.sub(r"[^\w\- .()\[\]]", "_", stem, flags=re.UNICODE).strip(" .")
    return cleaned[:80] or "audio"


def _job_or_404(job_id: str) -> Job:
    job = manager.get(job_id)
    if job is None:
        raise HTTPException(404, "Ese trabajo no existe o ya expiró.")
    return job


def _job_del_solicitante(job_id: str, usuario: Optional[Usuario]) -> Job:
    """El trabajo de una cuenta solo lo ve su dueño."""
    job = _job_or_404(job_id)
    if job.usuario_id is not None and (usuario is None or usuario.id != job.usuario_id):
        raise HTTPException(404, "Ese trabajo no existe o ya expiró.")
    return job


def _job_para_archivo(job_id: str, firma: str, usuario: Optional[Usuario]) -> Job:
    """Eventos, vista previa y descargas: el dueño (por token o por enlace firmado)."""
    job = _job_or_404(job_id)
    if job.usuario_id is None:
        return job
    if usuario is not None and usuario.id == job.usuario_id:
        return job
    if enlaces.firma_valida(job_id, firma):
        return job
    raise HTTPException(404, "Ese trabajo no existe o ya expiró.")


def _public(job: Job) -> dict:
    data = {
        "id": job.id,
        "status": job.status,
        "progress": job.progress,  # 0 a 1
        "message": job.message,
        "error": job.error,
        "filename": job.original_name,
        "preset": job.preset,
        "queue_position": manager.queue_position(job.id),
        "phase": job.phase,
        "events_url": enlaces.firmar(job.id, f"/api/jobs/{job.id}/events"),
    }
    if job.status == DONE:
        data["stems"] = [
            {
                "name": stem,
                "preview_url": enlaces.firmar(job.id, f"/api/jobs/{job.id}/stems/{stem}/preview"),
                "download_url": enlaces.firmar(job.id, f"/api/jobs/{job.id}/stems/{stem}/download"),
            }
            if stem not in config.SOLO_ESCUCHA
            else {
                "name": stem,
                "preview_url": enlaces.firmar(job.id, f"/api/jobs/{job.id}/stems/{stem}/preview"),
                "solo_escucha": True,
            }
            for stem in job.stem_files
        ]
        data["download_all_url"] = enlaces.firmar(job.id, f"/api/jobs/{job.id}/download")
        expira = job.expires_at or (job.finished_at or time.time()) + config.JOB_TTL_MINUTES * 60
        data["expires_in_minutes"] = max(0, round((expira - time.time()) / 60))
        data["expires_at"] = datetime.fromtimestamp(expira, timezone.utc).isoformat().replace("+00:00", "Z")
    return data


def _check_format(fmt: str) -> str:
    fmt = fmt.lower()
    if fmt not in config.OUTPUT_FORMATS:
        raise HTTPException(400, f"Formato no soportado. Usa uno de: {', '.join(config.OUTPUT_FORMATS)}.")
    return fmt


def _archivo(job: Job, stem: str, fmt: str = "wav", preview: bool = False) -> Path:
    """La pista lista para mandar; con el Volume, Modal la convierte. Llamar en un hilo."""
    if job.status != DONE:
        raise HTTPException(409, "El trabajo todavía no termina.")
    try:
        path = manager.archivo(job, stem, fmt, preview=preview)
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    if path is None:
        raise HTTPException(404, "Esa pista no existe en este trabajo.")
    return path


# Información general
@app.get("/api/health")
def health():
    return {
        "ok": True,
        "engine": engine.device_info(),
        "ffmpeg": media.ffmpeg_available(),
        "jobs_in_memory": len(manager.jobs),
    }


@app.get("/api/config")
def get_config():
    return {
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "accepted_extensions": sorted(config.ALLOWED_INPUT_EXT),
        "output_formats": list(config.OUTPUT_FORMATS),
        "default_preset": config.DEFAULT_PRESET,
        "presets": {
            k: {"label": v["label"], "stems": v["stems"], "mejor_calidad": bool(v.get("mejor_calidad"))}
            for k, v in config.PRESETS.items()
        },
        "results_kept_minutes": config.JOB_TTL_MINUTES,
        "max_jobs_per_day": config.MAX_JOBS_PER_DAY or None,
        "invitado": {
            "max_audio_minutes": config.INVITADO_MINUTOS_AUDIO,
            "max_jobs_per_day": config.INVITADO_TRABAJOS_POR_DIA,
        },
    }


async def _audio_seconds(path: Path) -> float:
    """Duración del audio en segundos."""
    if not media.ffprobe_available():
        log.error("ffprobe no está instalado: no se puede validar la duración del audio")
        raise HTTPException(503, "No se pudo revisar el audio. Intenta de nuevo más tarde.")
    try:
        return await run_in_threadpool(media.audio_duration, path)
    except ValueError as exc:
        log.info("Audio ilegible (%s): %s", path.name, exc)
        raise HTTPException(415, "No se pudo leer el audio. Revisa que el archivo no esté dañado.")


# Crear el trabajo
# Una vez por minuto y medio por cuenta: el contenedor dura encendido 2 minutos sin trabajo
_calentados = RateLimiter(1, 90)


@app.post("/api/gpu/calentar", status_code=202)
def calentar_gpu(preset: str = Form(config.DEFAULT_PRESET), usuario: Optional[Usuario] = Depends(usuario_opcional)):
    """Pro y admin: enciende su GPU y carga el modelo mientras eligen y suben el audio, para que su trabajo
    empiece sin esperar el arranque. No deja nada encendido: Modal la apaga a los 2 minutos sin trabajo."""
    if preset not in config.PRESETS:
        raise HTTPException(400, "Preset inválido.")
    calentar = getattr(engine, "calentar", None)
    if (
        not config.MODAL_CALENTAR or calentar is None or usuario is None
        or cuotas.prioridad(usuario.id) != 0 or _calentados.acquire(str(usuario.id))
    ):
        return {"calentando": False}
    threading.Thread(target=calentar, args=(preset,), daemon=True).start()
    return {"calentando": True}


@app.post("/api/jobs", status_code=202)
async def create_job(
    request: Request,
    file: UploadFile = File(...),
    preset: str = Form(config.DEFAULT_PRESET),
    stems: str = Form(""),
    usuario: Optional[Usuario] = Depends(usuario_opcional),
):
    """Sube el audio y lo pone en la cola. `stems` vacío = todas las pistas."""
    if preset not in config.PRESETS:
        raise HTTPException(400, f"Preset inválido. Opciones: {', '.join(config.PRESETS)}.")
    available = config.PRESETS[preset]["stems"]
    wanted = [s.strip().lower() for s in stems.split(",") if s.strip()] or list(available)
    unknown = [s for s in wanted if s not in available]
    if unknown:
        raise HTTPException(400, f"Pistas no disponibles para '{preset}': {', '.join(unknown)}. Disponibles: {', '.join(available)}.")

    ext = Path(file.filename or "").suffix.lower()
    if ext not in config.ALLOWED_INPUT_EXT:
        raise HTTPException(415, f"Tipo de archivo no soportado. Acepta: {', '.join(sorted(config.ALLOWED_INPUT_EXT))}.")

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > config.MAX_UPLOAD_BYTES + 1024 * 1024:
        raise HTTPException(413, f"El archivo supera el límite de {config.MAX_UPLOAD_MB} MB.")

    ip = invitados.ip_de(request)
    if usuario is not None:
        await run_in_threadpool(cuotas.verificar_cantidad, usuario.id, preset)
    else:
        invitados.verificar_preset(preset)
        invitados.reservar(ip)

    def liberar_limites() -> None:
        # Un archivo rechazado no cuenta
        daily_limiter.release(ALL_USERS)
        if usuario is None:
            invitados.liberar(ip)

    wait = daily_limiter.acquire(ALL_USERS)
    if wait:
        if usuario is None:
            invitados.liberar(ip)
        hours = max(1, round(wait / 3600))
        raise HTTPException(
            429,
            f"La página llegó a su límite de {config.MAX_JOBS_PER_DAY} trabajos por día. "
            f"Intenta de nuevo en {hours} h.",
            headers={"Retry-After": str(int(wait) + 1)},
        )

    job_id, job_dir = manager.new_job_dir()
    input_path = job_dir / f"input{ext}"
    size = 0
    try:
        with open(input_path, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > config.MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"El archivo supera el límite de {config.MAX_UPLOAD_MB} MB.")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "El archivo está vacío.")
        seconds = await _audio_seconds(input_path)
        if usuario is not None:
            await run_in_threadpool(cuotas.verificar_audio, usuario.id, seconds)
        else:
            invitados.verificar_audio(seconds)

        prioridad = await run_in_threadpool(cuotas.prioridad, usuario.id if usuario is not None else None)
        job = Job(
            id=job_id,
            prioridad=prioridad,
            usuario_id=usuario.id if usuario is not None else None,
            original_name=_safe_base_name(file.filename or "audio"),
            preset=preset,
            wanted_stems=wanted,
            input_path=input_path,
            out_dir=job_dir / "out",
            size_bytes=size,
            duration_seconds=seconds,
        )
        await run_in_threadpool(manager.submit, job)
    except queue.Full:
        shutil.rmtree(job_dir, ignore_errors=True)
        liberar_limites()
        raise HTTPException(503, "El servicio está muy ocupado. Intenta de nuevo en unos minutos.")
    except Exception:
        shutil.rmtree(job_dir, ignore_errors=True)
        liberar_limites()
        raise
    return _public(job)


# Estado y progreso
@app.get("/api/jobs/{job_id}")
def job_status(job_id: str, usuario: Optional[Usuario] = Depends(usuario_opcional)):
    return _public(_job_del_solicitante(job_id, usuario))


@app.get("/api/jobs/{job_id}/events")
async def job_events(
    job_id: str, request: Request, firma: str = "", usuario: Optional[Usuario] = Depends(usuario_opcional)
):
    """Manda el trabajo cada vez que cambia (SSE)."""
    await run_in_threadpool(_job_para_archivo, job_id, firma, usuario)

    async def stream():
        last_version = -1
        last_pos: Optional[int] = None
        last_beat = time.time()
        while True:
            if await request.is_disconnected():
                return
            job = await run_in_threadpool(manager.get, job_id)
            if job is None:
                yield "event: gone\ndata: {}\n\n"
                return
            pos = manager.queue_position(job_id)
            if job.version != last_version or pos != last_pos or job.status in (DONE, ERROR):
                last_version, last_pos = job.version, pos
                yield f"event: update\ndata: {json.dumps(_public(job))}\n\n"
                last_beat = time.time()
                if job.status in (DONE, ERROR):
                    return
            elif time.time() - last_beat > 15:
                yield ": keep-alive\n\n"
                last_beat = time.time()
            await asyncio.sleep(0.4)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# Vista previa y descargas
@app.get("/api/jobs/{job_id}/stems/{stem}/preview")
async def stem_preview(
    job_id: str, stem: str, firma: str = "", usuario: Optional[Usuario] = Depends(usuario_opcional)
):
    """MP3 ligero para escuchar en la página."""
    job = await run_in_threadpool(_job_para_archivo, job_id, firma, usuario)
    mp3 = await run_in_threadpool(_archivo, job, stem, "mp3", True)
    return FileResponse(mp3, media_type="audio/mpeg")


# Con prepare=1 solo convierte y deja el archivo listo
@app.get("/api/jobs/{job_id}/stems/{stem}/download")
async def stem_download(
    job_id: str,
    stem: str,
    format: str = "wav",
    prepare: bool = False,
    firma: str = "",
    usuario: Optional[Usuario] = Depends(usuario_opcional),
):
    if stem in config.SOLO_ESCUCHA:
        raise HTTPException(403, "Esta pista solo se puede escuchar.")
    job = await run_in_threadpool(_job_para_archivo, job_id, firma, usuario)
    fmt = _check_format(format)
    out = await run_in_threadpool(_archivo, job, stem, fmt)
    if prepare:
        return {"ready": True}
    return FileResponse(
        out,
        media_type=config.OUTPUT_FORMATS[fmt],
        filename=f"{job.original_name} - {stem}.{fmt}",
    )


@app.get("/api/jobs/{job_id}/download")
async def download_all(
    job_id: str,
    format: str = "wav",
    prepare: bool = False,
    firma: str = "",
    usuario: Optional[Usuario] = Depends(usuario_opcional),
):
    job = await run_in_threadpool(_job_para_archivo, job_id, firma, usuario)
    fmt = _check_format(format)
    if job.status != DONE:
        raise HTTPException(409, "El trabajo todavía no termina.")
    try:
        zip_path = await run_in_threadpool(manager.paquete, job, fmt)
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    if zip_path is None:
        raise HTTPException(404, "Las pistas de este trabajo ya no existen.")
    if prepare:
        return {"ready": True}
    return FileResponse(zip_path, media_type="application/zip", filename=f"{job.original_name} - splitter.zip")


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str, usuario: Optional[Usuario] = Depends(usuario_opcional)):
    _job_del_solicitante(job_id, usuario)
    manager.delete(job_id)


# La página
if Path(_frontend).is_dir():
    app.mount("/", StaticFiles(directory=_frontend, html=True), name="frontend")
