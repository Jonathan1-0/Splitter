"""Pago del plan Pro con Mercado Pago (suscripción mensual, tipo Netflix).

- Contratar: la tarjeta se convierte en un token en el navegador (Card Payment Brick); aquí solo
  se crea la suscripción en Mercado Pago, que cobra al crearla. Pro se activa cuando el cobro aparece aprobado.
- El fin del periodo Pro es el next_payment_date de Mercado Pago.
- Cancelar pausa la suscripción allá; el usuario conserva Pro hasta fin_periodo. Reanudar la reactiva sin cobro.
- Renovación: un cobro aprobado extiende fin_periodo. Dos rechazos seguidos pasan la cuenta a gratis.
- Todo cobro se registra una sola vez (pagos.id_transaccion es único), así el webhook puede repetirse.
"""
import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .. import cifrado, config
from ..database import SessionLocal, ahora_utc
from ..models.tablas import MetodoPago, Pago, Usuario
from ..repositories import suscripciones as repo_suscripciones
from . import correo
from . import mercadopago as mp
from .cuotas import crear_periodo_gratis, fin_de_periodo, suscripcion_vigente

log = logging.getLogger("splitter.pagos")

MARCAS = {"visa": "Visa", "master": "Mastercard", "amex": "American Express", "debvisa": "Visa", "debmaster": "Mastercard"}


def _marca(texto: str) -> str:
    texto = (texto or "").strip()
    return (MARCAS.get(texto.lower()) or texto.capitalize())[:30] or "Tarjeta"


def _fecha(valor) -> Optional[datetime]:
    """Fecha de Mercado Pago (con zona) a UTC sin zona, como guarda la base."""
    if not valor:
        return None
    try:
        fecha = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc).replace(tzinfo=None)


def _iso(fecha: datetime) -> str:
    return f"{fecha.isoformat()}Z"


def _error_mp(e: mp.ErrorMP, accion: str) -> HTTPException:
    log.warning("Mercado Pago falló al %s: %s", accion, e)
    return HTTPException(502, f"No pudimos {accion} ahora mismo. Inténtalo de nuevo en unos minutos.")


def tarjeta_guardada(db, usuario_id: int) -> Optional[MetodoPago]:
    """La última tarjeta con la que se le cobró algo (la que se puede reutilizar)."""
    return db.scalar(
        select(MetodoPago)
        .join(Pago, Pago.metodo_pago_id == MetodoPago.id)
        .where(MetodoPago.usuario_id == usuario_id, Pago.estado == "pagado")
        .order_by(MetodoPago.id.desc())
        .limit(1)
    )


def _datos_tarjeta(marca: Optional[str], ultimos4: Optional[str], payment_method_id: Optional[str]):
    """Marca y últimos 4 que mandó el navegador; son provisionales hasta que el cobro traiga los reales."""
    marca = _marca(marca or payment_method_id) if (marca or payment_method_id) else "Tarjeta"
    if not (ultimos4 and len(ultimos4) == 4 and ultimos4.isascii() and ultimos4.isdigit()):
        ultimos4 = "0000"
    return marca, ultimos4


def contratar_pro(
    usuario_id: int,
    email: str,
    card_token_id: Optional[str] = None,
    payment_method_id: Optional[str] = None,
    marca: Optional[str] = None,
    ultimos4: Optional[str] = None,
    usar_guardada: bool = False,
) -> dict:
    """Empieza el cobro. Pro se activa después, cuando el cobro aparece aprobado (ver confirmar_pro)."""
    with SessionLocal() as db:
        actual = suscripcion_vigente(db, usuario_id)
        if actual.plan.nombre == "pro":
            raise HTTPException(409, "Ya tienes el plan pro.")
        if actual.plan.nombre != "gratis":
            raise HTTPException(409, "Tu cuenta ya tiene todo lo del plan pro.")
        plan = repo_suscripciones.buscar_plan(db, "pro")
        previa = tarjeta_guardada(db, usuario_id)

        preapproval_id = None
        if usar_guardada:
            if previa is None:
                raise HTTPException(400, "No tienes una tarjeta guardada.")
            try:
                mp.reactivar(previa.token_pasarela)
            except mp.ErrorMP as e:
                raise _error_mp(e, "cobrar tu tarjeta")
            preapproval_id, marca, ultimos4 = previa.token_pasarela, previa.marca, previa.ultimos4
        else:
            if not card_token_id:
                raise HTTPException(400, "Falta la tarjeta.")
            marca, ultimos4 = _datos_tarjeta(marca, ultimos4, payment_method_id)
            if previa is not None:
                # Tarjeta nueva en una suscripción que ya existe (pausada): se cambia la tarjeta y se reactiva.
                # No verificado contra Mercado Pago real: si no se puede, se crea una suscripción nueva.
                try:
                    mp.cambiar_tarjeta(previa.token_pasarela, card_token_id)
                    preapproval_id = previa.token_pasarela
                except mp.ErrorMP as e:
                    if e.tarjeta_rechazada:
                        raise HTTPException(402, "Tu tarjeta fue rechazada. Prueba con otra.")
                    log.info("No se pudo cambiar la tarjeta (%s): se crea una suscripción nueva", e)
            if preapproval_id is None:
                try:
                    nueva = mp.crear_suscripcion(
                        email, card_token_id, plan.precio_mensual, "Splitter Pro",
                        config.PUBLIC_URL or "https://splitter.company",
                    )
                except mp.ErrorMP as e:
                    if e.tarjeta_rechazada:
                        raise HTTPException(402, "Tu tarjeta fue rechazada. Prueba con otra.")
                    raise _error_mp(e, "procesar el pago")
                preapproval_id = nueva["id"]

        # Fila nueva: confirmar_pro busca la más reciente del usuario
        repo_suscripciones.crear_metodo_pago(db, usuario_id, marca, ultimos4, preapproval_id)
        db.commit()
        return {"estado": "procesando", "plan": "gratis"}


