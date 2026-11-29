"""Las migraciones crean la misma base que describen los modelos, y una base de antes
de Alembic (como la de producción) se actualiza sin perder datos."""
import tempfile
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app import config
from app.database import Base
from app.seed import migrar


def _motor():
    ruta = Path(tempfile.mkdtemp()) / "m.db"
    return create_engine(f"sqlite:///{ruta}")


def test_base_nueva_igual_a_los_modelos():
    motor = _motor()
    migrar(motor)
    with motor.connect() as conexion:
        diferencias = compare_metadata(MigrationContext.configure(conexion), Base.metadata)
    assert diferencias == []


def test_base_de_antes_de_alembic_se_actualiza():
    motor = _motor()
    # Así quedaba una base creada con create_all antes de Alembic: las 8 tablas, sin alembic_version
    migrar(motor, "0001")
    with motor.begin() as c:
        c.execute(text("DROP TABLE alembic_version"))
        c.execute(text("INSERT INTO usuarios (email, nombre, password_hash, estado, creado_en) "
                       "VALUES ('viejo@example.com', 'Viejo', 'x', 'activo', '2026-01-01')"))
    migrar(motor)
    columnas = {c["name"] for c in inspect(motor).get_columns("usuarios")}
    assert {"telefono", "foto", "proveedor", "email_verificado", "totp_activo", "google_id"} <= columnas
    with motor.connect() as c:
        fila = c.execute(text("SELECT email, proveedor, email_verificado, totp_activo FROM usuarios")).one()
        version = c.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert tuple(fila) == ("viejo@example.com", "email", 0, 0)
    assert version == "0009"


def test_con_las_columnas_de_perfil_ya_puestas():
    """Como Aiven: ya tenía telefono/foto/proveedor (agregadas al arrancar) pero no alembic_version."""
    motor = _motor()
    migrar(motor, "0002")
    with motor.begin() as c:
        c.execute(text("DROP TABLE alembic_version"))
    migrar(motor)
    assert "email_verificado" in {c["name"] for c in inspect(motor).get_columns("usuarios")}
    assert "cancelar_al_final" in {c["name"] for c in inspect(motor).get_columns("suscripciones")}


def test_migrar_una_base_con_datos():
    """Con filas que apuntan a usuarios (sesiones, suscripciones), las migraciones no deben fallar."""
    motor = _motor()
    migrar(motor, "0003")
    with motor.begin() as c:
        c.execute(text("PRAGMA foreign_keys=ON"))
        c.execute(text("INSERT INTO usuarios (id, email, nombre, password_hash, estado, creado_en, proveedor, email_verificado) "
                       "VALUES (1, 'a@example.com', 'A', 'x', 'activo', '2026-01-01', 'email', 0)"))
        c.execute(text("INSERT INTO sesiones (usuario_id, token, expira_en, creado_en) VALUES (1, 't', '2027-01-01', '2026-01-01')"))
        c.execute(text("INSERT INTO planes (id, nombre, precio_mensual, trabajos_por_mes, minutos_max_audio, mejor_calidad) "
                       "VALUES (1, 'gratis', 0, 5, 5, 0)"))
        c.execute(text("INSERT INTO suscripciones (usuario_id, plan_id, estado, inicio_periodo, fin_periodo) "
                       "VALUES (1, 1, 'activa', '2026-01-01', '2026-02-01')"))
    migrar(motor)
    with motor.connect() as c:
        assert c.execute(text("SELECT count(*) FROM sesiones")).scalar() == 1
        assert c.execute(text("SELECT totp_activo, google_id, tiene_password FROM usuarios")).one() == (0, None, 1)


def test_cuentas_de_google_quedan_sin_contrasena_propia():
    motor = _motor()
    migrar(motor, "0004")
    with motor.begin() as c:
        for i, proveedor in enumerate(("email", "google", "facebook"), start=1):
            c.execute(text("INSERT INTO usuarios (id, email, nombre, password_hash, estado, creado_en, proveedor) "
                           f"VALUES ({i}, '{proveedor}@example.com', 'X', 'x', 'activo', '2026-01-01', '{proveedor}')"))
    migrar(motor)
    with motor.connect() as c:
        filas = dict(c.execute(text("SELECT proveedor, tiene_password FROM usuarios")).all())
    assert filas == {"email": 1, "google": 0, "facebook": 0}


