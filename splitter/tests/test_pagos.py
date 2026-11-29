"""Pagos de Pro con Mercado Pago (simulado: ninguna prueba toca la red)."""
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.database import SessionLocal, ahora_utc
from app.models.tablas import MetodoPago, Pago
from app.repositories import suscripciones as repo_suscripciones
from app.repositories import usuarios as repo_usuarios
from app.services import correo

from .conftest import firmar_aviso, hacer_pro, registrar

PASSWORD = "clave-segura-1"


@pytest.fixture
def buzon(monkeypatch):
    recibidos = []
    monkeypatch.setattr(correo, "enviar", lambda destino, asunto, texto, cuerpo_html=None: recibidos.append((destino, asunto, texto)))
    return recibidos


def _cuenta(cliente):
    email = f"pagos_{uuid.uuid4().hex[:10]}@example.com"
    registrar(cliente, json={"email": email, "nombre": "Pagos", "password": PASSWORD})
    token = cliente.post("/auth/login", json={"email": email, "password": PASSWORD}).cookies["splitter_sesion"]
    return email, {"Authorization": f"Bearer {token}"}


def _aviso(cliente, id_, tema="subscription_preapproval", **firma):
    return cliente.post("/suscripcion/webhook", params={"data.id": id_, "type": tema},
                        json={"type": tema, "data": {"id": id_}}, headers=firmar_aviso(id_, **firma))


def _pagos(email, estado=None):
    with SessionLocal() as db:
        usuario = repo_usuarios.buscar_por_email(db, email)
        consulta = (select(func.count()).select_from(Pago).join(MetodoPago, MetodoPago.id == Pago.metodo_pago_id)
                    .where(MetodoPago.usuario_id == usuario.id))
        if estado:
            consulta = consulta.where(Pago.estado == estado)
        return db.scalar(consulta)


def _sub(email):
    with SessionLocal() as db:
        usuario = repo_usuarios.buscar_por_email(db, email)
        activa = repo_suscripciones.buscar_activa(db, usuario.id)
        return activa.plan.nombre, activa.fin_periodo, activa.intentos_fallidos, activa.mp_estado


def _vencer_periodo(email, dias=0, horas=0):
    """Deja el fin del periodo actual hace `dias` días y `horas` horas."""
    with SessionLocal() as db:
        usuario = repo_usuarios.buscar_por_email(db, email)
        activa = repo_suscripciones.buscar_activa(db, usuario.id)
        activa.inicio_periodo = ahora_utc() - timedelta(days=31 + dias)
        activa.fin_periodo = ahora_utc() - timedelta(days=dias, hours=horas, minutes=1)
        db.commit()


# ---------- Contratar ----------
def test_planes_con_pagos_activos_manda_la_llave_publica(cliente, mp):
    datos = cliente.get("/suscripcion/planes").json()
    assert datos["pagos_activos"] is True and datos["mp_public_key"] == "APP_USR-publica-de-pruebas"
    assert {p["nombre"]: p["precio_mensual"] for p in datos["planes"]}["pro"] == "89.00"


def test_contratar_activa_pro_solo_con_el_cobro_aprobado(cliente, mp):
    email, cab = _cuenta(cliente)
    res = cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena", "marca": "visa", "ultimos4": "1111"}, headers=cab)
    assert res.status_code == 202 and res.json()["estado"] == "procesando"
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"

    id_ = mp.ultima()  # Mercado Pago todavía no muestra el cobro
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "procesando"
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"

    mp.cobrar(id_)
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "activo"
    cuenta = cliente.get("/suscripcion", headers=cab).json()
    assert cuenta["plan"] == "pro" and cuenta["cancelar_al_final"] is False
    assert cuenta["tarjeta"] == {"marca": "Visa", "ultimos4": "0366"}  # los del cobro, no los del navegador
    # El fin del periodo es el next_payment_date de Mercado Pago (un mes adelante)
    assert abs((_sub(email)[1] - ahora_utc()).days - 30) <= 1
    assert _pagos(email, "pagado") == 1
    # Confirmar otra vez no registra nada de nuevo
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "activo"
    assert _pagos(email) == 1
    assert cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena"}, headers=cab).status_code == 409


