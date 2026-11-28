"""Pagos con Mercado Pago: datos de la suscripción de cobro y cobros únicos.

- suscripciones: mp_preapproval_id (índice), mp_estado e intentos_fallidos.
- pagos.id_transaccion pasa a ser único: el webhook puede llegar repetido y no duplica el cobro.
- El plan pro cuesta 89 MXN.
- metodos_pago.token_pasarela ahora guarda el id de la suscripción de Mercado Pago (sin cambio de columna).

Revisión: 0008
Anterior: 0007
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

NOMBRES = {"fk": "fk_%(table_name)s_%(column_0_name)s"}


def upgrade() -> None:
    with op.batch_alter_table("suscripciones", naming_convention=NOMBRES) as lote:
        lote.add_column(sa.Column("mp_preapproval_id", sa.String(64)))
        lote.add_column(sa.Column("mp_estado", sa.String(20)))
        lote.add_column(sa.Column("intentos_fallidos", sa.Integer, nullable=False, server_default="0"))
        lote.create_index("ix_suscripciones_mp_preapproval_id", ["mp_preapproval_id"])
    with op.batch_alter_table("pagos", naming_convention=NOMBRES) as lote:
        lote.create_unique_constraint("uq_pagos_id_transaccion", ["id_transaccion"])
    op.execute(sa.text("UPDATE planes SET precio_mensual = 89 WHERE nombre = 'pro'"))


def downgrade() -> None:
    op.execute(sa.text("UPDATE planes SET precio_mensual = 99 WHERE nombre = 'pro'"))
    with op.batch_alter_table("pagos", naming_convention=NOMBRES) as lote:
        lote.drop_constraint("uq_pagos_id_transaccion", type_="unique")
    with op.batch_alter_table("suscripciones", naming_convention=NOMBRES) as lote:
        lote.drop_index("ix_suscripciones_mp_preapproval_id")
        lote.drop_column("intentos_fallidos")
        lote.drop_column("mp_estado")
        lote.drop_column("mp_preapproval_id")
