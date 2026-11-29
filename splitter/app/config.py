"""Configuración. Cada valor se puede cambiar con su variable de entorno."""
import os
from pathlib import Path

from dotenv import load_dotenv


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Subidas y resultados
DATA_DIR = Path(os.getenv("SPLITTER_DATA_DIR", BASE_DIR / "data")).resolve()
# Modelos de IA (solo en Modal)
MODEL_DIR = Path(os.getenv("SPLITTER_MODEL_DIR", BASE_DIR / "models")).resolve()

MAX_UPLOAD_MB = _int("SPLITTER_MAX_UPLOAD_MB", 100)
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

# Tope de trabajos al día entre todos. 0 = sin límite
MAX_JOBS_PER_DAY = _int("SPLITTER_MAX_JOBS_PER_DAY", 100)

# Límites para quien no inicia sesión (por IP)
INVITADO_TRABAJOS_POR_DIA = _int("SPLITTER_INVITADO_TRABAJOS_POR_DIA", 5)
INVITADO_MINUTOS_AUDIO = _int("SPLITTER_INVITADO_MINUTOS_AUDIO", 5)
# 1 = el servidor está detrás de un proxy
BEHIND_PROXY = os.getenv("SPLITTER_BEHIND_PROXY", "0") == "1"

# Días que dura una sesión y un periodo del plan
DIAS_SESION = _int("SPLITTER_DIAS_SESION", 7)
DIAS_PERIODO = _int("SPLITTER_DIAS_PERIODO", 30)

# Minutos que se guardan los archivos de un trabajo
JOB_TTL_MINUTES = _int("SPLITTER_JOB_TTL_MINUTES", 60)
MINUTOS_GUARDADO_PLAN = {
    "gratis": _int("SPLITTER_MINUTOS_GUARDADO_GRATIS", 60),
    "pro": _int("SPLITTER_MINUTOS_GUARDADO_PRO", 7 * 24 * 60),
    "admin": _int("SPLITTER_MINUTOS_GUARDADO_PRO", 7 * 24 * 60),
}
# Pagos de Pro con Mercado Pago (México). Apagado por defecto: nadie puede contratar Pro hasta activarlos.
PAGOS_ACTIVOS = os.getenv("SPLITTER_PAGOS_ACTIVOS", "0") == "1"
MP_ACCESS_TOKEN = os.getenv("MP_ACCESS_TOKEN", "").strip()  # secreto: solo en el servidor
MP_PUBLIC_KEY = os.getenv("MP_PUBLIC_KEY", "").strip()  # pública: la usa el formulario de tarjeta
MP_WEBHOOK_SECRET = os.getenv("MP_WEBHOOK_SECRET", "").strip()  # firma de los avisos de Mercado Pago
# Solo con credenciales de PRUEBA: el pagador es el correo del formulario (debe ser un usuario de prueba @testuser.com)
MP_MODO_PRUEBA = os.getenv("MP_MODO_PRUEBA", "0") == "1"

# Planes con "Mis audios" (cada uno ve lo que guarda su plan)
PLANES_CON_HISTORIAL = {"gratis", "pro", "admin"}

# Los periodos se renuevan a esta hora (hora local de esta zona) del día de renovación
ZONA_HORARIA = os.getenv("SPLITTER_ZONA_HORARIA", "America/Mexico_City")
HORA_RENOVACION = _int("SPLITTER_HORA_RENOVACION", 1)

# Foto de perfil
MAX_FOTO_MB = _int("SPLITTER_MAX_FOTO_MB", 10)
MAX_FOTO_BYTES = MAX_FOTO_MB * 1024 * 1024

# Cuenta de administrador (opcional, solo en .env)
ADMIN_EMAIL = os.getenv("SPLITTER_ADMIN_EMAIL", "").strip().lower()
ADMIN_PASSWORD = os.getenv("SPLITTER_ADMIN_PASSWORD", "")
ADMIN_NOMBRE = os.getenv("SPLITTER_ADMIN_NOMBRE", "Administrador").strip() or "Administrador"
# Segunda cuenta de administrador (opcional)
ADMIN2_EMAIL = os.getenv("SPLITTER_ADMIN2_EMAIL", "").strip().lower()
ADMIN2_PASSWORD = os.getenv("SPLITTER_ADMIN2_PASSWORD", "")
ADMIN2_NOMBRE = os.getenv("SPLITTER_ADMIN2_NOMBRE", "Administrador").strip() or "Administrador"
# Trabajos a la vez. Igual que SPLITTER_MAX_CONTAINERS en modal_app.py
PARALLEL_JOBS = _int("SPLITTER_PARALLEL_JOBS", 3)