def test_contratar_con_tarjeta_rechazada(cliente, mp):
    email, cab = _cuenta(cliente)
    res = cliente.post("/suscripcion/pro", json={"card_token_id": "tok_rechazada"}, headers=cab)
    assert res.status_code == 402 and "rechazada" in res.json()["detail"]
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "ninguno"


def test_primer_cobro_rechazado_no_activa_nada(cliente, mp):
    email, cab = _cuenta(cliente)
    cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena"}, headers=cab)
    mp.cobrar(mp.ultima(), "rejected")
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "rechazado"
    cuenta = cliente.get("/suscripcion", headers=cab).json()
    assert cuenta["plan"] == "gratis" and cuenta["tarjeta"] is None


def test_contratar_sin_token_o_con_error_de_mercado_pago(cliente, mp):
    from app.services.mercadopago import ErrorMP
    email, cab = _cuenta(cliente)
    assert cliente.post("/suscripcion/pro", json={}, headers=cab).status_code == 400
    mp.falla["crear_suscripcion"] = ErrorMP("caído", 500)
    assert cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena"}, headers=cab).status_code == 502
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"


# ---------- Cancelar y reanudar ----------
def test_cancelar_pausa_y_conserva_pro_hasta_fin_periodo(cliente, mp):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    fin = cliente.get("/suscripcion", headers=cab).json()["fin_periodo"]
    assert cliente.post("/suscripcion/cancelar", headers=cab).status_code == 200
    assert mp.suscripciones[id_]["status"] == "paused" and ("pausar", id_) in mp.llamadas
    cuenta = cliente.get("/suscripcion", headers=cab).json()
    assert cuenta["plan"] == "pro" and cuenta["cancelar_al_final"] is True and cuenta["pausada"] is True
    assert cuenta["fin_periodo"] == fin
    _vencer_periodo(email)
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"


def test_reanudar_reactiva_sin_cobro_nuevo(cliente, mp):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    cliente.post("/suscripcion/cancelar", headers=cab)
    fecha = mp.suscripciones[id_]["next_payment_date"]
    cobros = len(mp.suscripciones[id_]["cobros"])
    assert cliente.post("/suscripcion/reanudar", headers=cab).status_code == 200
    assert mp.suscripciones[id_]["status"] == "authorized" and ("reactivar", id_) in mp.llamadas
    assert len(mp.suscripciones[id_]["cobros"]) == cobros and mp.suscripciones[id_]["next_payment_date"] == fecha
    cuenta = cliente.get("/suscripcion", headers=cab).json()
    assert cuenta["cancelar_al_final"] is False and cuenta["pausada"] is False and _pagos(email) == 1


def test_cancelar_con_mercado_pago_caido_no_cambia_nada(cliente, mp):
    from app.services.mercadopago import ErrorMP
    email, cab = _cuenta(cliente)
    hacer_pro(cliente, cab, mp)
    mp.falla["pausar"] = ErrorMP("caído", 500)
    assert cliente.post("/suscripcion/cancelar", headers=cab).status_code == 502
    assert cliente.get("/suscripcion", headers=cab).json()["cancelar_al_final"] is False


# ---------- Renovación y rechazos ----------
def test_renovacion_aprobada_extiende_fin_periodo(cliente, mp):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    fin_antes = _sub(email)[1]
    mp.suscripciones[id_]["next_payment_date"] = mp._en_dias(60)  # ya pagó otro mes
    mp.cobrar(id_, renovar=False)
    assert _aviso(cliente, id_).status_code == 200
    plan, fin, intentos, _ = _sub(email)
    assert plan == "pro" and fin > fin_antes + timedelta(days=20) and intentos == 0 and _pagos(email, "pagado") == 2


