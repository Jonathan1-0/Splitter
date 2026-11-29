"""Cifrado de los datos de pago guardados en la base (Fernet: AES-128-CBC + HMAC-SHA256).

La tarjeta completa nunca llega al servidor (la convierte en token el formulario de Mercado Pago).
Lo que sí se guarda, el id de la suscripción de Mercado Pago y los últimos 4 dígitos, va cifrado:
quien lea una copia de la base (un respaldo filtrado, una consulta de más) no ve esos datos.

Llave: SPLITTER_CLAVE_PAGOS (una o varias llaves Fernet separadas por comas; la primera cifra, todas
descifran, así se puede rotar). Sin ella se deriva de SPLITTER_SECRET_KEY. Sin ninguna de las dos los datos
se guardan sin cifrar (solo en desarrollo) y se avisa en el log.

Para buscar por un valor cifrado (el cifrado cambia en cada vez) se guarda aparte su huella: HMAC-SHA256.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
from typing import List, Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.types import String, TypeDecorator

from . import config

log = logging.getLogger("splitter.cifrado")

# Los tokens de Fernet empiezan con la versión 0x80, que en base64 es "gAAAAA"
_PREFIJO = "gAAAAA"


def _llaves() -> List[bytes]:
    propias = [k.strip() for k in os.getenv("SPLITTER_CLAVE_PAGOS", "").split(",") if k.strip()]
    if propias:
        return [k.encode() for k in propias]
    if config.SECRET_KEY:
        return [base64.urlsafe_b64encode(hashlib.sha256(b"splitter-pagos:" + config.SECRET_KEY.encode()).digest())]
    return []


_LLAVES = _llaves()
_FERNET: Optional[MultiFernet] = MultiFernet([Fernet(k) for k in _LLAVES]) if _LLAVES else None
# La huella usa la primera llave: si se rota, se recalculan las huellas con la migración de rotación
_CLAVE_HUELLA = hashlib.sha256(b"splitter-pagos-huella:" + _LLAVES[0]).digest() if _LLAVES else None
if _FERNET is None:
    log.warning("Sin SPLITTER_CLAVE_PAGOS ni SPLITTER_SECRET_KEY: los datos de pago se guardan SIN cifrar")


def activo() -> bool:
    return _FERNET is not None


def cifrar(texto: Optional[str]) -> Optional[str]:
    if texto is None or _FERNET is None or es_cifrado(texto):
        return texto
    return _FERNET.encrypt(texto.encode("utf-8")).decode("ascii")


def descifrar(valor: Optional[str]) -> Optional[str]:
    """Los valores viejos sin cifrar se devuelven tal cual."""
    if valor is None or not es_cifrado(valor):
        return valor
    if _FERNET is None:
        raise RuntimeError("Hay datos de pago cifrados en la base y falta SPLITTER_CLAVE_PAGOS para leerlos.")
    try:
        return _FERNET.decrypt(valor.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise RuntimeError("No se pudo descifrar un dato de pago: la llave SPLITTER_CLAVE_PAGOS no es la correcta.") from None


def es_cifrado(valor: str) -> bool:
    return isinstance(valor, str) and valor.startswith(_PREFIJO)


def huella(texto: Optional[str]) -> Optional[str]:
    """HMAC del valor en claro: sirve para buscarlo (WHERE token_hash = ...) sin descifrar toda la tabla."""
    if texto is None:
        return None
    if _CLAVE_HUELLA is None:
        return hashlib.sha256(texto.encode("utf-8")).hexdigest()
    return hmac.new(_CLAVE_HUELLA, texto.encode("utf-8"), hashlib.sha256).hexdigest()


class Cifrado(TypeDecorator):
    """Columna de texto que se guarda cifrada y se lee en claro (en el ORM y en select() de Core)."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return cifrar(value)

    def process_result_value(self, value, dialect):
        return descifrar(value)
