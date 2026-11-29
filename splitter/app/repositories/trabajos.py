"""Consultas de trabajos y resultados."""
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from ..models.tablas import Resultado, Trabajo

CANCELADO = "Cancelado por el usuario"


def crear(db: Session, **datos) -> None:
    db.add(Trabajo(**datos))
    db.commit()


def obtener(db: Session, trabajo_id: str) -> Optional[Trabajo]:
    consulta = select(Trabajo).options(selectinload(Trabajo.resultados)).where(Trabajo.id == trabajo_id)
    return db.scalar(consulta)


def borrar(db: Session, trabajo_id: str) -> None:
    """Quita un trabajo que no se pudo poner en la cola."""
    trabajo = db.get(Trabajo, trabajo_id)
    if trabajo is not None:
        db.delete(trabajo)
        db.commit()


def actualizar_estado(db: Session, trabajo_id: str, estado: str, progreso: int) -> None:
    trabajo = db.get(Trabajo, trabajo_id)
    if trabajo is not None:
        trabajo.estado, trabajo.progreso = estado, progreso
        db.commit()


def terminar(
    db: Session,
    trabajo_id: str,
    estado: str,
    progreso: int,
    terminado_en: datetime,
    mensaje_error: Optional[str],
    gpu_seconds: Optional[float],
    pistas: Dict[str, str],
    expira_en: datetime,
) -> None:
    """Guarda el final y una fila por pista."""
    trabajo = db.get(Trabajo, trabajo_id)
    if trabajo is None:
        return
    trabajo.estado, trabajo.progreso = estado, progreso
    trabajo.terminado_en, trabajo.mensaje_error, trabajo.gpu_seconds = terminado_en, mensaje_error, gpu_seconds
    for stem, ruta in pistas.items():
        db.add(Resultado(trabajo_id=trabajo_id, stem=stem, ruta_archivo=ruta, expira_en=expira_en))
    db.commit()


def marcar_borrado(db: Session, trabajo_id: str, ahora: datetime, cancelado: bool) -> None:
    """Marca el trabajo como borrado; la fila se queda."""
    trabajo = obtener(db, trabajo_id)
    if trabajo is None:
        return
    if cancelado:
        trabajo.estado, trabajo.mensaje_error, trabajo.terminado_en = "error", CANCELADO, ahora
    trabajo.borrado_en = ahora
    for resultado in trabajo.resultados:
        resultado.expira_en = min(resultado.expira_en, ahora)
    db.commit()


def listar_pendientes(db: Session) -> List[Trabajo]:
    """Trabajos sin terminar."""
    consulta = (
        select(Trabajo).where(Trabajo.estado.in_(("en_cola", "procesando"))).order_by(Trabajo.creado_en)
    )
    return list(db.scalars(consulta))


def listar_por_usuario(db: Session, usuario_id: int, desde: datetime) -> List[Trabajo]:
    """Historial del usuario desde esa fecha."""
    consulta = (
        select(Trabajo)
        .options(selectinload(Trabajo.resultados))
        # Los que borró el usuario no salen (la fila se queda para el límite del plan)
        .where(Trabajo.usuario_id == usuario_id, Trabajo.creado_en >= desde, Trabajo.borrado_en.is_(None))
        .order_by(Trabajo.creado_en.desc())
    )
    return list(db.scalars(consulta))


def contar_en_periodo(db: Session, usuario_id: int, inicio: datetime, fin: datetime) -> int:
    """Trabajos que cuentan para el límite: los que fallan por el servidor no cuentan;
    los que el usuario cancela sí (ya usaron la GPU o un lugar en la cola)."""
    consulta = select(func.count(Trabajo.id)).where(
        Trabajo.usuario_id == usuario_id,
        Trabajo.creado_en >= inicio,
        Trabajo.creado_en < fin,
        or_(Trabajo.estado != "error", Trabajo.mensaje_error == CANCELADO),
    )
    return db.scalar(consulta) or 0
