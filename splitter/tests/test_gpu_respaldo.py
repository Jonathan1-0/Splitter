"""GPU de respaldo para Pro y calentar la GPU (Modal simulado: ninguna prueba toca la red)."""
import queue
import time
import uuid

import pytest

from app import config, engine as motor
from app.engine import ModalEngine, SeparationError


class _Cola:
    def __init__(self):
        self.q = queue.Queue()

    def get(self, block=False):
        try:
            return self.q.get(block=block)
        except queue.Empty:
            return None


class _Llamada:
    """Una llamada de Modal: empieza (manda avance) a los `arranca` segundos y termina a los `termina`."""

    def __init__(self, cola, arranca=None, termina=None, falla=False):
        self.cola, self.arranca, self.termina, self.falla = cola, arranca, termina, falla
        self.inicio = time.monotonic()
        self.cancelada = False
        self.avisado = False

    def _t(self):
        return time.monotonic() - self.inicio

    def get(self, timeout=0):
        if self.falla:
            raise RuntimeError("se cayó el contenedor")
        if not self.cancelada and self.arranca is not None and self._t() >= self.arranca and not self.avisado:
            self.avisado = True
            self.cola.q.put({"value": 0.0})
        if not self.cancelada and self.termina is not None and self._t() >= self.termina:
            return {"stems": ["vocals"], "quien": id(self)}
        time.sleep(min(timeout, 0.02))
        raise TimeoutError()

    def cancel(self):
        self.cancelada = True


@pytest.fixture
def rapido(monkeypatch):
    monkeypatch.setattr(config, "MODAL_RESPALDO_SEGUNDOS", 0.2)
    monkeypatch.setattr(config, "MODAL_START_MINUTES", 1)


def _motor():
    return ModalEngine.__new__(ModalEngine)


def test_pro_sin_gpu_usa_la_de_respaldo_y_cancela_la_lenta(rapido):
    cola_pro, cola_resp = _Cola(), _Cola()
    lenta = _Llamada(cola_pro)  # la L40S nunca arranca
    respaldo = _Llamada(cola_resp, arranca=0.0, termina=0.1)
    resultado, app = _motor()._wait(lenta, cola_pro, "pro", "2stem", lambda v: None, 0.95,
                                    lambda: (respaldo, cola_resp, "gratis"))
    assert app == "gratis" and resultado["quien"] == id(respaldo)
    assert lenta.cancelada and not respaldo.cancelada


def test_pro_que_arranca_a_tiempo_no_lanza_respaldo(rapido):
    cola = _Cola()
    llamada = _Llamada(cola, arranca=0.0, termina=0.4)
    lanzados = []
    resultado, app = _motor()._wait(llamada, cola, "pro", "2stem", lambda v: None, 0.95,
                                    lambda: lanzados.append(1) or (_Llamada(_Cola()), _Cola(), "gratis"))
    assert app == "pro" and lanzados == []


def test_si_la_pro_arranca_despues_del_respaldo_gana_la_primera(rapido):
    cola_pro, cola_resp = _Cola(), _Cola()
    pro = _Llamada(cola_pro, arranca=0.3, termina=0.5)  # arranca después de lanzar el respaldo
    respaldo = _Llamada(cola_resp, arranca=0.5, termina=0.7)
    resultado, app = _motor()._wait(pro, cola_pro, "pro", "2stem", lambda v: None, 0.95,
                                    lambda: (respaldo, cola_resp, "gratis"))
    assert app == "pro" and respaldo.cancelada


def test_si_la_pro_falla_sigue_el_respaldo(rapido):
    cola_pro, cola_resp = _Cola(), _Cola()
    pro = _Llamada(cola_pro)
    respaldo = _Llamada(cola_resp, arranca=0.0, termina=0.1)

    def lanzar():
        pro.falla = True
        return respaldo, cola_resp, "gratis"

    _, app = _motor()._wait(pro, cola_pro, "pro", "2stem", lambda v: None, 0.95, lanzar)
    assert app == "gratis"


def test_sin_ninguna_gpu_se_cancelan_las_dos(monkeypatch):
    monkeypatch.setattr(config, "MODAL_RESPALDO_SEGUNDOS", 0.1)
    monkeypatch.setattr(config, "MODAL_START_MINUTES", 1)
    reloj = [time.monotonic()]
    monkeypatch.setattr(motor.time, "monotonic", lambda: reloj[0])
    cola_pro, cola_resp = _Cola(), _Cola()
    pro, respaldo = _Llamada(cola_pro), _Llamada(cola_resp)
    original = _Llamada.get

    def avanza(self, timeout=0):
        reloj[0] += 5  # cada consulta avanza 5 s: llega al límite de 1 minuto rápido
        return original(self, timeout)

    monkeypatch.setattr(_Llamada, "get", avanza)
    with pytest.raises(SeparationError):
        _motor()._wait(pro, cola_pro, "pro", "2stem", lambda v: None, 0.95, lambda: (respaldo, cola_resp, "gratis"))
    assert pro.cancelada and respaldo.cancelada


# ---------- Calentar la GPU ----------
def test_calentar_solo_para_pro(cliente, mp, monkeypatch):
    from app import main

    from .conftest import hacer_pro, registrar

    llamadas = []
    monkeypatch.setattr(main.engine, "calentar", lambda preset: llamadas.append(preset), raising=False)
    monkeypatch.setattr(main, "_calentados", main.RateLimiter(1, 90))

    email = f"gpu_{uuid.uuid4().hex[:8]}@example.com"
    registrar(cliente, json={"email": email, "nombre": "Gpu", "password": "clave-segura-1"})
    token = cliente.post("/auth/login", json={"email": email, "password": "clave-segura-1"}).cookies["splitter_sesion"]
    cab = {"Authorization": f"Bearer {token}"}

    assert cliente.post("/api/gpu/calentar", data={"preset": "2stem"}).json() == {"calentando": False}  # invitado
    assert cliente.post("/api/gpu/calentar", data={"preset": "2stem"}, headers=cab).json() == {"calentando": False}  # gratis
    hacer_pro(cliente, cab, mp)
    assert cliente.post("/api/gpu/calentar", data={"preset": "2stem"}, headers=cab).json() == {"calentando": True}
    # Una vez por minuto y medio: no enciende GPUs de más
    assert cliente.post("/api/gpu/calentar", data={"preset": "2stem"}, headers=cab).json() == {"calentando": False}
    assert cliente.post("/api/gpu/calentar", data={"preset": "nada"}, headers=cab).status_code == 400
    time.sleep(0.1)
    assert llamadas == ["2stem"]
