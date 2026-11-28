"""Cabeceras de seguridad para todas las respuestas.

La Content-Security-Policy solo deja correr scripts de esta página, del CDN de
`motion` y los <script> en línea que ya están en los HTML (por su hash, que se
calcula al arrancar). Un script que alguien lograra inyectar no correría.
"""
import base64
import hashlib
import re
import secrets
from pathlib import Path
from typing import Iterable, Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from . import config

_SCRIPT_EN_LINEA = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)


# Formulario de tarjeta de Mercado Pago (Card Payment Brick). Solo los hosts exactos que usa, sin comodines
# (se midieron abriendo /planes.html con la consola: ver tests/test_seguridad.py).
MP_SCRIPTS = "https://sdk.mercadopago.com https://http2.mlstatic.com"
MP_CONEXIONES = (
    "https://api.mercadopago.com https://api.mercadolibre.com "
    "https://secure-fields.mercadopago.com https://http2.mlstatic.com"
)
MP_MARCOS = "https://secure-fields.mercadopago.com"
# El script antifraude del SDK de Mercado Pago manda la huella del dispositivo con imágenes (pixeles) a estos
# hosts exactos. Solo se permiten en las páginas que cargan el formulario de tarjeta.
MP_IMAGENES = "https://www.mercadolibre.com https://www.mercadolivre.com"

# Páginas que cargan el formulario de tarjeta (las que incluyen account.js)
_CARGA_EL_FORMULARIO = "account.js"
_ETIQUETA_SCRIPT = re.compile(r"<script\b", re.I)


def hashes_de_scripts(carpeta: Path) -> list:
    hashes = set()
    for html in carpeta.glob("*.html"):
        for codigo in _SCRIPT_EN_LINEA.findall(html.read_text(encoding="utf-8")):
            digest = base64.b64encode(hashlib.sha256(codigo.encode()).digest()).decode()
            hashes.add(f"'sha256-{digest}'")
    return sorted(hashes)


def politica(hashes: Iterable[str], nonce: Optional[str] = None) -> str:
    """Con `nonce` es la política de las páginas con el formulario de tarjeta: solo corren los <script> que
    llevan el nonce de esa respuesta y los que ellos mismos cargan ('strict-dynamic'), que incluye el script
    antifraude que el SDK de Mercado Pago inyecta en línea (su contenido cambia en cada carga: no se puede
    permitir por hash). Sin 'unsafe-inline'. Los hosts y hashes quedan como respaldo para navegadores viejos
    que no entienden 'strict-dynamic' (los modernos los ignoran)."""
    scripts = f"script-src 'self' https://cdn.jsdelivr.net {MP_SCRIPTS} {' '.join(hashes)}".strip()
    if nonce:
        scripts = f"script-src 'nonce-{nonce}' 'strict-dynamic' " + scripts.split("script-src ", 1)[1]
    return "; ".join([
        "default-src 'self'",
        scripts,
        # El front pone estilos desde JS (style="..."): por eso 'unsafe-inline' solo en estilos
        "style-src 'self' 'unsafe-inline' https://api.fontshare.com",
        "font-src 'self' https://cdn.fontshare.com",
        f"img-src 'self' data: blob:{' ' + MP_IMAGENES if nonce else ''}",
        "media-src 'self' blob:",
        f"connect-src 'self' https://cdn.jsdelivr.net {MP_CONEXIONES}",
        f"frame-src 'self' {MP_MARCOS}",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


class CabecerasSeguridad(BaseHTTPMiddleware):
    def __init__(self, app, carpeta_front: Path) -> None:
        super().__init__(app)
        self.hashes = hashes_de_scripts(carpeta_front) if carpeta_front.is_dir() else []
        self.csp = politica(self.hashes)
        self.https = config.PUBLIC_URL.startswith("https://")

    async def dispatch(self, request: Request, call_next):
        if request.method == "GET" and not request.url.path.startswith(("/auth", "/suscripcion", "/trabajos", "/admin")):
            # Las páginas con nonce cambian en cada respuesta: que nunca se conteste "304 sin cambios"
            request.scope["headers"] = [
                (k, v) for k, v in request.scope["headers"] if k not in (b"if-none-match", b"if-modified-since")
            ]
        respuesta = await call_next(request)
        if respuesta.status_code == 200 and respuesta.headers.get("content-type", "").startswith("text/html"):
            respuesta = await self._con_nonce(respuesta)
        h = respuesta.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        h.setdefault("Content-Security-Policy", self.csp)
        if self.https or request.url.scheme == "https":
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        # Las respuestas con datos de la cuenta no se guardan en caché compartida
        if request.url.path.startswith(("/auth", "/suscripcion", "/trabajos", "/admin")) and "cache-control" not in h:
            h["Cache-Control"] = "no-store"
        # Las páginas se revisan en cada visita (así un cambio se ve sin recargar a la fuerza);
        # CSS y JS llevan ?v= y sí se guardan.
        elif (request.url.path.endswith(".html") or request.url.path.endswith("/")) and "cache-control" not in h:
            h["Cache-Control"] = "no-cache"
        return respuesta

    async def _con_nonce(self, respuesta):
        """Páginas con el formulario de tarjeta: un nonce nuevo en cada <script> y en la política."""
        cuerpo = b"".join([trozo async for trozo in respuesta.body_iterator])
        cabeceras = {k: v for k, v in respuesta.headers.items() if k.lower() not in ("content-length", "etag", "last-modified")}
        texto = cuerpo.decode("utf-8", errors="replace")
        if _CARGA_EL_FORMULARIO not in texto:
            return Response(cuerpo, status_code=200, headers=cabeceras)
        nonce = secrets.token_urlsafe(18)
        texto = _ETIQUETA_SCRIPT.sub(f'<script nonce="{nonce}"', texto)
        cabeceras["Content-Security-Policy"] = politica(self.hashes, nonce)
        cabeceras["Cache-Control"] = "no-store"
        return Response(texto.encode("utf-8"), status_code=200, headers=cabeceras)