MAX_QUEUE = _int("SPLITTER_MAX_QUEUE", 20)

# "modal" o "fake" (tonos de prueba)
ENGINE = os.getenv("SPLITTER_ENGINE", "modal").lower()
MODAL_APP = os.getenv("SPLITTER_MODAL_APP", "splitter-gpu-l4")
# App con GPU más rápida para Pro y admin. Vacío = la misma que MODAL_APP
MODAL_APP_PRO = os.getenv("SPLITTER_MODAL_APP_PRO", "splitter-gpu-l40s")
# Minutos que se espera una GPU. 0 = sin límite
MODAL_START_MINUTES = _int("SPLITTER_MODAL_START_MINUTES", 5)
# Pro: si su GPU (MODAL_APP_PRO) no arranca en estos segundos, el mismo trabajo se manda también a la de
# MODAL_APP (suele estar encendida) y se queda la que empiece primero. 0 = sin respaldo
MODAL_RESPALDO_SEGUNDOS = _int("SPLITTER_MODAL_RESPALDO_SEGUNDOS", 20)
# Pro: al elegir un archivo se enciende su GPU y se carga el modelo mientras sube (se apaga sola a los 2 min)
MODAL_CALENTAR = os.getenv("SPLITTER_MODAL_CALENTAR", "1") == "1"
# Volume de Modal donde se guardan las pistas de las cuentas (el disco del servidor es solo caché).
# Vacío = solo en disco. Con el motor de prueba (fake) va vacío por defecto.
VOLUMEN = os.getenv("SPLITTER_VOLUMEN", "splitter-audios" if ENGINE == "modal" else "").strip()

# Quién puede llamar a la API desde otra página. Vacío = solo la misma página (lo normal,
# porque la API sirve el front). Ejemplo: https://splitter.mx,https://www.splitter.mx
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("SPLITTER_ALLOWED_ORIGINS", "").split(",") if o.strip()]

# Límites contra quien prueba contraseñas o crea cuentas en masa
LOGIN_POR_IP = _int("SPLITTER_LOGIN_POR_IP", 30)  # intentos cada 15 min por IP
# Intentos de pagar Pro cada 15 min por cuenta: frena a quien prueba tarjetas robadas una tras otra
PAGOS_POR_CUENTA = _int("SPLITTER_PAGOS_POR_CUENTA", 5)
LOGIN_FALLOS_POR_CUENTA = _int("SPLITTER_LOGIN_FALLOS_POR_CUENTA", 8)  # fallos cada 15 min por correo
REGISTROS_POR_IP = _int("SPLITTER_REGISTROS_POR_IP", 10)  # cuentas nuevas por hora por IP
CORREOS_POR_CUENTA = _int("SPLITTER_CORREOS_POR_CUENTA", 5)  # correos de verificación por hora

# Días que se guarda la fila de un trabajo (sin audio) antes de borrarla de la base
DIAS_HISTORIAL_TRABAJOS = _int("SPLITTER_DIAS_HISTORIAL_TRABAJOS", 90)

# Horas que sirve el enlace para confirmar el correo
HORAS_VERIFICACION = _int("SPLITTER_HORAS_VERIFICACION", 48)

ALLOWED_INPUT_EXT = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".wma", ".aiff", ".aif"}

# Formatos de descarga
OUTPUT_FORMATS = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "ogg": "audio/ogg",
    "m4a": "audio/mp4",
}
PREVIEW_BITRATE = "128k"

# Hace el modelo de voz más rápido
AUTOCAST_VOCALS = os.getenv("SPLITTER_AUTOCAST_2STEM", "1") == "1"

