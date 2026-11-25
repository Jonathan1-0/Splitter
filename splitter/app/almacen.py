"""Dónde se guardan las pistas terminadas de las cuentas.

El disco del servidor en Render se borra en cada deploy, reinicio o apagado por inactividad,
así que las pistas se suben en FLAC a un Volume de Modal (SPLITTER_VOLUMEN). El disco queda
como caché: si una pista no está, se baja del Volume la primera vez que alguien la pide.
Con SPLITTER_VOLUMEN vacío (las pruebas) todo se queda en disco, como antes.

En la base, ruta_archivo de una pista en el Volume es "modal:<volumen>/<trabajo>/<pista>.flac".
"""
from __future__ import annotations

import logging
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import config, media

log = logging.getLogger("splitter.almacen")

PREFIJO = "modal:"

_volumen = None
_volumen_lock = threading.Lock()
# Un candado por archivo: la vista previa y la descarga pueden pedir la misma pista a la vez
_bajando: Dict[Path, threading.Lock] = {}
_bajando_lock = threading.Lock()


def activo() -> bool:
    return bool(config.VOLUMEN)


def _vol():
    """El Volume de Modal (se crea la primera vez)."""
    global _volumen
    with _volumen_lock:
        if _volumen is None:
            import modal

            _volumen = modal.Volume.from_name(config.VOLUMEN, create_if_missing=True)
        return _volumen


def _clave(job_id: str, stem: str) -> str:
    return f"{job_id}/{stem}.flac"


def es_remota(ruta: str) -> bool:
    return ruta.startswith(PREFIJO)


def _ffmpeg(src: Path, dst: Path, codec: List[str], fmt: str) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), *codec, "-f", fmt, str(dst)],
        capture_output=True, text=True, timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg falló: {proc.stderr.strip()[:200]}")


def subir(job_id: str, stems: Dict[str, Path]) -> Dict[str, str]:
    """Sube las pistas al Volume. Devuelve lo que va en ruta_archivo de cada una.
    Si la subida falla, las pistas se quedan solo en disco (ruta local)."""
    locales = {stem: str(ruta) for stem, ruta in stems.items()}
    if not activo() or not stems:
        return locales
    flacs: List[Path] = []
    try:
        with _vol().batch_upload(force=True) as lote:
            for stem, wav in stems.items():
                flac = wav.with_name(f"{wav.stem}.{uuid.uuid4().hex}.subir.flac")
                flacs.append(flac)
                _ffmpeg(wav, flac, ["-c:a", "flac"], "flac")
                lote.put_file(str(flac), _clave(job_id, stem))
        return {stem: f"{PREFIJO}{config.VOLUMEN}/{_clave(job_id, stem)}" for stem in stems}
    except Exception:
        log.exception("No se pudieron subir las pistas de %s al Volume; se quedan en disco", job_id)
        return locales
    finally:
        for flac in flacs:
            flac.unlink(missing_ok=True)


def asegurar(job_id: str, stem: str, destino: Path) -> bool:
    """Deja la pista en `destino` (WAV), bajándola del Volume si no está en disco."""
    if destino.exists():
        return True
    if not activo():
        return False
    with _bajando_lock:
        candado = _bajando.setdefault(destino, threading.Lock())
    with candado:
        if destino.exists():  # otro hilo la bajó mientras esperábamos
            return True
        destino.parent.mkdir(parents=True, exist_ok=True)
        flac = destino.with_name(f"{destino.stem}.{uuid.uuid4().hex}.bajar.flac")
        tmp = destino.with_name(f"{destino.name}.{uuid.uuid4().hex}.part")
        try:
            with open(flac, "wb") as f:
                _vol().read_file_into_fileobj(_clave(job_id, stem), f)
            _ffmpeg(flac, tmp, ["-c:a", "pcm_s16le"], "wav")
            media._publish(tmp, destino)
            log.info("Pista %s de %s bajada del Volume", stem, job_id)
            return True
        except FileNotFoundError:
            log.warning("La pista %s de %s no está en el Volume", stem, job_id)
            return False
        except Exception:
            log.exception("No se pudo bajar la pista %s de %s del Volume", stem, job_id)
            return False
        finally:
            flac.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
            with _bajando_lock:
                _bajando.pop(destino, None)


def borrar(job_id: str) -> None:
    """Borra las pistas del trabajo en el Volume (si no hay, no pasa nada)."""
    if not activo():
        return
    try:
        _vol().remove_file(job_id, recursive=True)
    except FileNotFoundError:
        pass
    except Exception:
        log.exception("No se pudieron borrar las pistas de %s del Volume", job_id)


def listar() -> List[Tuple[str, float]]:
    """Carpetas de trabajos en el Volume: (id, fecha de modificación en segundos)."""
    if not activo():
        return []
    try:
        return [(Path(e.path).name, float(e.mtime)) for e in _vol().listdir("/")]
    except Exception:
        log.exception("No se pudo listar el Volume")
        return []


def _reiniciar_para_pruebas(volumen: Optional[object] = None) -> None:
    """Las pruebas ponen aquí un Volume falso."""
    global _volumen
    _volumen = volumen
