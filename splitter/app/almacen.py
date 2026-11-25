"""Dónde se guardan las pistas terminadas: un Volume de Modal (SPLITTER_VOLUMEN).

Render gratis tiene muy poca CPU (convertir 10 s de audio a MP3 tarda ~19 s) y su disco se borra
en cada deploy o reinicio. Por eso todo el trabajo con audio pasa en Modal:
  - el contenedor de la GPU deja en el Volume cada pista en FLAC y su vista previa en MP3;
  - la función `convertir` de Modal (solo CPU) hace las descargas en otros formatos y los ZIP;
  - este servidor solo trae del Volume el archivo ya listo y lo guarda en disco como caché.
Con SPLITTER_VOLUMEN vacío (el motor de prueba) todo se queda en el disco, como antes.

Carpetas en el Volume: "<trabajo>/" para las cuentas e "invitados/<trabajo>/" para quien no
inició sesión (no están en la base, así que se limpian aparte).
En la base, ruta_archivo de una pista es "modal:<volumen>/<trabajo>/<pista>.flac".
"""
from __future__ import annotations

import logging
import threading
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import config, media

log = logging.getLogger("splitter.almacen")

PREFIJO = "modal:"
INVITADOS = "invitados"

_volumen = None
_funciones: Dict[str, object] = {}
_lock = threading.Lock()
# Un candado por archivo: la vista previa y la descarga pueden pedir la misma pista a la vez
_trayendo: Dict[Path, threading.Lock] = {}


def activo() -> bool:
    return bool(config.VOLUMEN)


def _vol():
    """El Volume de Modal (se crea la primera vez)."""
    global _volumen
    with _lock:
        if _volumen is None:
            import modal

            _volumen = modal.Volume.from_name(config.VOLUMEN, create_if_missing=True)
        return _volumen


def _funcion(nombre: str):
    """Una función de la app de Modal (convertir, empaquetar)."""
    with _lock:
        if nombre not in _funciones:
            import modal

            _funciones[nombre] = modal.Function.from_name(config.MODAL_APP, nombre)
        return _funciones[nombre]


def carpeta(job_id: str, invitado: bool) -> str:
    return f"{INVITADOS}/{job_id}" if invitado else job_id


def ruta(carpeta_: str, stem: str) -> str:
    """Lo que va en ruta_archivo."""
    return f"{PREFIJO}{config.VOLUMEN}/{carpeta_}/{stem}.flac"


def es_remota(ruta_archivo: str) -> bool:
    return ruta_archivo.startswith(PREFIJO)


def traer(carpeta_: str, nombre: str, destino: Path) -> bool:
    """Deja en `destino` el archivo `carpeta/nombre` del Volume. False si no está."""
    if destino.exists():
        return True
    with _lock:
        candado = _trayendo.setdefault(destino, threading.Lock())
    with candado:
        if destino.exists():  # otro hilo lo trajo mientras esperábamos
            return True
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_name(f"{destino.name}.{uuid.uuid4().hex}.part")
        try:
            with open(tmp, "wb") as f:
                _vol().read_file_into_fileobj(f"{carpeta_}/{nombre}", f)
            media._publish(tmp, destino)
            return True
        except FileNotFoundError:
            return False
        finally:
            tmp.unlink(missing_ok=True)
            with _lock:
                _trayendo.pop(destino, None)


def convertir(carpeta_: str, stem: str, formato: str) -> None:
    """Pide a Modal que deje en el Volume la pista en `formato` ("preview" = MP3 para escuchar)."""
    try:
        _funcion("convertir").remote(carpeta_, stem, formato)
    except FileNotFoundError:
        raise
    except Exception as exc:
        log.exception("Modal no pudo convertir %s/%s a %s", carpeta_, stem, formato)
        raise RuntimeError("No se pudo preparar el archivo. Intenta de nuevo en un momento.") from exc


def empaquetar(carpeta_: str, stems: List[str], formato: str, nombre_base: str) -> str:
    """Pide a Modal el ZIP con las pistas; devuelve su nombre dentro de la carpeta."""
    try:
        return _funcion("empaquetar").remote(carpeta_, stems, formato, nombre_base)
    except Exception as exc:
        log.exception("Modal no pudo armar el ZIP de %s en %s", carpeta_, formato)
        raise RuntimeError("No se pudo preparar el ZIP. Intenta de nuevo en un momento.") from exc


def borrar(carpeta_: str) -> None:
    """Borra la carpeta del trabajo en el Volume (si no hay, no pasa nada)."""
    if not activo():
        return
    try:
        _vol().remove_file(carpeta_, recursive=True)
    except FileNotFoundError:
        pass
    except Exception:
        log.exception("No se pudo borrar %s del Volume", carpeta_)


def listar(ruta_: str = "/") -> List[Tuple[str, float]]:
    """Carpetas dentro de `ruta_` en el Volume: (nombre, fecha de modificación en segundos)."""
    if not activo():
        return []
    try:
        return [(Path(e.path).name, float(e.mtime)) for e in _vol().listdir(ruta_)]
    except Exception as exc:
        # listdir de una carpeta que no existe lanza modal.exception.NotFoundError
        if not isinstance(exc, FileNotFoundError) and type(exc).__name__ != "NotFoundError":
            log.exception("No se pudo listar %s en el Volume", ruta_)
        return []


def _reiniciar_para_pruebas(volumen: Optional[object] = None, funciones: Optional[Dict[str, object]] = None) -> None:
    """Las pruebas ponen aquí un Volume y funciones falsas."""
    global _volumen, _funciones
    _volumen = volumen
    _funciones = dict(funciones or {})
