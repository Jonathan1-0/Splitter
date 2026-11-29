"""Preparación de las pruebas: motor simulado y base SQLite temporal."""
import itertools
import math
import os
import struct
import tempfile
import uuid
import wave
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="splitter_pruebas_"))
# Se ponen antes de importar la app
os.environ["SPLITTER_ENGINE"] = "fake"
os.environ["SPLITTER_DATA_DIR"] = str(_TMP / "data")
# SQLite por defecto; SPLITTER_TEST_DATABASE_URL corre las pruebas en otra base (vacía, se llena aquí)
os.environ["DATABASE_URL"] = os.getenv("SPLITTER_TEST_DATABASE_URL") or f"sqlite:///{_TMP / 'pruebas.db'}"
os.environ["DB_SSL_CA"] = ""  # vacía, no borrada: si no, load_dotenv la toma de .env
# Las pruebas crean muchas cuentas desde la misma IP; los límites se prueban aparte
for _limite in ("LOGIN_POR_IP", "LOGIN_FALLOS_POR_CUENTA", "REGISTROS_POR_IP", "CORREOS_POR_CUENTA", "PAGOS_POR_CUENTA"):
    os.environ[f"SPLITTER_{_limite}"] = "100000"
# Vacía (no borrada): si se borra, load_dotenv la vuelve a tomar de .env y las pruebas mandarían correos reales
os.environ["SPLITTER_SMTP_USER"] = ""
os.environ["SPLITTER_SMTP_PASSWORD"] = ""
# Igual con las claves de Google y Facebook de .env: las pruebas usan las suyas
for _clave in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "FACEBOOK_APP_ID", "FACEBOOK_APP_SECRET", "CONTACTO_EMAIL", "PUBLIC_URL"):
    os.environ[f"SPLITTER_{_clave}"] = ""
os.environ.pop("SPLITTER_SENTRY_DSN", None)
# Cuenta de administrador de prueba (no la de .env)
os.environ["SPLITTER_ADMIN_EMAIL"] = "admin@pruebas.com"
os.environ["SPLITTER_ADMIN_PASSWORD"] = "admin-pruebas-1"
# Mercado Pago: las pruebas nunca usan las credenciales de .env ni llaman a la red (ver el fixture mp)
for _clave in ("MP_ACCESS_TOKEN", "MP_PUBLIC_KEY", "MP_WEBHOOK_SECRET", "SPLITTER_PAGOS_ACTIVOS"):
    os.environ[_clave] = ""

# Llave de prueba para cifrar los datos de pago (no la de producción)
os.environ["SPLITTER_CLAVE_PAGOS"] = "c3BsaXR0ZXItcHJ1ZWJhcy1sbGF2ZS1kZS0zMi1ieXQ="

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


class _Cliente(TestClient):
    """No guarda la cookie de sesión entre peticiones: cada prueba dice con qué cuenta entra
    (Authorization o la cookie a mano). Las demás cookies (estado de Google) sí se guardan."""

    def request(self, *args, **kwargs):
        self.cookies.delete("splitter_sesion")
        return super().request(*args, **kwargs)


@pytest.fixture(scope="session")
def cliente():
    """Cliente de pruebas; al entrar arranca la app."""
    with _Cliente(app) as c:
        yield c


@pytest.fixture(scope="session")
def audio_wav() -> bytes:
    """Tono de 2 segundos en WAV."""
    ruta = _TMP / "tono.wav"
    with wave.open(str(ruta), "w") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(22050)
        f.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i * 0.05))) for i in range(22050 * 2)))
    return ruta.read_bytes()


def registrar(cliente, json):
    """Crea una cuenta como lo hace una persona: registro y luego el código que llega al correo.
    Devuelve la respuesta del registro (o la de error, si el registro falló)."""
    import re
    from unittest import mock

    capturado = {}

    def guardar(destino, asunto, *args, **kwargs):
        encontrado = re.search(r"Tu código de Splitter: (\d{6})", asunto)
        if encontrado:
            capturado["codigo"] = encontrado.group(1)

    with mock.patch("app.services.codigos.correo.enviar_aviso", side_effect=guardar):
        res = cliente.post("/auth/registro", json=json)
    if res.status_code == 201:
        confirmada = cliente.post("/auth/registro/confirmar", json={"pendiente": res.json()["pendiente"], "codigo": capturado["codigo"]})
        assert confirmada.status_code == 200, confirmada.text
    return res


# ---------- Mercado Pago simulado (sin red) ----------
_IDS = itertools.count(1)  # los ids de cobro no se repiten entre pruebas (la base se comparte)


