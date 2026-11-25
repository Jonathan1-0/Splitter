"""Pistas guardadas en el Volume de Modal (con un Volume falso en memoria)."""
import contextlib
import shutil
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import almacen, config
from app.database import SessionLocal, ahora_utc
from app.models.tablas import Resultado
from app.repositories import trabajos as repo

from .conftest import registrar
from .test_trabajos import _crear_trabajo, _esperar


class VolumeFalso:
    def __init__(self, falla_al_subir=False):
        self.archivos = {}  # "trabajo/pista.flac" -> bytes
        self.falla_al_subir = falla_al_subir

    @contextlib.contextmanager
    def batch_upload(self, force=False):
        lote = {}
        yield SimpleNamespace(put_file=lambda local, remoto: lote.__setitem__(remoto, Path(local).read_bytes()))
        if self.falla_al_subir:
            raise ConnectionError("Modal no responde")
        self.archivos.update(lote)

    def read_file_into_fileobj(self, ruta, f):
        if ruta not in self.archivos:
            raise FileNotFoundError(ruta)
        f.write(self.archivos[ruta])
        return len(self.archivos[ruta])

    def remove_file(self, ruta, recursive=False):
        borrar = [k for k in self.archivos if k.startswith(ruta.rstrip("/") + "/")]
        if not borrar:
            raise FileNotFoundError(ruta)
        for k in borrar:
            del self.archivos[k]

    def listdir(self, ruta):
        ids = {k.split("/", 1)[0] for k in self.archivos}
        return [SimpleNamespace(path=i, mtime=0) for i in ids]

    def de(self, job_id):
        return sorted(k.split("/", 1)[1] for k in self.archivos if k.startswith(job_id + "/"))


@pytest.fixture
def volumen(monkeypatch):
    falso = VolumeFalso()
    monkeypatch.setattr(config, "VOLUMEN", "splitter-pruebas")
    almacen._reiniciar_para_pruebas(falso)
    yield falso
    almacen._reiniciar_para_pruebas(None)


def _sesion(cliente) -> dict:
    email = f"vol_{uuid.uuid4().hex[:10]}@example.com"
    registrar(cliente, json={"email": email, "nombre": "Prueba", "password": "clave-segura-1"})
    token = cliente.post("/auth/login", json={"email": email, "password": "clave-segura-1"}).cookies["splitter_sesion"]
    return {"Authorization": f"Bearer {token}"}


def _trabajo_con_cuenta(cliente, audio_wav, cabecera):
    res = cliente.post(
        "/api/jobs", files={"file": ("cancion.wav", audio_wav, "audio/wav")}, data={"preset": "2stem"}, headers=cabecera
    )
    assert res.status_code == 202, res.text
    job_id = res.json()["id"]
    limite = time.time() + 60
    while time.time() < limite:
        datos = cliente.get(f"/api/jobs/{job_id}", headers=cabecera).json()
        if datos["status"] in ("done", "error"):
            assert datos["status"] == "done", datos
            return job_id
        time.sleep(0.3)
    raise AssertionError("El trabajo no terminó a tiempo")


def _rutas(job_id):
    with SessionLocal() as db:
        return {r.stem: r.ruta_archivo for r in db.query(Resultado).filter_by(trabajo_id=job_id)}


def test_pistas_se_suben_y_sobreviven_a_que_se_borre_el_disco(cliente, audio_wav, volumen):
    cabecera = _sesion(cliente)
    job_id = _trabajo_con_cuenta(cliente, audio_wav, cabecera)

    assert volumen.de(job_id) == ["instrumental.flac", "vocals.flac"]
    assert _rutas(job_id) == {
        "vocals": f"modal:splitter-pruebas/{job_id}/vocals.flac",
        "instrumental": f"modal:splitter-pruebas/{job_id}/instrumental.flac",
    }

    # Render reinicia: el disco queda vacío
    shutil.rmtree(config.DATA_DIR / job_id)

    assert cliente.get(f"/api/jobs/{job_id}/stems/vocals/preview", headers=cabecera).status_code == 200
    descarga = cliente.get(f"/api/jobs/{job_id}/stems/instrumental/download", params={"format": "mp3"}, headers=cabecera)
    assert descarga.status_code == 200 and len(descarga.content) > 0
    assert (config.DATA_DIR / job_id / "out" / "vocals.wav").exists()

    shutil.rmtree(config.DATA_DIR / job_id)
    zip_ = cliente.get(f"/api/jobs/{job_id}/download", headers=cabecera)
    assert zip_.status_code == 200 and zip_.content[:2] == b"PK"

    # Borrar el trabajo lo quita también del Volume
    assert cliente.delete(f"/api/jobs/{job_id}", headers=cabecera).status_code == 204
    assert volumen.de(job_id) == []


def test_si_falla_la_subida_se_queda_en_disco(cliente, audio_wav, volumen):
    volumen.falla_al_subir = True
    cabecera = _sesion(cliente)
    job_id = _trabajo_con_cuenta(cliente, audio_wav, cabecera)

    assert volumen.de(job_id) == []
    assert all(not almacen.es_remota(r) for r in _rutas(job_id).values())
    assert cliente.get(f"/api/jobs/{job_id}/stems/vocals/preview", headers=cabecera).status_code == 200


def test_sin_cuenta_no_se_sube(cliente, audio_wav, volumen):
    job_id = _crear_trabajo(cliente, audio_wav).json()["id"]
    assert _esperar(cliente, job_id)["status"] == "done"
    assert volumen.de(job_id) == []


def test_limpieza_borra_del_volumen_solo_lo_vencido_que_la_base_conoce(cliente, audio_wav, volumen):
    from app.main import manager

    cabecera = _sesion(cliente)
    vigente = _trabajo_con_cuenta(cliente, audio_wav, cabecera)
    borrado = _trabajo_con_cuenta(cliente, audio_wav, cabecera)
    # Borrado en la base pero sus pistas siguen en el Volume (por ejemplo, Modal falló al borrar)
    with SessionLocal() as db:
        repo.marcar_borrado(db, borrado, ahora_utc(), cancelado=False)
    ajeno = uuid.uuid4().hex  # de otra base: no se toca
    volumen.archivos[f"{ajeno}/vocals.flac"] = b"x"

    manager._limpiar_volumen(cutoff=time.time() + 1)

    assert volumen.de(vigente) == ["instrumental.flac", "vocals.flac"]
    assert volumen.de(borrado) == []
    assert volumen.de(ajeno) == ["vocals.flac"]
