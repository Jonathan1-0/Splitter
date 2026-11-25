"""Pistas guardadas en el Volume de Modal. El Volume es una carpeta temporal y las funciones
`convertir` y `empaquetar` de modal_app.py corren aquí mismo (con .local())."""
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

import modal_app
from app import almacen, config, media
from app.database import SessionLocal, ahora_utc
from app.engine import FakeEngine
from app.models.tablas import Resultado
from app.repositories import trabajos as repo

from .conftest import registrar
from .test_trabajos import _crear_trabajo, _esperar

# Las funciones de Modal corren aquí con .local() y avisan que no ven el Volume real (aquí es una carpeta)
pytestmark = pytest.mark.filterwarnings("ignore:.*executing locally:UserWarning")


class VolumeFalso:
    """Lo que usa app/almacen.py de modal.Volume, sobre una carpeta."""

    def __init__(self, raiz: Path):
        self.raiz = raiz
        self.lecturas = []

    def read_file_into_fileobj(self, ruta, f):
        p = self.raiz / ruta
        if not p.is_file():
            raise FileNotFoundError(ruta)
        self.lecturas.append(ruta)
        f.write(p.read_bytes())

    def remove_file(self, ruta, recursive=False):
        p = self.raiz / ruta
        if not p.exists():
            raise FileNotFoundError(ruta)
        shutil.rmtree(p)

    def listdir(self, ruta):
        p = self.raiz / ruta.lstrip("/")
        if not p.is_dir():
            raise FileNotFoundError(ruta)
        return [SimpleNamespace(path=str(h.relative_to(self.raiz)), mtime=0) for h in p.iterdir()]

    # Dentro de Modal
    def reload(self):
        pass

    def commit(self):
        pass

    def de(self, carpeta):
        p = self.raiz / carpeta
        return sorted(h.name for h in p.iterdir()) if p.is_dir() else []


class MotorConVolumen(FakeEngine):
    """Como la GPU de Modal: deja en el Volume las pistas pedidas en FLAC y su vista previa."""

    guarda_en_volumen = True

    def __init__(self, raiz: Path):
        self.raiz = raiz

    def separate(self, input_path, out_dir, preset, on_progress, prioritario=False, carpeta=None, wanted=None):
        files = super().separate(input_path, out_dir, preset, on_progress)
        keep = media.pistas_pedidas(preset, files, wanted, input_path, out_dir)
        destino = self.raiz / carpeta
        destino.mkdir(parents=True, exist_ok=True)
        for stem, wav in keep.items():
            media.convertir_archivo(wav, destino / f"{stem}.flac", "flac")
            media.convertir_archivo(wav, destino / f"{stem}.preview.mp3", "mp3", preview=True)
        # En Modal nada de esto queda en el disco del servidor web
        shutil.rmtree(out_dir, ignore_errors=True)
        return {stem: out_dir / f"{stem}.flac" for stem in keep}


class FuncionLocal:
    def __init__(self, funcion):
        self.funcion = funcion
        self.llamadas = []

    def remote(self, *args):
        self.llamadas.append(args)
        return self.funcion.local(*args)


@pytest.fixture
def volumen(monkeypatch):
    from app.main import manager

    raiz = Path(tempfile.mkdtemp(prefix="volumen_"))
    falso = VolumeFalso(raiz)
    funciones = {"convertir": FuncionLocal(modal_app.convertir), "empaquetar": FuncionLocal(modal_app.empaquetar)}
    monkeypatch.setattr(config, "VOLUMEN", "splitter-pruebas")
    monkeypatch.setattr(modal_app, "AUDIOS_DIR", str(raiz))
    monkeypatch.setattr(modal_app, "audios", falso)
    monkeypatch.setattr(manager, "engine", MotorConVolumen(raiz))
    almacen._reiniciar_para_pruebas(falso, funciones)
    falso.funciones = funciones
    yield falso
    almacen._reiniciar_para_pruebas()
    shutil.rmtree(raiz, ignore_errors=True)


def _sesion(cliente) -> dict:
    email = f"vol_{uuid.uuid4().hex[:10]}@example.com"
    registrar(cliente, json={"email": email, "nombre": "Prueba", "password": "clave-segura-1"})
    token = cliente.post("/auth/login", json={"email": email, "password": "clave-segura-1"}).cookies["splitter_sesion"]
    return {"Authorization": f"Bearer {token}"}