def test_primer_rechazo_avisa_y_sigue_en_pro(cliente, mp, buzon):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    _vencer_periodo(email)  # llegó el día de renovación
    mp.cobrar(id_, "rejected")
    assert _aviso(cliente, id_).status_code == 200
    asuntos = [a for d, a, _ in buzon if d == email]
    assert "No pudimos cobrar tu plan Pro" in asuntos
    plan, _, intentos, _ = _sub(email)
    assert plan == "pro" and intentos == 1 and _pagos(email, "fallido") == 1
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "pro"  # el día de gracia
    assert ("pausar", id_) not in mp.llamadas


def test_segundo_rechazo_pasa_a_gratis_y_pausa(cliente, mp, buzon):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    _vencer_periodo(email)
    mp.cobrar(id_, "rejected")
    _aviso(cliente, id_)
    mp.cobrar(id_, "rejected")
    _aviso(cliente, id_)
    asuntos = [a for d, a, _ in buzon if d == email]
    assert asuntos.count("No pudimos cobrar tu plan Pro") == 1 and "Tu cuenta pasó al plan Gratis" in asuntos
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"
    assert mp.suscripciones[id_]["status"] == "paused" and ("pausar", id_) in mp.llamadas
    assert _pagos(email, "fallido") == 2


def test_sin_cobro_un_dia_despues_pasa_a_gratis(cliente, mp, buzon):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    _vencer_periodo(email, horas=2)  # pasó el fin del periodo, dentro del día de gracia
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "pro"
    _vencer_periodo(email, dias=1, horas=1)  # y un día más sin cobro aprobado
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"
    assert ("pausar", id_) in mp.llamadas
    assert "Tu cuenta pasó al plan Gratis" in [a for d, a, _ in buzon if d == email]


# ---------- Webhook ----------
def test_webhook_con_firma_invalida(cliente, mp):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    params = {"data.id": id_, "type": "subscription_preapproval"}
    assert cliente.post("/suscripcion/webhook", params=params, json={}, headers=firmar_aviso(id_, secreto="otro")).status_code == 401
    assert cliente.post("/suscripcion/webhook", params=params, json={}).status_code == 401
    # Firmado para otro recurso
    assert cliente.post("/suscripcion/webhook", params=params, json={}, headers=firmar_aviso("otro")).status_code == 401


def test_webhook_repetido_no_duplica(cliente, mp):
    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    mp.suscripciones[id_]["next_payment_date"] = mp._en_dias(60)
    cobro = mp.cobrar(id_, renovar=False)
    for _ in range(3):
        assert _aviso(cliente, id_).status_code == 200
        assert _aviso(cliente, str(cobro["id"]), "subscription_authorized_payment").status_code == 200
    assert _pagos(email, "pagado") == 2


def test_webhook_de_algo_desconocido_responde_200(cliente, mp):
    assert _aviso(cliente, "no-existe", "payment").status_code == 200
    assert _aviso(cliente, "no-existe", "subscription_authorized_payment").status_code == 200


# ---------- Volver después de pasar a gratis ----------
def _a_gratis_por_rechazos(cliente, mp, email, cab):
    id_ = hacer_pro(cliente, cab, mp)
    _vencer_periodo(email)
    for _ in range(2):
        mp.cobrar(id_, "rejected")
        _aviso(cliente, id_)
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"
    return id_


def test_volver_con_la_tarjeta_guardada(cliente, mp):
    email, cab = _cuenta(cliente)
    id_ = _a_gratis_por_rechazos(cliente, mp, email, cab)
    assert cliente.get("/suscripcion", headers=cab).json()["tarjeta"] == {"marca": "Visa", "ultimos4": "0366"}

    res = cliente.post("/suscripcion/pro", json={"usar_guardada": True}, headers=cab)
    assert res.status_code == 202 and ("reactivar", id_) in mp.llamadas
    # Pro solo cuando llega un cobro aprobado
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "gratis"
    mp.cobrar(id_)
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "activo"
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "pro"
    assert _pagos(email, "pagado") == 2


def test_volver_con_tarjeta_nueva_cambia_la_tarjeta(cliente, mp):
    email, cab = _cuenta(cliente)
    id_ = _a_gratis_por_rechazos(cliente, mp, email, cab)
    res = cliente.post("/suscripcion/pro", json={"card_token_id": "tok_nueva"}, headers=cab)
    assert res.status_code == 202 and ("cambiar_tarjeta", id_) in mp.llamadas
    assert mp.suscripciones[id_]["token"] == "tok_nueva"
    mp.cobrar(id_)
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "activo"