def _base_0006_con_trabajo():
    """Base en 0006 con un usuario, una sesión y un trabajo con dos pistas y un resultado."""
    motor = _motor()
    migrar(motor, "0006")
    with motor.begin() as c:
        c.execute(text("INSERT INTO usuarios (id, email, nombre, password_hash, estado, creado_en, proveedor) "
                       "VALUES (1, 'a@example.com', 'A', 'x', 'activo', '2026-01-01', 'email')"))
        c.execute(text("INSERT INTO sesiones (usuario_id, token, expira_en, creado_en) VALUES (1, 't', '2027-01-01', '2026-01-01')"))
        c.execute(text("INSERT INTO trabajos (id, usuario_id, nombre_original, tamano_bytes, preset, pistas_pedidas, "
                       "estado, progreso, creado_en) VALUES ('t1', 1, 'x.mp3', 10, '4stem', 'drums,vocals', "
                       "'completado', 100, '2026-01-01')"))
        c.execute(text("INSERT INTO resultados (trabajo_id, stem, ruta_archivo, expira_en) VALUES ('t1', 'drums', '/x', '2027-01-01')"))
    return motor


def test_pistas_pasan_a_su_tabla():
    motor = _base_0006_con_trabajo()
    migrar(motor)
    with motor.connect() as c:
        assert c.execute(text("SELECT stem FROM trabajo_pistas WHERE trabajo_id = 't1' ORDER BY orden")).scalars().all() == ["drums", "vocals"]
        assert c.execute(text("SELECT count(*) FROM resultados")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM sesiones")).scalar() == 1
    assert "pistas_pedidas" not in {c["name"] for c in inspect(motor).get_columns("trabajos")}


def test_checks_rechazan_valores_inventados():
    motor = _base_0006_con_trabajo()
    migrar(motor)
    for sql in (
        "UPDATE usuarios SET estado = 'zombi'",
        "UPDATE trabajos SET progreso = 150",
        "UPDATE trabajos SET preset = '9stem'",
        "INSERT INTO planes (nombre, precio_mensual, trabajos_por_mes, minutos_max_audio, mejor_calidad) VALUES ('x', -1, 0, 5, 0)",
    ):
        with pytest.raises(IntegrityError), motor.begin() as c:
            c.execute(text(sql))


def test_borrar_trabajo_y_usuario_en_cascada():
    motor = _base_0006_con_trabajo()
    migrar(motor)
    with motor.begin() as c:
        c.execute(text("PRAGMA foreign_keys=ON"))
        c.execute(text("DELETE FROM usuarios WHERE id = 1"))
    with motor.connect() as c:
        for tabla in ("sesiones", "trabajos", "trabajo_pistas", "resultados"):
            assert c.execute(text(f"SELECT count(*) FROM {tabla}")).scalar() == 0, tabla


def test_0007_se_puede_deshacer():
    motor = _base_0006_con_trabajo()
    migrar(motor)
    ajustes = Config(str(config.BASE_DIR / "alembic.ini"))
    ajustes.set_main_option("script_location", str(config.BASE_DIR / "migraciones"))
    with motor.connect() as conexion:
        conexion.exec_driver_sql("PRAGMA foreign_keys=OFF")  # igual que migrar()
        conexion.commit()
        with conexion.begin():
            ajustes.attributes["conexion"] = conexion
            command.downgrade(ajustes, "0006")
    with motor.connect() as c:
        assert c.execute(text("SELECT pistas_pedidas FROM trabajos")).scalar() == "drums,vocals"
    assert "trabajo_pistas" not in inspect(motor).get_table_names()


def _base_0007_con_pago():
    """Base en 0007 con un plan pro a 99 y un pago ya hecho."""
    motor = _motor()
    migrar(motor, "0007")
    with motor.begin() as c:
        c.execute(text("INSERT INTO usuarios (id, email, nombre, password_hash, estado, creado_en) VALUES (1, 'a@a.com', 'A', 'x', 'activo', '2026-01-01')"))
        c.execute(text("INSERT INTO planes (id, nombre, precio_mensual, trabajos_por_mes, minutos_max_audio, mejor_calidad) VALUES (1, 'pro', 99, 0, 20, 1)"))
        c.execute(text("INSERT INTO suscripciones (id, usuario_id, plan_id, estado, inicio_periodo, fin_periodo) VALUES (1, 1, 1, 'activa', '2026-01-01', '2026-02-01')"))
        c.execute(text("INSERT INTO metodos_pago (id, usuario_id, marca, ultimos4, token_pasarela) VALUES (1, 1, 'Visa', '4242', 'tok_sim_x')"))
        c.execute(text("INSERT INTO pagos (suscripcion_id, metodo_pago_id, monto, moneda, estado, id_transaccion, fecha) VALUES (1, 1, 99, 'MXN', 'pagado', 'txn_sim_1', '2026-01-01')"))
    return motor


def test_0008_mercado_pago():
    motor = _base_0007_con_pago()
    migrar(motor, "0008")
    columnas = {c["name"] for c in inspect(motor).get_columns("suscripciones")}
    assert {"mp_preapproval_id", "mp_estado", "intentos_fallidos"} <= columnas
    assert "ix_suscripciones_mp_preapproval_id" in {i["name"] for i in inspect(motor).get_indexes("suscripciones")}
    with motor.connect() as c:
        assert float(c.execute(text("SELECT precio_mensual FROM planes WHERE nombre = 'pro'")).scalar()) == 89
        assert c.execute(text("SELECT intentos_fallidos FROM suscripciones")).scalar() == 0  # lo que ya había queda en 0
        assert c.execute(text("SELECT id_transaccion FROM pagos")).scalar() == "txn_sim_1"
    # El id de cobro es único: un webhook repetido no puede duplicar el pago
    with pytest.raises(IntegrityError), motor.begin() as c:
        c.execute(text("INSERT INTO pagos (suscripcion_id, metodo_pago_id, monto, moneda, estado, id_transaccion, fecha) VALUES (1, 1, 89, 'MXN', 'pagado', 'txn_sim_1', '2026-02-01')"))


def test_0008_se_puede_deshacer():
    motor = _base_0007_con_pago()
    migrar(motor)
    ajustes = Config(str(config.BASE_DIR / "alembic.ini"))
    ajustes.set_main_option("script_location", str(config.BASE_DIR / "migraciones"))
    with motor.connect() as conexion:
        conexion.exec_driver_sql("PRAGMA foreign_keys=OFF")  # igual que migrar()
        conexion.commit()
        with conexion.begin():
            ajustes.attributes["conexion"] = conexion
            command.downgrade(ajustes, "0007")
    assert "mp_estado" not in {c["name"] for c in inspect(motor).get_columns("suscripciones")}
    with motor.connect() as c:
        assert float(c.execute(text("SELECT precio_mensual FROM planes WHERE nombre = 'pro'")).scalar()) == 99


def _bajar_a_0007(motor):
    ajustes = Config(str(config.BASE_DIR / "alembic.ini"))
    ajustes.set_main_option("script_location", str(config.BASE_DIR / "migraciones"))
    with motor.connect() as conexion:
        conexion.exec_driver_sql("PRAGMA foreign_keys=OFF")  # igual que migrar()
        conexion.commit()
        with conexion.begin():
            ajustes.attributes["conexion"] = conexion
            command.downgrade(ajustes, "0007")


def test_0008_sube_baja_y_vuelve_a_subir_sin_perder_datos():
    motor = _base_0007_con_pago()
    migrar(motor)
    _bajar_a_0007(motor)
    migrar(motor)  # otra vez a 0008
    with motor.connect() as c:
        assert c.execute(text("SELECT id_transaccion FROM pagos")).scalar() == "txn_sim_1"
        assert c.execute(text("SELECT count(*) FROM usuarios")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM suscripciones")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM metodos_pago")).scalar() == 1
        assert float(c.execute(text("SELECT precio_mensual FROM planes WHERE nombre = 'pro'")).scalar()) == 89


