"""Rutas del plan: contratar pro, cancelar y consultar."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .. import config
from ..database import SessionLocal
from ..ratelimit import RateLimiter
from ..dependencies import usuario_actual
from ..models.tablas import Usuario
from ..repositories import suscripciones as repo_suscripciones
from ..repositories import trabajos as repo_trabajos
from ..services import pagos, perfil
from ..services.cuotas import PLANES_PRIORITARIOS, limite_trabajos, minutos_guardado, suscripcion_vigente

router = APIRouter(prefix="/suscripcion", tags=["suscripcion"])
_intentos_de_pago = RateLimiter(config.PAGOS_POR_CUENTA, 15 * 60, config.DATA_DIR / "limite_pagos.json")


class DatosPago(BaseModel):
    """card_token_id lo genera el formulario de Mercado Pago en el navegador: la tarjeta nunca llega aquí."""
    card_token_id: Optional[str] = Field(None, max_length=200)
    payment_method_id: Optional[str] = Field(None, max_length=30)
    marca: Optional[str] = Field(None, max_length=30)
    ultimos4: Optional[str] = Field(None, max_length=4)
    payer_email: Optional[str] = Field(None, max_length=200)   # correo del formulario: solo cuenta en modo prueba
    usar_guardada: bool = False


@router.post("/pro", status_code=202)
def contratar_pro(datos: DatosPago, usuario: Usuario = Depends(usuario_actual)):
    """Empieza el cobro de Pro (queda "procesando"). Pro se activa al confirmarse el cobro: GET /suscripcion/confirmar."""
    if not config.PAGOS_ACTIVOS:
        raise HTTPException(503, "Pro estará disponible muy pronto.")
    if not usuario.email_verificado:
        raise HTTPException(403, "Confirma tu correo antes de contratar Pro. Te podemos reenviar el enlace desde tu perfil.")
    espera = _intentos_de_pago.acquire(str(usuario.id))
    if espera:
        raise HTTPException(429, f"Demasiados intentos de pago. Espera {max(1, round(espera / 60))} min e intenta de nuevo.")
    correo_mp = usuario.email
    if config.MP_MODO_PRUEBA and not datos.usar_guardada:
        # Con credenciales de prueba, Mercado Pago exige un comprador de prueba. Solo cambia el correo que se le manda.
        correo_mp = (datos.payer_email or "").strip()
        if not correo_mp.lower().endswith("@testuser.com"):
            raise HTTPException(400, "En modo de prueba escribe en el formulario el correo de un usuario de prueba de Mercado Pago (termina en @testuser.com).")
    return pagos.contratar_pro(
        usuario.id, correo_mp, datos.card_token_id, datos.payment_method_id,
        datos.marca, datos.ultimos4, datos.usar_guardada,
    )


@router.get("/confirmar")
def confirmar_pro(usuario: Usuario = Depends(usuario_actual)):
    """Estado del cobro: "procesando", "activo" (ya es Pro), "rechazado" o "ninguno"."""
    if not config.PAGOS_ACTIVOS:
        raise HTTPException(503, "Pro estará disponible muy pronto.")
    return pagos.confirmar_pro(usuario.id)


@router.post("/webhook")
async def webhook(request: Request):
    """Avisos de Mercado Pago. Se verifica la firma y se vuelve a consultar el recurso; repetirlos no duplica nada."""
    id_url = request.query_params.get("data.id") or ""
    if not pagos.firma_valida(request.headers.get("x-signature", ""), request.headers.get("x-request-id", ""), id_url):
        raise HTTPException(401, "Firma inválida.")
    try:
        cuerpo = await request.json()
    except ValueError:
        cuerpo = {}
    cuerpo = cuerpo if isinstance(cuerpo, dict) else {}
    tema = request.query_params.get("type") or request.query_params.get("topic") or cuerpo.get("type") or cuerpo.get("topic") or ""
    # El id sale de la URL, que es lo que firma Mercado Pago (no del cuerpo)
    if id_url:
        await run_in_threadpool(pagos.procesar_aviso, str(tema), id_url)
    return {"ok": True}


@router.post("/cancelar")
def cancelar_pro(usuario: Usuario = Depends(usuario_actual)):
    """Cancela la renovación: Pro sigue hasta fin_periodo y después pasa a gratis."""
    return pagos.cancelar_pro(usuario.id)


@router.post("/reanudar")
def reanudar_pro(usuario: Usuario = Depends(usuario_actual)):
    """Deshace la cancelación."""
    return pagos.reanudar_pro(usuario.id)


def _plan_publico(plan) -> dict:
    return {
        "nombre": plan.nombre,
        "precio_mensual": str(plan.precio_mensual),
        "moneda": "MXN",
        "trabajos_por_mes": limite_trabajos(plan),  # null = ilimitados
        "trabajos_ilimitados": limite_trabajos(plan) is None,
        "minutos_max_audio": plan.minutos_max_audio,
        "mejor_calidad": plan.mejor_calidad,
        "minutos_guardado": minutos_guardado(plan.nombre),
        "historial": plan.nombre in config.PLANES_CON_HISTORIAL,
        # GPU más rápida (L40S) y primero en la cola
        "prioridad": plan.nombre in PLANES_PRIORITARIOS,
    }


@router.get("/planes")
def planes():
    """Planes disponibles."""
    with SessionLocal() as db:
        return {
            "dias_periodo": config.DIAS_PERIODO,
            "pagos_activos": config.PAGOS_ACTIVOS,  # false: la página muestra Pro como "Próximamente"
            "mp_public_key": config.MP_PUBLIC_KEY,  # pública: el formulario de tarjeta la necesita
            "planes": [_plan_publico(p) for p in repo_suscripciones.listar_planes(db) if p.nombre != "admin"],
        }


@router.get("")
def mi_plan(usuario: Usuario = Depends(usuario_actual)):
    """Cuenta, plan vigente y consumo."""
    with SessionLocal() as db:
        suscripcion = suscripcion_vigente(db, usuario.id)
        pro = repo_suscripciones.buscar_plan(db, "pro")
        tarjeta = pagos.tarjeta_guardada(db, usuario.id)
        return {
            "nombre": usuario.nombre,
            "email": usuario.email,
            "telefono": usuario.telefono,
            "foto_url": perfil.foto_url(usuario),
            "email_verificado": bool(usuario.email_verificado),
            "proveedor": usuario.proveedor,
            "google_conectado": bool(usuario.google_id),
            "facebook_conectado": bool(usuario.facebook_id),
            "tiene_password": bool(usuario.tiene_password),
            "plan": suscripcion.plan.nombre,
            "mejor_calidad": suscripcion.plan.mejor_calidad,
            "fin_periodo": f"{suscripcion.fin_periodo.isoformat()}Z",
            "cancelar_al_final": bool(suscripcion.cancelar_al_final),
            "pausada": suscripcion.mp_estado == "paused",
            # Tarjeta con la que ya pagó (para volver a Pro sin escribirla otra vez)
            "tarjeta": {"marca": tarjeta.marca, "ultimos4": tarjeta.ultimos4} if tarjeta else None,
            "minutos_guardado": minutos_guardado(suscripcion.plan.nombre),
            "historial": suscripcion.plan.nombre in config.PLANES_CON_HISTORIAL,
            "trabajos_por_mes": limite_trabajos(suscripcion.plan),  # null = ilimitados
            "trabajos_ilimitados": limite_trabajos(suscripcion.plan) is None,
            "trabajos_usados": repo_trabajos.contar_en_periodo(
                db, usuario.id, suscripcion.inicio_periodo, suscripcion.fin_periodo
            ),
            "minutos_max_audio": suscripcion.plan.minutos_max_audio,
            "pro": {
                "precio_mensual": str(pro.precio_mensual),
                "trabajos_por_mes": limite_trabajos(pro),
                "trabajos_ilimitados": limite_trabajos(pro) is None,
                "minutos_max_audio": pro.minutos_max_audio,
                "minutos_guardado": minutos_guardado("pro"),
                "dias_periodo": config.DIAS_PERIODO,
            },
        }