def test_volver_con_tarjeta_nueva_si_no_se_puede_cambiar_crea_otra_suscripcion(cliente, mp):
    from app.services.mercadopago import ErrorMP
    email, cab = _cuenta(cliente)
    vieja = _a_gratis_por_rechazos(cliente, mp, email, cab)
    mp.falla["cambiar_tarjeta"] = ErrorMP("no se puede", 400, "otra_cosa")
    assert cliente.post("/suscripcion/pro", json={"card_token_id": "tok_nueva"}, headers=cab).status_code == 202
    nueva = mp.ultima()
    assert nueva != vieja
    mp.cobrar(nueva)
    assert cliente.get("/suscripcion/confirmar", headers=cab).json()["estado"] == "activo"
    assert cliente.get("/suscripcion", headers=cab).json()["plan"] == "pro"


def test_usar_guardada_sin_tarjeta(cliente, mp):
    email, cab = _cuenta(cliente)
    assert cliente.post("/suscripcion/pro", json={"usar_guardada": True}, headers=cab).status_code == 400


# ---------- El día de gracia es solo de Pro con cobro de Mercado Pago ----------
def _forzar(usuario_id, plan, hace, **campos):
    """Deja una suscripción activa de ese plan que terminó hace `hace`; devuelve su id."""
    from app.models.tablas import Suscripcion
    with SessionLocal() as db:
        for vieja in db.scalars(select(Suscripcion).where(Suscripcion.usuario_id == usuario_id, Suscripcion.estado == "activa")):
            vieja.estado = "cancelada"
        db.flush()
        nuevo = repo_suscripciones.crear_suscripcion(
            db, usuario_id, repo_suscripciones.buscar_plan(db, plan),
            ahora_utc() - hace - timedelta(days=30), ahora_utc() - hace,
        )
        for campo, valor in campos.items():
            setattr(nuevo, campo, valor)
        db.commit()
        return nuevo.id


@pytest.mark.parametrize("plan,campos,sigue", [
    ("pro", {"mp_preapproval_id": "pre_x", "mp_estado": "authorized"}, True),    # cobra Mercado Pago: gracia de 1 día
    ("pro", {"mp_preapproval_id": "pre_x", "mp_estado": "paused"}, False),       # pausada: sin gracia
    ("pro", {"mp_preapproval_id": "pre_x", "mp_estado": "authorized", "cancelar_al_final": True}, False),  # cancelada
    ("pro", {}, False),                                                          # Pro sin suscripción en Mercado Pago
    ("gratis", {}, False),
    ("admin", {}, False),
])
def test_dia_de_gracia_solo_para_pro_que_cobra_mercado_pago(cliente, mp, plan, campos, sigue):
    from app.services.cuotas import suscripcion_vigente
    mp.suscripciones["pre_x"] = {"status": "authorized", "token": "t", "cobros": [], "next_payment_date": mp._en_dias(30)}
    email, cab = _cuenta(cliente)
    with SessionLocal() as db:
        usuario_id = repo_usuarios.buscar_por_email(db, email).id
    viejo_id = _forzar(usuario_id, plan, timedelta(hours=2), **campos)  # terminó hace 2 horas
    with SessionLocal() as db:
        vigente = suscripcion_vigente(db, usuario_id)
        assert (vigente.id == viejo_id) is sigue
        assert vigente.plan.nombre == (plan if sigue or plan == "admin" else "gratis")  # admin vence a admin; el resto a gratis
        assert sigue or vigente.fin_periodo > ahora_utc()  # en gracia, el fin ya pasó