def test_0008_con_pagos_de_id_repetido_no_falla():
    motor = _base_0007_con_pago()
    with motor.begin() as c:  # una base vieja sin restricción única: el mismo id dos veces
        c.execute(text("INSERT INTO pagos (suscripcion_id, metodo_pago_id, monto, moneda, estado, id_transaccion, fecha) VALUES (1, 1, 99, 'MXN', 'pagado', 'txn_sim_1', '2026-02-01')"))
        c.execute(text("INSERT INTO pagos (suscripcion_id, metodo_pago_id, monto, moneda, estado, id_transaccion, fecha) VALUES (1, 1, 99, 'MXN', 'pagado', 'txn_sim_1', '2026-03-01')"))
    migrar(motor)
    with motor.connect() as c:
        ids = [f[0] for f in c.execute(text("SELECT id_transaccion FROM pagos ORDER BY id"))]
    assert len(ids) == 3 and len(set(ids)) == 3 and ids[0] == "txn_sim_1"  # no se borró ninguno


def _base_0008_con_datos():
    """Base en 0008 con datos de pago en claro y trabajos: uno borrado, uno cancelado, uno vigente y uno vencido."""
    motor = _base_0007_con_pago()
    migrar(motor, "0008")
    with motor.begin() as c:
        c.execute(text("UPDATE suscripciones SET mp_preapproval_id = 'pre_123', fin_periodo = '2099-01-01'"))
        for id_t, estado, error, terminado in (
            ("borrado", "completado", None, "2026-01-01 10:00:00"),
            ("cancelado", "error", "Cancelado por el usuario", "2026-01-01 10:00:00"),
            ("vigente", "completado", None, "2026-01-01 10:00:00"),
            ("vencido", "completado", None, "2026-01-01 10:00:00"),
        ):
            c.execute(text("INSERT INTO trabajos (id, usuario_id, nombre_original, tamano_bytes, preset, estado, progreso, mensaje_error, creado_en, terminado_en) "
                           "VALUES (:id, 1, 'a.mp3', 1, '2stem', :e, 100, :m, '2026-01-01 09:59:00', :t)"), {"id": id_t, "e": estado, "m": error, "t": terminado})
        # Pro guarda 7 días: borrado a los 10 minutos, vigente y vencido con su semana completa
        for id_t, expira in (("borrado", "2026-01-01 10:10:00"), ("vigente", "2026-01-08 10:00:00"), ("vencido", "2026-01-08 10:00:00")):
            c.execute(text("INSERT INTO resultados (trabajo_id, stem, ruta_archivo, expira_en) VALUES (:t, 'vocals', 'x', :e)"), {"t": id_t, "e": expira})
    return motor