# Opciones de separación
PRESETS = {
    "2stem": {
        "label": "Voz e instrumental",
        "model": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "stems": ["vocals", "instrumental"],
        "autocast": AUTOCAST_VOCALS,
    },
    # Instrumentos: 6 pistas con htdemucs_6s. Los ids "4stem" se conservan para no romper
    # el historial guardado (antes eran 4 pistas). La calidad cambia las pasadas del modelo:
    # shifts = veces que se separa el audio desplazado y se promedia; overlap = solapamiento entre fragmentos.
    "4stem": {
        "label": "Voz, batería, bajo, guitarra, piano y otros (mejor calidad)",
        "model": "htdemucs_6s.yaml",
        "stems": ["vocals", "drums", "bass", "guitar", "piano", "other"],
        "demucs": {"shifts": 2, "overlap": 0.5},
        "mejor_calidad": True,  # solo plan pro
    },
    "4stem_fast": {
        "label": "Voz, batería, bajo, guitarra, piano y otros (rápida)",
        "model": "htdemucs_6s.yaml",
        "stems": ["vocals", "drums", "bass", "guitar", "piano", "other"],
        "demucs": {"shifts": 1, "overlap": 0.25},
    },
    "denoise": {
        "label": "Limpiar ruido: deja solo la voz (quita música y ruido de fondo)",
        "stems": ["voice"],
        # Pista extra para comparar: el original menos la voz limpia. Solo se escucha, no se descarga.
        "pista_comparar": {"stem": "noise", "de": "voice"},
        # Primero se separa la voz y después se limpia
        "steps": [
            {
                "model": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
                "autocast": AUTOCAST_VOCALS,
                "stems": {"vocals": "voz_tmp"},
            },
            {
                "input": "voz_tmp",
                "model": "denoise_mel_band_roformer_aufr33_sdr_27.9959.ckpt",
                "stems": {"dry": "voice"},
            },
        ],
    },
}
DEFAULT_PRESET = "2stem"
# Pistas que solo se escuchan en la página: no se descargan ni van en el ZIP
SOLO_ESCUCHA = {"noise"}

# Con 2 tarda la mitad, con un poco menos de calidad
MDXC_OVERLAP = _int("SPLITTER_MDXC_OVERLAP", 4)

# Recuperar contraseña y entrar con Google o Facebook
# Dirección de la página. Vacía = la misma con la que se abrió
PUBLIC_URL = os.getenv("SPLITTER_PUBLIC_URL", "").rstrip("/")
# Clave para firmar enlaces (recuperación, verificación y descargas). Debe estar en .env:
# sin ella se inventa una al arrancar y los enlaces dejan de servir al reiniciar.
SECRET_KEY = os.getenv("SPLITTER_SECRET_KEY", "")

# Errores a Sentry (opcional): la dirección DSN del proyecto
SENTRY_DSN = os.getenv("SPLITTER_SENTRY_DSN", "").strip()
# Logs en JSON (una línea por evento), útil en producción
LOGS_JSON = os.getenv("SPLITTER_LOGS_JSON", "0") == "1"
# Contacto que aparece en las páginas legales y en los correos
CONTACTO_EMAIL = os.getenv("SPLITTER_CONTACTO_EMAIL", "").strip()
MINUTOS_RECUPERACION = _int("SPLITTER_MINUTOS_RECUPERACION", 30)

# Correo de salida. Sin SMTP_USER el enlace sale en la terminal
SMTP_HOST = os.getenv("SPLITTER_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = _int("SPLITTER_SMTP_PORT", 587)
SMTP_USER = os.getenv("SPLITTER_SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SPLITTER_SMTP_PASSWORD", "")
# Desde qué dirección y con qué nombre salen los correos. Vacío = SMTP_USER.
# Con dominio propio, por ejemplo: no-responder@splitter.mx (en Resend el usuario SMTP es "resend")
SMTP_FROM = os.getenv("SPLITTER_SMTP_FROM", "").strip()
SMTP_NOMBRE = os.getenv("SPLITTER_SMTP_NOMBRE", "Splitter").strip() or "Splitter"

# Claves de Google y Facebook
GOOGLE_CLIENT_ID = os.getenv("SPLITTER_GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("SPLITTER_GOOGLE_CLIENT_SECRET", "").strip()
FACEBOOK_APP_ID = os.getenv("SPLITTER_FACEBOOK_APP_ID", "").strip()
FACEBOOK_APP_SECRET = os.getenv("SPLITTER_FACEBOOK_APP_SECRET", "").strip()