def test_pro_con_cobro_pierde_la_gracia_al_pasar_el_dia(cliente, mp):
    from app.services.cuotas import suscripcion_vigente
    mp.suscripciones["pre_x"] = {"status": "authorized", "token": "t", "cobros": [], "next_payment_date": mp._en_dias(30)}
    email, cab = _cuenta(cliente)
    with SessionLocal() as db:
        usuario_id = repo_usuarios.buscar_por_email(db, email).id
    viejo_id = _forzar(usuario_id, "pro", timedelta(days=1, hours=1), mp_preapproval_id="pre_x", mp_estado="authorized")
    with SessionLocal() as db:
        assert suscripcion_vigente(db, usuario_id).id != viejo_id


# ---------- Modo de prueba: el pagador es el correo del formulario ----------
def test_modo_prueba_usa_el_correo_del_formulario(cliente, mp, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MP_MODO_PRUEBA", True)
    _, cab = _cuenta(cliente)
    res = cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena", "payer_email": "test_user_123@testuser.com"}, headers=cab)
    assert res.status_code == 202
    assert mp.correos == ["test_user_123@testuser.com"]


def test_modo_prueba_rechaza_correo_que_no_es_de_prueba(cliente, mp, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MP_MODO_PRUEBA", True)
    _, cab = _cuenta(cliente)
    for extra in ({"payer_email": "alguien@gmail.com"}, {"payer_email": ""}, {}):
        res = cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena", **extra}, headers=cab)
        assert res.status_code == 400 and "testuser.com" in res.json()["detail"]
    assert mp.correos == []


def test_sin_modo_prueba_se_ignora_el_correo_del_formulario(cliente, mp):
    email, cab = _cuenta(cliente)
    res = cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena", "payer_email": "otro@testuser.com"}, headers=cab)
    assert res.status_code == 202
    assert mp.correos == [email]


# ---------- Datos de pago cifrados ----------
def test_datos_de_pago_cifrados_en_la_base(cliente, mp):
    from sqlalchemy import text

    from app import cifrado

    email, cab = _cuenta(cliente)
    id_ = hacer_pro(cliente, cab, mp)
    with SessionLocal() as db:
        usuario = repo_usuarios.buscar_por_email(db, email)
        token, ultimos4, huella = db.execute(text(
            "SELECT token_pasarela, ultimos4, token_hash FROM metodos_pago WHERE usuario_id = :u"), {"u": usuario.id}).one()
        pre = db.execute(text("SELECT mp_preapproval_id FROM suscripciones WHERE usuario_id = :u AND estado = 'activa'"),
                         {"u": usuario.id}).scalar()
    # Lo guardado en la base no se lee sin la llave...
    assert id_ not in token and id_ not in pre and not ultimos4.isdigit()
    assert cifrado.es_cifrado(token) and cifrado.es_cifrado(ultimos4) and cifrado.es_cifrado(pre)
    assert huella == cifrado.huella(id_) and huella != id_
    # ...y la app lo lee en claro
    assert cliente.get("/suscripcion", headers=cab).json()["tarjeta"]["ultimos4"] == "0366"
    # El webhook encuentra la suscripción por la huella
    assert _aviso(cliente, id_).status_code == 200


def test_datos_viejos_sin_cifrar_se_siguen_leyendo():
    from app import cifrado

    assert cifrado.descifrar("pre_viejo") == "pre_viejo"
    assert cifrado.descifrar(cifrado.cifrar("pre_nuevo")) == "pre_nuevo"
    assert cifrado.cifrar(cifrado.cifrar("x")) != "x" and cifrado.descifrar(cifrado.cifrar(cifrado.cifrar("x"))) == "x"


def test_demasiados_intentos_de_pago(cliente, mp, monkeypatch):
    from app.ratelimit import RateLimiter
    from app.routes import suscripcion

    monkeypatch.setattr(suscripcion, "_intentos_de_pago", RateLimiter(2, 15 * 60))
    _, cab = _cuenta(cliente)
    for _ in range(2):
        assert cliente.post("/suscripcion/pro", json={"card_token_id": "tok_rechazada"}, headers=cab).status_code == 402
    res = cliente.post("/suscripcion/pro", json={"card_token_id": "tok_buena"}, headers=cab)
    assert res.status_code == 429 and "intentos" in res.json()["detail"]