def test_0009_cifra_los_datos_de_pago_y_marca_los_borrados():
    from app import cifrado

    motor = _base_0008_con_datos()
    migrar(motor)
    with motor.connect() as c:
        token, ultimos4, huella = c.execute(text("SELECT token_pasarela, ultimos4, token_hash FROM metodos_pago")).one()
        pre = c.execute(text("SELECT mp_preapproval_id FROM suscripciones")).scalar()
        borrados = {f[0] for f in c.execute(text("SELECT id FROM trabajos WHERE borrado_en IS NOT NULL"))}
    # En la base no queda nada en claro, y se descifra con la llave
    assert "tok_sim_x" not in token and "4242" not in ultimos4 and "pre_123" not in pre
    assert cifrado.descifrar(token) == "tok_sim_x" and cifrado.descifrar(ultimos4) == "4242" and cifrado.descifrar(pre) == "pre_123"
    assert huella == cifrado.huella("tok_sim_x")
    assert borrados == {"borrado", "cancelado"}


def test_0009_se_puede_deshacer_y_rehacer():
    motor = _base_0008_con_datos()
    migrar(motor)
    ajustes = Config(str(config.BASE_DIR / "alembic.ini"))
    ajustes.set_main_option("script_location", str(config.BASE_DIR / "migraciones"))
    with motor.connect() as conexion:
        conexion.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conexion.commit()
        with conexion.begin():
            ajustes.attributes["conexion"] = conexion
            command.downgrade(ajustes, "0008")
    with motor.connect() as c:
        assert tuple(c.execute(text("SELECT token_pasarela, ultimos4 FROM metodos_pago")).one()) == ("tok_sim_x", "4242")
        assert c.execute(text("SELECT mp_preapproval_id FROM suscripciones")).scalar() == "pre_123"
    assert "borrado_en" not in {c["name"] for c in inspect(motor).get_columns("trabajos")}
    migrar(motor)
    with motor.connect() as c:
        assert c.execute(text("SELECT count(*) FROM metodos_pago WHERE token_hash IS NOT NULL")).scalar() == 1