class MercadoPagoFalso:
    """Imita lo justo de la API de Mercado Pago: suscripciones, cobros y su estado."""

    def __init__(self):
        self.suscripciones = {}  # id -> {"status", "next_payment_date", "cobros", "token"}
        self.llamadas = []  # (nombre, id)
        self.correos = []  # correo de pagador con el que se llamó a crear_suscripcion
        self.falla = {}  # nombre de función -> ErrorMP que debe lanzar
        self._n = 0

    # --- lo que llama la app (mismas firmas que services/mercadopago.py) ---
    def crear_suscripcion(self, correo, card_token_id, monto, razon, back_url):
        self._falla("crear_suscripcion")
        self.correos.append(correo)
        if card_token_id == "tok_rechazada":
            raise self._error(400, "CC_VAL_433", "Credit card validation has failed")
        self._n += 1
        id_ = f"pre{uuid.uuid4().hex[:24]}"  # únicos, como los de Mercado Pago: la base de pruebas se comparte
        self.suscripciones[id_] = {"status": "authorized", "token": card_token_id, "cobros": [],
                                   "next_payment_date": self._en_dias(30)}
        self.llamadas.append(("crear_suscripcion", id_))
        return {"id": id_, "status": "authorized", "next_payment_date": self.suscripciones[id_]["next_payment_date"]}

    def consultar_suscripcion(self, id_):
        s = self.suscripciones[id_]
        return {"id": id_, "status": s["status"], "next_payment_date": s["next_payment_date"],
                "auto_recurring": {"transaction_amount": 89}}

    def pausar(self, id_):
        self._falla("pausar")
        self.llamadas.append(("pausar", id_))
        self.suscripciones[id_]["status"] = "paused"
        return {}

    def reactivar(self, id_):
        self._falla("reactivar")
        self.llamadas.append(("reactivar", id_))
        self.suscripciones[id_]["status"] = "authorized"  # sin cobro nuevo ni cambio de fecha
        return {}

    def cambiar_tarjeta(self, id_, card_token_id):
        self._falla("cambiar_tarjeta")
        self.llamadas.append(("cambiar_tarjeta", id_))
        self.suscripciones[id_].update(status="authorized", token=card_token_id)
        return {}

    def buscar_cobros(self, id_):
        return list(self.suscripciones[id_]["cobros"])

    def consultar_cobro(self, cobro_id):
        for id_, s in self.suscripciones.items():
            for c in s["cobros"]:
                if str(c["id"]) == str(cobro_id):
                    return c
        raise self._error(404, "", "not found")

    def consultar_pago(self, payment_id):
        return {"payment_method_id": "visa", "card": {"last_four_digits": "0366"}}

    # --- lo que hacen las pruebas para simular al banco ---
    def cobrar(self, id_, resultado="approved", renovar=True):
        """Mercado Pago intenta un cobro. Si se aprueba y renovar, la próxima fecha avanza un mes."""
        s = self.suscripciones[id_]
        self._n = next(_IDS)
        s["cobros"].append({
            "id": 5000 + self._n, "preapproval_id": id_, "status": "processed" if resultado == "approved" else "recycling",
            "debit_date": self._en_dias(0), "transaction_amount": 89, "retry_attempt": 0,
            "payment": {"id": 9000 + self._n, "status": resultado},
        })
        if resultado == "approved" and renovar:
            s["next_payment_date"] = self._en_dias(30)
        return s["cobros"][-1]

    def ultima(self):
        return list(self.suscripciones)[-1]

    # --- apoyo ---
    @staticmethod
    def _en_dias(dias):
        from datetime import datetime, timedelta, timezone
        return (datetime.now(timezone(timedelta(hours=-5))) + timedelta(days=dias)).strftime("%Y-%m-%dT%H:%M:%S.000-05:00")

    @staticmethod
    def _error(estado, codigo, mensaje):
        from app.services import mercadopago
        return mercadopago.ErrorMP(f"{estado} {codigo} {mensaje}", estado, codigo)

    def _falla(self, nombre):
        if nombre in self.falla:
            raise self.falla[nombre]


WEBHOOK_SECRETO = "secreto-de-pruebas"


@pytest.fixture
def mp(monkeypatch):
    """Pagos activos y Mercado Pago simulado: nada sale a la red."""
    from app import config
    from app.services import mercadopago

    falso = MercadoPagoFalso()
    monkeypatch.setattr(config, "PAGOS_ACTIVOS", True)
    monkeypatch.setattr(config, "MP_PUBLIC_KEY", "APP_USR-publica-de-pruebas")
    monkeypatch.setattr(config, "MP_WEBHOOK_SECRET", WEBHOOK_SECRETO)
    for nombre in ("crear_suscripcion", "consultar_suscripcion", "pausar", "reactivar", "cambiar_tarjeta",
                   "buscar_cobros", "consultar_cobro", "consultar_pago"):
        monkeypatch.setattr(mercadopago, nombre, getattr(falso, nombre))
    return falso


def firmar_aviso(data_id, request_id="req-1", ts="1704908010", secreto=WEBHOOK_SECRETO):
    """Cabeceras de un aviso de Mercado Pago bien firmado."""
    import hashlib
    import hmac

    manifiesto = f"id:{data_id};request-id:{request_id};ts:{ts};"
    v1 = hmac.new(secreto.encode(), manifiesto.encode(), hashlib.sha256).hexdigest()
    return {"x-signature": f"ts={ts},v1={v1}", "x-request-id": request_id}


def hacer_pro(cliente, cab, mp, token="tok_buena"):
    """Contrata Pro como lo hace la página: manda el token, el banco cobra y se confirma. Devuelve el id de la suscripción."""
    res = cliente.post("/suscripcion/pro", json={"card_token_id": token}, headers=cab)
    assert res.status_code == 202, res.text
    id_ = mp.ultima()
    mp.cobrar(id_)
    confirmado = cliente.get("/suscripcion/confirmar", headers=cab)
    assert confirmado.status_code == 200 and confirmado.json()["estado"] == "activo", confirmado.text
    return id_