def confirmar_pro(usuario_id: int) -> dict:
    """El navegador lo llama cada pocos segundos tras contratar: activa Pro cuando el cobro está aprobado."""
    with SessionLocal() as db:
        metodo = db.scalar(select(MetodoPago).where(MetodoPago.usuario_id == usuario_id).order_by(MetodoPago.id.desc()))
        preapproval_id = metodo.token_pasarela if metodo else None
    if not preapproval_id:
        return {"estado": "ninguno", "plan": "gratis"}
    try:
        estado = sincronizar(preapproval_id)
    except mp.ErrorMP as e:
        raise _error_mp(e, "consultar el pago")
    with SessionLocal() as db:
        actual = suscripcion_vigente(db, usuario_id)
        return {"estado": estado, "plan": actual.plan.nombre, "fin_periodo": _iso(actual.fin_periodo)}


def cancelar_pro(usuario_id: int) -> dict:
    """Pausa los cobros en Mercado Pago: sigue con Pro hasta fin_periodo (ya lo pagó) y después pasa a gratis."""
    with SessionLocal() as db:
        actual = suscripcion_vigente(db, usuario_id)
        if actual.plan.nombre != "pro":
            raise HTTPException(409, "No tienes el plan pro.")
        if actual.cancelar_al_final:
            raise HTTPException(409, f"Ya lo cancelaste: sigues con Pro hasta el {actual.fin_periodo:%d/%m/%Y}.")
        if actual.mp_preapproval_id:
            try:
                mp.pausar(actual.mp_preapproval_id)
            except mp.ErrorMP as e:
                raise _error_mp(e, "cancelar tu plan")
            actual.mp_estado = "paused"
        actual.cancelar_al_final = True
        db.commit()
        return {"plan": "pro", "cancelar_al_final": True, "fin_periodo": _iso(actual.fin_periodo)}


def reanudar_pro(usuario_id: int) -> dict:
    """Reactiva la misma suscripción con la misma tarjeta, sin cobro nuevo, mientras el periodo sigue vigente."""
    with SessionLocal() as db:
        actual = suscripcion_vigente(db, usuario_id)
        if actual.plan.nombre != "pro" or not actual.cancelar_al_final:
            raise HTTPException(409, "No hay una cancelación que deshacer.")
        if actual.mp_preapproval_id:
            try:
                mp.reactivar(actual.mp_preapproval_id)
            except mp.ErrorMP as e:
                raise _error_mp(e, "reanudar tu plan")
            actual.mp_estado = "authorized"
        actual.cancelar_al_final = False
        db.commit()
        return {"plan": "pro", "cancelar_al_final": False, "fin_periodo": _iso(actual.fin_periodo)}


# ---------- Sincronizar con Mercado Pago (confirmar, webhook, renovaciones, rechazos) ----------
def sincronizar(preapproval_id: str) -> str:
    """Vuelve a consultar la suscripción y sus cobros en Mercado Pago y deja la base al día.
    Se puede llamar las veces que sea: cada cobro se registra una sola vez.
    Devuelve "activo", "procesando", "rechazado" o "desconocido"."""
    for intento in (1, 2):
        try:
            return _sincronizar(preapproval_id)
        except IntegrityError:
            # Otro proceso (webhook y confirmar a la vez) registró el mismo cobro: se repite y ya lo verá
            if intento == 2:
                raise
    return "procesando"


