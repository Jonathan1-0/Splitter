"""Cliente mínimo de la API de Mercado Pago (urllib, igual que correo.py). Nunca imprime el token."""
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from .. import config

log = logging.getLogger("splitter.mercadopago")

API = "https://api.mercadopago.com"
TIMEOUT = 15


class ErrorMP(Exception):
    """Mercado Pago respondió con error o no se pudo hablar con él."""

    def __init__(self, mensaje: str, estado: int = 0, codigo: str = ""):
        super().__init__(mensaje)
        self.estado = estado
        self.codigo = codigo  # p. ej. CC_VAL_433 (tarjeta rechazada al validarla)

    @property
    def tarjeta_rechazada(self) -> bool:
        return "CC_VAL" in self.codigo or "CC_VAL" in str(self)


def _llamar(metodo: str, ruta: str, cuerpo: Optional[dict] = None, consulta: Optional[dict] = None) -> dict:
    if not config.MP_ACCESS_TOKEN:
        raise ErrorMP("Falta MP_ACCESS_TOKEN.")
    url = API + ruta + (f"?{urllib.parse.urlencode(consulta)}" if consulta else "")
    cabeceras = {
        "Authorization": f"Bearer {config.MP_ACCESS_TOKEN}",
        "Content-Type": "application/json",
        "User-Agent": "splitter/1.0",
    }
    if metodo == "POST":
        cabeceras["X-Idempotency-Key"] = uuid.uuid4().hex
    datos = json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None
    peticion = urllib.request.Request(url, data=datos, headers=cabeceras, method=metodo)
    try:
        with urllib.request.urlopen(peticion, timeout=TIMEOUT) as respuesta:
            texto = respuesta.read()
    except urllib.error.HTTPError as e:
        try:
            error = json.loads(e.read() or b"{}")
        except ValueError:
            error = {}
        causas = error.get("cause") or []
        codigo = ",".join(str(c.get("code", "")) for c in causas if isinstance(c, dict))
        detalle = " ".join(
            str(x) for x in (error.get("message"), codigo, " ".join(str(c.get("description", "")) for c in causas if isinstance(c, dict))) if x
        )
        raise ErrorMP(f"Mercado Pago respondió {e.code} en {metodo} {ruta}: {detalle}".strip(), e.code, codigo) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ErrorMP(f"No se pudo hablar con Mercado Pago ({metodo} {ruta}): {type(e).__name__}") from None
    try:
        return json.loads(texto or b"{}")
    except ValueError:
        raise ErrorMP(f"Respuesta inválida de Mercado Pago en {metodo} {ruta}") from None


def fecha_mp(desplazamiento: timedelta = timedelta()) -> str:
    """Fecha en el formato que acepta Mercado Pago: YYYY-MM-DDTHH:MM:SS.000-05:00."""
    ahora = datetime.now(timezone(timedelta(hours=-5))) + desplazamiento
    return ahora.strftime("%Y-%m-%dT%H:%M:%S.000-05:00")


def crear_suscripcion(correo: str, card_token_id: str, monto, razon: str, back_url: str) -> dict:
    """Crea la suscripción mensual. Con start_date a 1 minuto, Mercado Pago cobra el primer mes al crearla."""
    return _llamar("POST", "/preapproval", {
        "reason": razon,
        "payer_email": config.MP_PAYER_EMAIL or correo,
        "card_token_id": card_token_id,
        "back_url": back_url,
        "status": "authorized",
        "auto_recurring": {
            "frequency": 1,
            "frequency_type": "months",
            "transaction_amount": float(monto),
            "currency_id": "MXN",
            "start_date": fecha_mp(timedelta(minutes=1)),
        },
    })


def consultar_suscripcion(preapproval_id: str) -> dict:
    return _llamar("GET", f"/preapproval/{urllib.parse.quote(preapproval_id, safe='')}")


def pausar(preapproval_id: str) -> dict:
    return _llamar("PUT", f"/preapproval/{urllib.parse.quote(preapproval_id, safe='')}", {"status": "paused"})


def reactivar(preapproval_id: str) -> dict:
    """Reactiva sin cobro nuevo; el siguiente cobro sigue en su fecha."""
    return _llamar("PUT", f"/preapproval/{urllib.parse.quote(preapproval_id, safe='')}", {"status": "authorized"})


def cambiar_tarjeta(preapproval_id: str, card_token_id: str) -> dict:
    return _llamar(
        "PUT", f"/preapproval/{urllib.parse.quote(preapproval_id, safe='')}",
        {"card_token_id": card_token_id, "status": "authorized"},
    )


def buscar_cobros(preapproval_id: str) -> List[dict]:
    """Cobros de la suscripción. Aparecen unos segundos después de crearla."""
    return _llamar("GET", "/authorized_payments/search", consulta={"preapproval_id": preapproval_id}).get("results") or []


def consultar_cobro(authorized_payment_id: str) -> dict:
    return _llamar("GET", f"/authorized_payments/{urllib.parse.quote(str(authorized_payment_id), safe='')}")


def consultar_pago(payment_id: str) -> dict:
    return _llamar("GET", f"/v1/payments/{urllib.parse.quote(str(payment_id), safe='')}")
