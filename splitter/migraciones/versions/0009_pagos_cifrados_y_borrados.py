# ATENCIÓN: esta migración corre SOLA al arrancar el servidor y cambia la base de producción: cifra los datos de
# pago guardados con SPLITTER_CLAVE_PAGOS (o la derivada de SPLITTER_SECRET_KEY). Si esa llave se pierde, los
# datos cifrados no se pueden leer. Haz un RESPALDO de la base y guarda la llave antes de desplegar.
"""Datos de pago cifrados y audios borrados que ya no salen en «Mis audios».

- metodos_pago.token_pasarela y ultimos4, y suscripciones.mp_preapproval_id, se guardan cifrados (app/cifrado.py).
  Las columnas crecen a 255 para caber el texto cifrado.
- metodos_pago.token_hash: huella del token para buscarlo sin descifrar. El índice de mp_preapproval_id
  se quita (sobre texto cifrado no sirve).
- trabajos.borrado_en: cuándo lo borró el usuario. Los que ya estaban borrados se marcan: los cancelados,
  y los completados cuyas pistas vencieron antes de lo que guarda el plan (borrarlos adelanta el vencimiento).

Revisión: 0009
Anterior: 0008
"""
from datetime import datetime, timedelta

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

NOMBRES = {"fk": "fk_%(table_name)s_%(column_0_name)s"}
CANCELADO = "Cancelado por el usuario"
# Margen: un vencimiento más de una hora antes de lo normal solo pasa si el usuario lo borró
MARGEN = timedelta(hours=1)


def _fecha(valor):
    if valor is None or isinstance(valor, datetime):
        return valor
    return datetime.fromisoformat(str(valor))


def _marcar_borrados(bind) -> None:
    from app import config

    planes = dict(bind.execute(sa.text(
        "SELECT s.usuario_id, p.nombre FROM suscripciones s JOIN planes p ON p.id = s.plan_id WHERE s.estado = 'activa'"
    )).all())
    filas = bind.execute(sa.text(
        "SELECT t.id, t.usuario_id, t.estado, t.mensaje_error, t.terminado_en, MAX(r.expira_en) "
        "FROM trabajos t LEFT JOIN resultados r ON r.trabajo_id = t.id "
        "GROUP BY t.id, t.usuario_id, t.estado, t.mensaje_error, t.terminado_en"
    )).all()
    for id_trabajo, usuario_id, estado, error, terminado, expira in filas:
        terminado, expira = _fecha(terminado), _fecha(expira)
        borrado = None
        if estado == "error" and error == CANCELADO:
            borrado = terminado
        elif estado == "completado" and terminado and expira:
            minutos = config.MINUTOS_GUARDADO_PLAN.get(planes.get(usuario_id, "gratis"), config.JOB_TTL_MINUTES)
            if expira < terminado + timedelta(minutes=minutos) - MARGEN:
                borrado = expira
        if borrado is not None:
            bind.execute(sa.text("UPDATE trabajos SET borrado_en = :b WHERE id = :id"), {"b": borrado, "id": id_trabajo})


def _cifrar_pagos(bind, cifrar: bool) -> None:
    from app import cifrado

    convertir = cifrado.cifrar if cifrar else cifrado.descifrar
    for id_metodo, token, ultimos4 in bind.execute(sa.text("SELECT id, token_pasarela, ultimos4 FROM metodos_pago")).all():
        claro = cifrado.descifrar(token)
        datos = {"id": id_metodo, "t": convertir(token), "u": convertir(ultimos4)}
        if cifrar:
            datos["h"] = cifrado.huella(claro)
            bind.execute(sa.text("UPDATE metodos_pago SET token_pasarela = :t, ultimos4 = :u, token_hash = :h WHERE id = :id"), datos)
        else:
            bind.execute(sa.text("UPDATE metodos_pago SET token_pasarela = :t, ultimos4 = :u WHERE id = :id"), datos)
    for id_sub, pre in bind.execute(sa.text("SELECT id, mp_preapproval_id FROM suscripciones WHERE mp_preapproval_id IS NOT NULL")).all():
        bind.execute(sa.text("UPDATE suscripciones SET mp_preapproval_id = :p WHERE id = :id"), {"p": convertir(pre), "id": id_sub})


def upgrade() -> None:
    with op.batch_alter_table("metodos_pago", naming_convention=NOMBRES) as lote:
        lote.alter_column("token_pasarela", type_=sa.String(255), existing_type=sa.String(64), existing_nullable=False)
        lote.alter_column("ultimos4", type_=sa.String(255), existing_type=sa.String(4), existing_nullable=False)
        lote.add_column(sa.Column("token_hash", sa.String(64)))
        lote.create_index("ix_metodos_pago_token_hash", ["token_hash"])
    with op.batch_alter_table("suscripciones", naming_convention=NOMBRES) as lote:
        lote.drop_index("ix_suscripciones_mp_preapproval_id")
        lote.alter_column("mp_preapproval_id", type_=sa.String(255), existing_type=sa.String(64))
    with op.batch_alter_table("trabajos", naming_convention=NOMBRES) as lote:
        lote.add_column(sa.Column("borrado_en", sa.DateTime))
    bind = op.get_bind()
    _cifrar_pagos(bind, cifrar=True)
    _marcar_borrados(bind)


def downgrade() -> None:
    bind = op.get_bind()
    _cifrar_pagos(bind, cifrar=False)
    with op.batch_alter_table("trabajos", naming_convention=NOMBRES) as lote:
        lote.drop_column("borrado_en")
    with op.batch_alter_table("suscripciones", naming_convention=NOMBRES) as lote:
        lote.alter_column("mp_preapproval_id", type_=sa.String(64), existing_type=sa.String(255))
        lote.create_index("ix_suscripciones_mp_preapproval_id", ["mp_preapproval_id"])
    with op.batch_alter_table("metodos_pago", naming_convention=NOMBRES) as lote:
        lote.drop_index("ix_metodos_pago_token_hash")
        lote.drop_column("token_hash")
        lote.alter_column("ultimos4", type_=sa.String(4), existing_type=sa.String(255), existing_nullable=False)
        lote.alter_column("token_pasarela", type_=sa.String(64), existing_type=sa.String(255), existing_nullable=False)
