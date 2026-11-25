"""Conversión de formatos con ffmpeg y empaquetado en ZIP."""
from __future__ import annotations

import logging
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path
from typing import Dict, List

from . import config

log = logging.getLogger("splitter.media")

_CODEC_ARGS = {
    "wav": ["-c:a", "pcm_s16le"],
    "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"],
    "flac": ["-c:a", "flac"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "7"],
    "m4a": ["-c:a", "aac", "-b:a", "256k"],
}


def _tmp_path(dst: Path) -> Path:
    """Archivo temporal único."""
    return dst.with_name(f"{dst.name}.{uuid.uuid4().hex}.part")


def _publish(tmp: Path, dst: Path) -> None:
    """Mueve el temporal a su lugar."""
    try:
        tmp.replace(dst)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        if not dst.exists():
            raise


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def ffprobe_available() -> bool:
    return shutil.which("ffprobe") is not None


def audio_duration(path: Path) -> float:
    """Duración en segundos."""
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    try:
        seconds = float(proc.stdout.strip())
    except ValueError:
        raise ValueError(proc.stderr.strip()[:200] or "sin pista de audio") from None
    if proc.returncode != 0 or seconds <= 0:
        raise ValueError(proc.stderr.strip()[:200] or "duración inválida")
    return seconds


def convertir_archivo(src: Path, dst: Path, fmt: str, *, preview: bool = False) -> Path:
    """Convierte `src` (WAV o FLAC) a `dst` en el formato pedido. Si ya existe, no lo repite."""
    fmt = fmt.lower()
    if fmt not in config.OUTPUT_FORMATS:
        raise ValueError(f"Formato no soportado: {fmt}")
    args = ["-c:a", "libmp3lame", "-b:a", config.PREVIEW_BITRATE] if preview else _CODEC_ARGS[fmt]
    if dst.exists() and dst.stat().st_size > 0:
        return dst
    if not ffmpeg_available():
        raise RuntimeError("ffmpeg no está instalado en el servidor.")

    tmp = _tmp_path(dst)
    formato = "ipod" if fmt == "m4a" else fmt
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", *args, "-f", formato, str(tmp)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg falló: {proc.stderr.strip()[:200]}")
    _publish(tmp, dst)
    return dst


def convert(src: Path, fmt: str, *, preview: bool = False) -> Path:
    """Convierte el WAV al formato pedido y lo deja guardado junto a él."""
    if preview:
        return convertir_archivo(src, src.with_name(f"{src.stem}.preview.mp3"), "mp3", preview=True)
    if fmt.lower() == "wav" and fmt.lower() in config.OUTPUT_FORMATS:
        return src
    return convertir_archivo(src, src.with_suffix(f".{fmt.lower()}"), fmt)


def restar(original: Path, quitar: Path, dst: Path) -> Path:
    """Guarda en dst el original menos la pista `quitar` (lo que el modelo quitó), en WAV estéreo de 44.1 kHz."""
    if not ffmpeg_available():
        raise RuntimeError("ffmpeg no está instalado en el servidor.")
    fmt = "aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo"
    filtro = f"[0:a]{fmt}[o];[1:a]{fmt}[q];[o][q]amerge=inputs=2,pan=stereo|c0=c0-c2|c1=c1-c3[out]"
    tmp = _tmp_path(dst)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(original), "-i", str(quitar),
           "-filter_complex", filtro, "-map", "[out]", "-c:a", "pcm_s16le", "-f", "wav", str(tmp)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg falló: {proc.stderr.strip()[:200]}")
    _publish(tmp, dst)
    return dst


def pistas_pedidas(preset: str, files: Dict[str, Path], wanted: List[str], original: Path, out_dir: Path) -> Dict[str, Path]:
    """Solo las pistas que pidió el usuario (borra las demás) y, si el preset la tiene,
    la pista para comparar (el original menos la pista limpia)."""
    keep = {s: p for s, p in files.items() if s in wanted}
    for s, p in files.items():
        if s not in keep:
            p.unlink(missing_ok=True)
    comparar = config.PRESETS[preset].get("pista_comparar")
    if comparar and comparar["de"] in keep:
        try:
            keep[comparar["stem"]] = restar(original, keep[comparar["de"]], out_dir / f"{comparar['stem']}.wav")
        except Exception:  # sin la pista de comparar el trabajo sigue sirviendo
            log.exception("No se pudo crear la pista %s", comparar["stem"])
    return keep


def build_zip(stems: Dict[str, Path], fmt: str, base_name: str, dest_dir: Path) -> Path:
    zip_path = dest_dir / f"all.{fmt}.zip"
    if zip_path.exists():
        return zip_path
    tmp = _tmp_path(zip_path)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
            for stem, wav in stems.items():
                if stem in config.SOLO_ESCUCHA:
                    continue
                out = convert(wav, fmt)
                zf.write(out, arcname=f"{base_name} - {stem}.{fmt}")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _publish(tmp, zip_path)
    return zip_path