def _sincronizar(preapproval_id: str) -> str:
    pre = mp.consultar_suscripcion(preapproval_id)
    cobros = sorted(mp.buscar_cobros(preapproval_id), key=lambda c: (str(c.get("debit_date") or ""), str(c.get("id") or "")))
    pausar_ids, correos = [], []
    estado = "procesando"
    with SessionLocal() as db:
        metodo = db.scalar(select(MetodoPago).where(MetodoPago.token_hash == cifrado.huella(preapproval_id)).order_by(MetodoPago.id.desc()))
        if metodo is None:
            return "desconocido"
        usuario = db.get(Usuario, metodo.usuario_id)
        rechazado_sin_pro = False

        for cobro in cobros:
            pago = cobro.get("payment") or {}
            resultado = pago.get("status")
            monto = cobro.get("transaction_amount") or (pre.get("auto_recurring") or {}).get("transaction_amount") or 0
            if resultado == "approved":
                id_cobro = str(pago.get("id") or cobro.get("id"))
                if _ya_registrado(db, id_cobro):
                    continue
                sub = _activar_pro(db, usuario.id, preapproval_id, pre)
                _datos_reales_de_tarjeta(metodo, pago.get("id"))
                repo_suscripciones.crear_pago(db, sub.id, metodo.id, monto, "pagado", id_cobro)
                sub.intentos_fallidos = 0
                db.flush()
            elif resultado == "rejected":
                if pago.get("id"):
                    id_cobro = f"rechazo_{pago['id']}"
                else:
                    id_cobro = f"rechazo_{cobro.get('id')}_{cobro.get('retry_attempt') or 0}"
                sub = repo_suscripciones.buscar_activa(db, usuario.id)
                es_pro = sub is not None and sub.plan.nombre == "pro" and sub.mp_preapproval_id == preapproval_id
                if not es_pro:
                    rechazado_sin_pro = True  # el primer cobro, o un intento de volver, no pasó
                    continue
                if _ya_registrado(db, id_cobro):
                    continue
                repo_suscripciones.crear_pago(db, sub.id, metodo.id, monto, "fallido", id_cobro)
                sub.intentos_fallidos = (sub.intentos_fallidos or 0) + 1
                if sub.intentos_fallidos == 1:
                    correos.append(("rechazo", usuario.email))
                else:
                    _pasar_a_gratis(db, sub)
                    pausar_ids.append(preapproval_id)
                    correos.append(("gratis", usuario.email))
                db.flush()

        sub = repo_suscripciones.buscar_activa(db, usuario.id)
        if sub is not None and sub.plan.nombre == "pro" and sub.mp_preapproval_id == preapproval_id:
            sub.mp_estado = pre.get("status") or sub.mp_estado
            if sub.mp_estado in ("paused", "cancelled") and not sub.cancelar_al_final:
                sub.cancelar_al_final = True  # lo pausaron o cancelaron del lado de Mercado Pago
            estado = "activo"
        elif rechazado_sin_pro:
            estado = "rechazado"
        db.commit()

    for que, destino in correos:
        _enviar_correo(que, destino)
    for pausar_id in pausar_ids:
        try:
            mp.pausar(pausar_id)
        except mp.ErrorMP:
            log.exception("No se pudo pausar la suscripción %s tras el segundo rechazo", pausar_id)
    return estado


def _ya_registrado(db, id_cobro: str) -> bool:
    return db.scalar(select(Pago.id).where(Pago.id_transaccion == id_cobro)) is not None


def _activar_pro(db, usuario_id: int, preapproval_id: str, pre: dict):
    """Pro hasta el next_payment_date de Mercado Pago: extiende el periodo actual o crea uno nuevo."""
    ahora = ahora_utc()
    fin = _fecha(pre.get("next_payment_date"))
    if fin is None or fin <= ahora:
        fin = fin_de_periodo(ahora)
    activa = repo_suscripciones.buscar_activa(db, usuario_id)
    if activa is not None and activa.plan.nombre == "pro" and activa.mp_preapproval_id == preapproval_id:
        activa.inicio_periodo = min(activa.fin_periodo, fin - timedelta(days=1))
        activa.fin_periodo = fin
        return activa
    if activa is not None:
        activa.estado = "cancelada"
        db.flush()
    plan = repo_suscripciones.buscar_plan(db, "pro")
    sub = repo_suscripciones.crear_suscripcion(db, usuario_id, plan, ahora, fin)
    sub.mp_preapproval_id = preapproval_id
    sub.mp_estado = pre.get("status") or "authorized"
    sub.intentos_fallidos = 0
    return sub


