"""Al arrancar, una fila pendiente sin trabajo restaurable no tumba el servidor."""
import logging
import uuid

from .conftest import registrar
from app import config, jobs
from app.database import SessionLocal, ahora_utc
from app.engine import build_engine
from app.jobs import JobManager
from app.models.tablas import Trabajo
from app.repositories import trabajos as repo_trabajos
from app.repositories import usuarios as repo_usuarios


def test_restaurar_omite_fila_huerfana_y_sigue_con_las_validas(cliente, monkeypatch, caplog):
    email = f"restaurar_{uuid.uuid4().hex[:10]}@example.com"
    registrar(cliente, json={"email": email, "nombre": "Restaurar", "password": "clave-segura-1"})
    valida, huerfana = uuid.uuid4().hex, uuid.uuid4().hex
    with SessionLocal() as db:
        usuario_id = repo_usuarios.buscar_por_email(db, email).id
        for id_ in (huerfana, valida):
            repo_trabajos.crear(db, id=id_, usuario_id=usuario_id, nombre_original="x.wav", tamano_bytes=1,
                                preset="2stem", pistas_pedidas="vocals", estado="en_cola")
        # Pendiente pero borrada: _job_desde_fila devuelve None
        db.get(Trabajo, huerfana).borrado_en = ahora_utc()
        db.commit()
    # La válida tiene su archivo de entrada en disco
    carpeta = config.DATA_DIR / valida
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "input.wav").write_bytes(b"x")

    # Solo estas dos filas (la base se comparte con otras pruebas)
    original = repo_trabajos.listar_pendientes
    monkeypatch.setattr(
        jobs.repo_trabajos, "listar_pendientes",
        lambda db: [f for f in original(db) if f.id in (huerfana, valida)],
    )

    cola = JobManager(build_engine())  # sin arrancar los hilos: nadie saca trabajos
    with caplog.at_level(logging.WARNING, logger="splitter.jobs"):
        cola._restaurar()  # no lanza AttributeError

    assert valida in cola.jobs and cola.queue_position(valida) == 1
    assert huerfana not in cola.jobs
    assert any(huerfana in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    with SessionLocal() as db:
        assert db.get(Trabajo, valida).estado == "en_cola"
        assert db.get(Trabajo, huerfana).estado == "en_cola"  # la fila no se toca ni se borra
