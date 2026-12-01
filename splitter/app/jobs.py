"""Cola de trabajos, con un hilo por GPU."""
from __future__ import annotations

import itertools
import logging
import queue
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from sqlalchemy.exc import SQLAlchemyError

from . import almacen, config, media
from .database import SessionLocal, ahora_utc
from .engine import gpu_seconds_del_hilo
from .models.tablas import Trabajo
from .repositories import trabajos as repo_trabajos
from .services.cuotas import PLANES_PRIORITARIOS, minutos_guardado, plan_vigente

log = logging.getLogger("splitter.jobs")

QUEUED, PROCESSING, DONE, ERROR = "queued", "processing", "done", "error"
# Fases de un trabajo en proceso
WAITING_GPU, SEPARATING = "waiting_gpu", "separating"
ESTADOS_BD = {QUEUED: "en_cola", PROCESSING: "procesando", DONE: "completado", ERROR: "error"}
ESTADOS_JOB = {v: k for k, v in ESTADOS_BD.items()}
MENSAJES = {QUEUED: "En cola", PROCESSING: "Separando audio…", DONE: "Listo", ERROR: "Error al procesar el audio"}


@dataclass
class Job:
    id: str
    usuario_id: Optional[int]  # None = sin cuenta
    original_name: str
    preset: str
    wanted_stems: List[str]
    input_path: Path
    out_dir: Path
    size_bytes: int = 0
    duration_seconds: Optional[float] = None
    status: str = QUEUED
    progress: Optional[float] = 0.0  # 0 a 1
    message: str = "En cola"
    error: Optional[str] = None
    phase: Optional[str] = None
    stem_files: Dict[str, Path] = field(default_factory=dict)
    gpu_seconds: Optional[float] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    expires_at: Optional[float] = None  # cuándo se borran sus pistas
    version: int = 0  # sube con cada cambio
    prioridad: int = 1  # 0 = Pro y admin (pasan primero en la cola), 1 = los demás
    # Lo que va en ruta_archivo de cada pista (Volume de Modal o ruta en disco)
    rutas: Dict[str, str] = field(default_factory=dict)
    en_volumen: bool = False  # sus pistas están en el Volume; en disco son solo caché

    def touch(self) -> None:
        self.version += 1

    @property
    def carpeta_volumen(self) -> str:
        return almacen.carpeta(self.id, invitado=self.usuario_id is None)


def _segundos(fecha) -> Optional[float]:
    """Fecha de la base a segundos."""
    return fecha.replace(tzinfo=timezone.utc).timestamp() if fecha else None


def _job_desde_fila(fila: Trabajo) -> Optional[Job]:
    """Arma un Job desde la base. None si sus archivos ya expiraron o el usuario lo borró."""
    if fila.borrado_en is not None:
        return None
    status = ESTADOS_JOB[fila.estado]
    ahora = ahora_utc()
    vigentes = [r for r in fila.resultados if r.expira_en > ahora]
    carpeta = config.DATA_DIR / fila.id
    # Las del Volume se bajan a su caché en disco cuando se piden
    stems = {
        r.stem: carpeta / "out" / f"{r.stem}.wav" if almacen.es_remota(r.ruta_archivo) else Path(r.ruta_archivo)
        for r in vigentes
    }
    if status == DONE and not stems:
        return None
    return Job(
        id=fila.id,
        usuario_id=fila.usuario_id,
        original_name=fila.nombre_original,
        preset=fila.preset,
        wanted_stems=[p.stem for p in fila.pistas],
        input_path=carpeta / "input",
        out_dir=carpeta / "out",
        size_bytes=fila.tamano_bytes,
        duration_seconds=fila.duracion_audio_seg,
        status=status,
        progress=None if status == ERROR else fila.progreso / 100,
        message=MENSAJES[status],
        error=fila.mensaje_error,
        stem_files=stems,
        gpu_seconds=fila.gpu_seconds,
        created_at=_segundos(fila.creado_en),
        finished_at=_segundos(fila.terminado_en),
        expires_at=max((_segundos(r.expira_en) for r in vigentes), default=None),
        en_volumen=any(almacen.es_remota(r.ruta_archivo) for r in vigentes),
    )