def _datos_reales_de_tarjeta(metodo: MetodoPago, payment_id) -> None:
    """Marca y últimos 4 del cobro aprobado; si no vienen, quedan los que mandó el navegador."""
    if not payment_id:
        return
    try:
        pago = mp.consultar_pago(str(payment_id))
    except mp.ErrorMP:
        return
    tarjeta = pago.get("card") or {}
    ultimos4 = str(tarjeta.get("last_four_digits") or "")
    if len(ultimos4) == 4 and ultimos4.isdigit():
        metodo.ultimos4 = ultimos4
    if pago.get("payment_method_id"):
        metodo.marca = _marca(pago["payment_method_id"])


def _pasar_a_gratis(db, sub) -> None:
    sub.estado = "vencida"
    db.flush()
    crear_periodo_gratis(db, sub.usuario_id)


def _enviar_correo(que: str, destino: str) -> None:
    if que == "rechazo":
        correo.enviar_aviso(
            destino, "No pudimos cobrar tu plan Pro", "No pudimos cobrar tu plan Pro",
            [
                "Tu banco rechazó el cobro de este mes del plan Pro de Splitter.",
                "Seguirás con Pro mientras lo intentamos otra vez. Si el segundo intento también falla, tu cuenta pasará al plan Gratis.",
                "Revisa que tu tarjeta tenga fondos y no esté vencida, o contacta a tu banco.",
            ],
            "Ver mi plan", f"{config.PUBLIC_URL}/account.html" if config.PUBLIC_URL else None,
        )
    else:
        correo.enviar_aviso(
            destino, "Tu cuenta pasó al plan Gratis", "Tu cuenta pasó al plan Gratis",
            [
                "No pudimos cobrar tu plan Pro después de dos intentos, así que tu cuenta ahora tiene el plan Gratis.",
                "Tus audios y tu tarjeta siguen guardados: puedes volver a Pro cuando quieras desde Planes, con la misma tarjeta o con otra.",
            ],
            "Volver a Pro", f"{config.PUBLIC_URL}/planes.html" if config.PUBLIC_URL else None,
        )


def al_vencer_sin_cobro(usuario_id: int, preapproval_id: str) -> None:
    """Pasaron fin_periodo + 1 día sin cobro aprobado: se pausa la suscripción y se avisa (no rompe nada si falla)."""
    try:
        mp.pausar(preapproval_id)
    except mp.ErrorMP:
        log.exception("No se pudo pausar la suscripción %s al vencer sin cobro", preapproval_id)
    with SessionLocal() as db:
        usuario = db.get(Usuario, usuario_id)
        destino = usuario.email if usuario else None
    if destino:
        _enviar_correo("gratis", destino)


# ---------- Webhook ----------
def firma_valida(x_signature: str, x_request_id: str, data_id: str) -> bool:
    """Firma de Mercado Pago: HMAC-SHA256 con MP_WEBHOOK_SECRET sobre "id:{data.id};request-id:{x-request-id};ts:{ts};".
    Formato tomado del código de los SDK oficiales (validator.py de sdk-python); los pares vacíos se omiten."""
    if not config.MP_WEBHOOK_SECRET or not x_signature:
        return False
    ts, recibida = None, None
    for parte in x_signature.split(","):
        clave, _, valor = parte.partition("=")
        if clave.strip() == "ts":
            ts = valor.strip()
        elif clave.strip() == "v1":
            recibida = valor.strip()
    if not ts or not recibida:
        return False
    for id_probado in dict.fromkeys([data_id or "", (data_id or "").lower()]):
        partes = ([f"id:{id_probado}"] if id_probado else []) + ([f"request-id:{x_request_id}"] if x_request_id else []) + [f"ts:{ts}"]
        manifiesto = ";".join(partes) + ";"
        calculada = hmac.new(config.MP_WEBHOOK_SECRET.encode(), manifiesto.encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(calculada, recibida):
            return True
    return False


def procesar_aviso(tema: str, data_id: str) -> str:
    """No se confía en el cuerpo del aviso: se vuelve a consultar el recurso en Mercado Pago."""
    try:
        if tema == "subscription_preapproval":
            return sincronizar(data_id)
        if tema == "subscription_authorized_payment":
            return sincronizar(str(mp.consultar_cobro(data_id).get("preapproval_id") or ""))
    except mp.ErrorMP as e:
        if e.estado == 404:
            return "desconocido"  # aviso de prueba o de un recurso que no es nuestro
        raise
    return "ignorado"