def _trabajo_con_cuenta(cliente, audio_wav, cabecera, preset="2stem"):
    res = cliente.post(
        "/api/jobs", files={"file": ("cancion.wav", audio_wav, "audio/wav")}, data={"preset": preset}, headers=cabecera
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


def test_escuchar_y_descargar_sin_convertir_en_el_servidor(cliente, audio_wav, volumen):
    cabecera = _sesion(cliente)
    job_id = _trabajo_con_cuenta(cliente, audio_wav, cabecera)

    assert volumen.de(job_id) == ["instrumental.flac", "instrumental.preview.mp3", "vocals.flac", "vocals.preview.mp3"]
    assert _rutas(job_id) == {
        "vocals": f"modal:splitter-pruebas/{job_id}/vocals.flac",
        "instrumental": f"modal:splitter-pruebas/{job_id}/instrumental.flac",
    }

    # La vista previa ya está hecha: solo se trae
    escuchar = cliente.get(f"/api/jobs/{job_id}/stems/vocals/preview", headers=cabecera)
    assert escuchar.status_code == 200 and escuchar.headers["content-type"] == "audio/mpeg"
    assert volumen.funciones["convertir"].llamadas == []

    # Otro formato: lo convierte Modal y queda en el Volume para la próxima
    url = f"/api/jobs/{job_id}/stems/instrumental/download"
    assert cliente.get(url, params={"format": "mp3", "prepare": 1}, headers=cabecera).json() == {"ready": True}
    descarga = cliente.get(url, params={"format": "mp3"}, headers=cabecera)
    assert descarga.status_code == 200 and len(descarga.content) > 0
    assert volumen.funciones["convertir"].llamadas == [(job_id, "instrumental", "mp3")]
    assert "instrumental.mp3" in volumen.de(job_id)

    # Render reinicia: el disco queda vacío y todo se vuelve a traer del Volume
    shutil.rmtree(config.DATA_DIR / job_id)
    assert cliente.get(f"/api/jobs/{job_id}/stems/vocals/preview", headers=cabecera).status_code == 200
    zip_ = cliente.get(f"/api/jobs/{job_id}/download", params={"format": "wav"}, headers=cabecera)
    assert zip_.status_code == 200 and zip_.content[:2] == b"PK"
    assert "all.wav.zip" in volumen.de(job_id)

    # Borrar el trabajo lo quita también del Volume
    assert cliente.delete(f"/api/jobs/{job_id}", headers=cabecera).status_code == 204
    assert volumen.de(job_id) == []


def test_pista_solo_para_escuchar_no_se_descarga_ni_va_en_el_zip(cliente, audio_wav, volumen):
    import io
    import zipfile

    cabecera = _sesion(cliente)
    job_id = _trabajo_con_cuenta(cliente, audio_wav, cabecera, preset="denoise")
    assert {"voice.flac", "noise.flac", "noise.preview.mp3"} <= set(volumen.de(job_id))
    assert cliente.get(f"/api/jobs/{job_id}/stems/noise/preview", headers=cabecera).status_code == 200
    assert cliente.get(f"/api/jobs/{job_id}/stems/noise/download", headers=cabecera).status_code == 403
    zip_ = cliente.get(f"/api/jobs/{job_id}/download", params={"format": "mp3"}, headers=cabecera)
    assert zipfile.ZipFile(io.BytesIO(zip_.content)).namelist() == ["cancion - voice.mp3"]


def test_trabajo_viejo_sin_vista_previa_la_pide_a_modal(cliente, audio_wav, volumen):
    cabecera = _sesion(cliente)
    job_id = _trabajo_con_cuenta(cliente, audio_wav, cabecera)
    # Como los que guardó la versión anterior: solo el FLAC
    (volumen.raiz / job_id / "vocals.preview.mp3").unlink()
    shutil.rmtree(config.DATA_DIR / job_id)

    assert cliente.get(f"/api/jobs/{job_id}/stems/vocals/preview", headers=cabecera).status_code == 200
    assert volumen.funciones["convertir"].llamadas == [(job_id, "vocals", "preview")]


def test_pista_que_ya_no_esta_en_el_volumen(cliente, audio_wav, volumen):
    cabecera = _sesion(cliente)
    job_id = _trabajo_con_cuenta(cliente, audio_wav, cabecera)
    shutil.rmtree(volumen.raiz / job_id)
    shutil.rmtree(config.DATA_DIR / job_id, ignore_errors=True)
    assert cliente.get(f"/api/jobs/{job_id}/stems/vocals/preview", headers=cabecera).status_code == 404


def test_invitados_van_en_su_carpeta_y_se_limpian(cliente, audio_wav, volumen):
    from app.main import manager

    job_id = _crear_trabajo(cliente, audio_wav).json()["id"]
    assert _esperar(cliente, job_id)["status"] == "done"
    assert volumen.de(f"invitados/{job_id}") == [
        "instrumental.flac", "instrumental.preview.mp3", "vocals.flac", "vocals.preview.mp3"
    ]
    assert cliente.get(f"/api/jobs/{job_id}/stems/vocals/preview").status_code == 200

    # Mientras el servidor lo tiene, no se borra; si se reinició (ya no lo tiene), sí
    manager._limpiar_volumen(cutoff=time.time() + 1)
    assert volumen.de(f"invitados/{job_id}") != []
    manager.jobs.pop(job_id)
    manager._limpiar_volumen(cutoff=time.time() + 1)
    assert volumen.de(f"invitados/{job_id}") == []


def test_limpieza_borra_del_volumen_solo_lo_vencido_que_la_base_conoce(cliente, audio_wav, volumen):
    from app.main import manager

    cabecera = _sesion(cliente)
    vigente = _trabajo_con_cuenta(cliente, audio_wav, cabecera)
    borrado = _trabajo_con_cuenta(cliente, audio_wav, cabecera)
    with SessionLocal() as db:
        repo.marcar_borrado(db, borrado, ahora_utc(), cancelado=False)
    ajeno = uuid.uuid4().hex  # de otra base: no se toca
    (volumen.raiz / ajeno).mkdir()
    (volumen.raiz / ajeno / "vocals.flac").write_bytes(b"x")

    manager._limpiar_volumen(cutoff=time.time() + 1)

    assert volumen.de(vigente) != []
    assert volumen.de(borrado) == []
    assert volumen.de(ajeno) == ["vocals.flac"]


def test_carpeta_fuera_del_volumen_se_rechaza(volumen):
    with pytest.raises(ValueError):
        modal_app.convertir.local("../etc", "vocals", "mp3")
