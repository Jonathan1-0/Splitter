# ATENCIÓN: esta migración corre SOLA al arrancar el servidor (seed.preparar_base -> migrar) y modifica la
# base de producción (Aiven): agrega columnas a suscripciones, vuelve único pagos.id_transaccion y cambia
# el precio del plan pro. Haz un RESPALDO de la base antes de desplegar esta versión.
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


def _desduplicar_transacciones() -> None:
    """Una base vieja podría tener dos pagos con el mismo id_transaccion; con la restricción única la
    migración fallaría. Al repetido se le agrega el id de su fila (se conserva el primero, no se borra nada)."""
    bind = op.get_bind()
    vistos = set()
    for id_pago, transaccion in bind.execute(sa.text("SELECT id, id_transaccion FROM pagos ORDER BY id")).all():
        if transaccion in vistos:
            nuevo = f"{transaccion[:50]}_dup{id_pago}"
            bind.execute(sa.text("UPDATE pagos SET id_transaccion = :nuevo WHERE id = :id"), {"nuevo": nuevo, "id": id_pago})
        else:
            vistos.add(transaccion)


def upgrade() -> None:
    _desduplicar_transacciones()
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