class JobManager:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.jobs: Dict[str, Job] = {}
        self._order: List[str] = []
        # Cola con prioridad: (prioridad, orden de llegada, id). Pro sale antes que Gratis;
        # dentro de la misma prioridad, el que llegó primero.
        self._queue: "queue.PriorityQueue[tuple]" = queue.PriorityQueue(maxsize=config.MAX_QUEUE)
        self._llegada = itertools.count()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        n = max(1, getattr(engine, "parallel_jobs", 1))
        self._workers = [
            threading.Thread(target=self._run, name=f"splitter-worker-{i + 1}", daemon=True) for i in range(n)
        ]
        self._cleaner = threading.Thread(target=self._clean_loop, name="splitter-cleaner", daemon=True)

    def start(self) -> None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._restaurar()
        for w in self._workers:
            w.start()
        log.info("%d trabajo(s) en paralelo", len(self._workers))
        self._cleaner.start()

    def stop(self) -> None:
        self._stop.set()

    def new_job_dir(self) -> tuple[str, Path]:
        job_id = uuid.uuid4().hex
        d = config.DATA_DIR / job_id
        d.mkdir(parents=True, exist_ok=True)
        return job_id, d

    def submit(self, job: Job) -> None:
        """Guarda el trabajo y lo pone en la cola."""
        if job.usuario_id is None:
            self._encolar(job)  # sin cuenta no va a la base
            return
        with SessionLocal() as db:
            repo_trabajos.crear(
                db,
                id=job.id,
                usuario_id=job.usuario_id,
                nombre_original=job.original_name,
                formato=job.input_path.suffix.lstrip(".").lower()[:10] or None,
                tamano_bytes=job.size_bytes,
                preset=job.preset,
                pistas_pedidas=",".join(job.wanted_stems),
                duracion_audio_seg=job.duration_seconds,
            )
            try:
                self._encolar(job)
            except queue.Full:
                repo_trabajos.borrar(db, job.id)  # un rechazo no cuenta para la cuota
                raise

    def _encolar(self, job: Job) -> None:
        with self._lock:
            self._queue.put_nowait((job.prioridad, next(self._llegada), job.id))
            self.jobs[job.id] = job
            # Lugar en la fila que ve la página: detrás de los de su misma prioridad o mejor
            lugar = len(self._order)
            for i, otro_id in enumerate(self._order):
                otro = self.jobs.get(otro_id)
                if otro is not None and otro.prioridad > job.prioridad:
                    lugar = i
                    break
            self._order.insert(lugar, job.id)

    def archivo(self, job: Job, stem: str, fmt: str = "wav", preview: bool = False) -> Optional[Path]:
        """La pista lista para mandar (vista previa en MP3 o en el formato pedido). None si no existe.
        Con el Volume, la conversión la hace Modal y aquí solo se trae el archivo. Llamar en un hilo."""
        if stem not in job.stem_files:
            return None
        if not job.en_volumen:
            path = job.stem_files[stem]
            return media.convert(path, fmt, preview=preview) if path.exists() else None
        nombre = f"{stem}.preview.mp3" if preview else f"{stem}.{fmt}"
        destino = job.out_dir / nombre
        if almacen.traer(job.carpeta_volumen, nombre, destino):
            return destino
        try:
            almacen.convertir(job.carpeta_volumen, stem, "preview" if preview else fmt)
        except FileNotFoundError:  # la pista ya no está en el Volume
            return None
        return destino if almacen.traer(job.carpeta_volumen, nombre, destino) else None

    def paquete(self, job: Job, fmt: str) -> Optional[Path]:
        """El ZIP con todas las pistas que se pueden descargar. Llamar en un hilo."""
        if not job.en_volumen:
            if not all(p.exists() for p in job.stem_files.values()):
                return None
            return media.build_zip(job.stem_files, fmt, job.original_name, job.out_dir)
        stems = [s for s in job.stem_files if s not in config.SOLO_ESCUCHA]
        nombre = almacen.empaquetar(job.carpeta_volumen, stems, fmt, job.original_name)
        destino = job.out_dir / nombre
        return destino if almacen.traer(job.carpeta_volumen, nombre, destino) else None

    def get(self, job_id: str) -> Optional[Job]:
        """Busca en memoria y luego en la base."""
        job = self.jobs.get(job_id)
        if job is not None:
            return job
        with SessionLocal() as db:
            fila = repo_trabajos.obtener(db, job_id)
            return _job_desde_fila(fila) if fila is not None else None

    def queue_position(self, job_id: str) -> Optional[int]:
        with self._lock:
            if job_id in self._order:
                return self._order.index(job_id) + 1
        return None

    def delete(self, job_id: str) -> bool:
        """Borra los archivos; la fila se queda para el historial."""
        job = self.jobs.pop(job_id, None)
        activo = job is not None
        with self._lock:
            if job_id in self._order:
                self._order.remove(job_id)
        if job is not None and job.usuario_id is None:
            shutil.rmtree(config.DATA_DIR / job_id, ignore_errors=True)
            if job.en_volumen:
                almacen.borrar(job.carpeta_volumen)
            return True
        with SessionLocal() as db:
            fila = repo_trabajos.obtener(db, job_id)
            if fila is None:
                return False
            repo_trabajos.marcar_borrado(db, job_id, ahora_utc(), cancelado=activo)
        shutil.rmtree(config.DATA_DIR / job_id, ignore_errors=True)
        almacen.borrar(almacen.carpeta(job_id, invitado=False))
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                _, _, job_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            job = self.jobs.get(job_id)
            with self._lock:
                if job_id in self._order:
                    self._order.remove(job_id)
            if job is None:  # se borró mientras esperaba
                continue
            self._process(job)

    def _process(self, job: Job) -> None:
        job.status, job.message, job.progress = PROCESSING, MENSAJES[PROCESSING], 0.0
        if getattr(self.engine, "waits_for_gpu", False):
            job.phase, job.message = WAITING_GPU, "Esperando GPU…"
        else:
            job.phase = SEPARATING
        job.touch()
        self._guardar_estado(job)
        guardado = 0  # último progreso guardado, de 0 a 100

        def on_progress(fraction: float) -> None:
            nonlocal guardado
            if job.phase == WAITING_GPU:  # ya hay GPU
                job.phase, job.message = SEPARATING, "Separando audio…"
                job.touch()
            # Se queda en 95 % hasta terminar
            new = min(0.95, max(job.progress or 0.0, fraction * 0.95))
            if new - (job.progress or 0.0) >= 0.01:
                job.progress = new
                job.touch()
            # Se guarda cada 5 puntos
            if int(new * 100) - guardado >= 5:
                guardado = int(new * 100)
                self._guardar_estado(job)

        try:
            if getattr(self.engine, "guarda_en_volumen", False):
                # Modal separa, se queda con las pistas pedidas y las deja en el Volume (con su vista previa)
                keep = self.engine.separate(
                    job.input_path, job.out_dir, job.preset, on_progress, prioritario=job.prioridad == 0,
                    carpeta=job.carpeta_volumen, wanted=job.wanted_stems,
                )
                job.en_volumen = True
                job.rutas = {s: almacen.ruta(job.carpeta_volumen, s) for s in keep}
            else:
                # Pro y admin van a la GPU rápida
                files = self.engine.separate(
                    job.input_path, job.out_dir, job.preset, on_progress, prioritario=job.prioridad == 0
                )
                keep = media.pistas_pedidas(job.preset, files, job.wanted_stems, job.input_path, job.out_dir)
            job.gpu_seconds = gpu_seconds_del_hilo()
            job.stem_files = keep
            job.expires_at = self._vencimiento(job)
            job.status, job.progress, job.message = DONE, 1.0, MENSAJES[DONE]
        except Exception as exc:
            if self.jobs.get(job.id) is not job:
                log.info("Trabajo %s borrado mientras se procesaba", job.id)
            else:
                log.exception("Falló el trabajo %s", job.id)
            job.status, job.progress, job.message = ERROR, None, MENSAJES[ERROR]
            job.error = str(exc)[:300]
        finally:
            job.phase = None
            job.finished_at = time.time()
            job.input_path.unlink(missing_ok=True)
            job.touch()
            if self.jobs.get(job.id) is job:
                if job.usuario_id is not None and self._guardar_final(job):
                    self.jobs.pop(job.id, None)
            else:
                # Se borró mientras se procesaba
                shutil.rmtree(config.DATA_DIR / job.id, ignore_errors=True)

    def _guardar_estado(self, job: Job) -> None:
        """Guarda el avance. Si la base falla, el trabajo sigue."""
        if job.usuario_id is None:
            return
        try:
            with SessionLocal() as db:
                repo_trabajos.actualizar_estado(db, job.id, ESTADOS_BD[job.status], int((job.progress or 0) * 100))
        except SQLAlchemyError:
            log.exception("No se pudo guardar el progreso de %s", job.id)

    def _vencimiento(self, job: Job) -> float:
        """Cuándo se borran sus pistas, según el plan."""
        minutos = config.JOB_TTL_MINUTES
        if job.usuario_id is not None:
            try:
                with SessionLocal() as db:
                    minutos = minutos_guardado(plan_vigente(db, job.usuario_id))
            except SQLAlchemyError:
                log.exception("No se pudo leer el plan de %s; se guarda %d min", job.id, minutos)
        return time.time() + minutos * 60

    def _guardar_final(self, job: Job) -> bool:
        """Guarda el estado final en la base."""
        ahora = ahora_utc()
        try:
            with SessionLocal() as db:
                expira_en = (
                    datetime.fromtimestamp(job.expires_at, timezone.utc).replace(tzinfo=None)
                    if job.expires_at
                    else ahora
                )
                repo_trabajos.terminar(
                    db,
                    job.id,
                    ESTADOS_BD[job.status],
                    100 if job.status == DONE else 0,
                    ahora,
                    job.error,
                    job.gpu_seconds,
                    job.rutas or {stem: str(ruta) for stem, ruta in job.stem_files.items()},
                    expira_en,
                )
            return True
        except SQLAlchemyError:
            log.exception("No se pudo guardar el final de %s", job.id)
            return False

    def _restaurar(self) -> None:
        """Al arrancar, lo pendiente vuelve a la cola."""
        with SessionLocal() as db:
            pendientes = repo_trabajos.listar_pendientes(db)
            requeued = 0
            for fila in pendientes:
                carpeta = config.DATA_DIR / fila.id
                entradas = list(carpeta.glob("input.*"))
                job = _job_desde_fila(fila)
                if job is None:
                    log.warning(
                        "Fila pendiente %s sin trabajo restaurable (trabajo %s); se omite", fila.id, fila.id
                    )
                    continue
                job.prioridad = 0 if plan_vigente(db, fila.usuario_id) in PLANES_PRIORITARIOS else 1
                if entradas and self._reencolar(job, entradas[0]):
                    repo_trabajos.actualizar_estado(db, fila.id, "en_cola", 0)
                    requeued += 1
                    continue
                shutil.rmtree(carpeta, ignore_errors=True)
                repo_trabajos.terminar(
                    db, fila.id, "error", 0, ahora_utc(), "El servidor se reinició y no se pudo retomar.",
                    None, {}, ahora_utc(),
                )
        if pendientes:
            log.info("%d trabajo(s) pendientes; %d vuelven a la cola", len(pendientes), requeued)

    def _reencolar(self, job: Job, entrada: Path) -> bool:
        job.input_path = entrada
        job.status, job.progress, job.message = QUEUED, 0.0, MENSAJES[QUEUED]
        shutil.rmtree(job.out_dir, ignore_errors=True)
        try:
            self._encolar(job)
            return True
        except queue.Full:
            return False

    def _clean_loop(self) -> None:
        vueltas = 0
        while not self._stop.wait(60):
            cutoff = time.time() - config.JOB_TTL_MINUTES * 60
            for job_id, job in list(self.jobs.items()):
                if job.usuario_id is None and job.finished_at and job.finished_at < cutoff:
                    self.jobs.pop(job_id, None)
                    if job.en_volumen:
                        almacen.borrar(job.carpeta_volumen)
            for d in config.DATA_DIR.iterdir():
                if d.is_dir() and re.fullmatch(r"[0-9a-f]{32}", d.name) and d.name not in self.jobs:
                    if _ultimo_uso(d) < cutoff and not self._disco_necesario(d.name):
                        log.info("Borrando archivos expirados de %s", d.name)
                        shutil.rmtree(d, ignore_errors=True)
            vueltas += 1
            if vueltas % 30 == 0:  # el Volume, cada media hora
                self._limpiar_volumen(cutoff)

    def _disco_necesario(self, job_id: str) -> bool:
        """True si el disco es la única copia de alguna pista vigente.
        Si todas están en el Volume, lo del disco es caché y se puede borrar."""
        try:
            with SessionLocal() as db:
                fila = repo_trabajos.obtener(db, job_id)
                return fila is not None and any(
                    r.expira_en > ahora_utc() and not almacen.es_remota(r.ruta_archivo) for r in fila.resultados
                )
        except SQLAlchemyError:
            log.exception("No se pudo revisar si %s sigue vigente", job_id)
            return True  # ante la duda no se borra

    def _limpiar_volumen(self, cutoff: float) -> None:
        """Borra del Volume los trabajos vencidos o borrados. De las cuentas, solo los que la base
        conoce: si este servidor usa otra base, no toca lo de los demás."""
        # Invitados: duran JOB_TTL_MINUTES y no están en la base (sobran si el servidor se reinició)
        for job_id, mtime in almacen.listar(almacen.INVITADOS):
            if job_id not in self.jobs and mtime < cutoff:
                log.info("Borrando del Volume el trabajo de invitado %s", job_id)
                almacen.borrar(almacen.carpeta(job_id, invitado=True))
        for job_id, mtime in almacen.listar():
            if not re.fullmatch(r"[0-9a-f]{32}", job_id) or job_id in self.jobs or mtime >= cutoff:
                continue
            try:
                with SessionLocal() as db:
                    fila = repo_trabajos.obtener(db, job_id)
                    vencido = fila is not None and not any(r.expira_en > ahora_utc() for r in fila.resultados)
            except SQLAlchemyError:
                log.exception("No se pudo revisar si %s sigue vigente", job_id)
                continue
            if vencido:
                log.info("Borrando del Volume las pistas expiradas de %s", job_id)
                almacen.borrar(almacen.carpeta(job_id, invitado=False))


def _ultimo_uso(carpeta: Path) -> float:
    """La fecha más reciente de la carpeta o de lo que tiene dentro (bajar o convertir una pista cuenta como uso)."""
    fechas = [carpeta.stat().st_mtime]
    for p in carpeta.rglob("*"):
        try:
            fechas.append(p.stat().st_mtime)
        except FileNotFoundError:
            pass
    return max(fechas)
