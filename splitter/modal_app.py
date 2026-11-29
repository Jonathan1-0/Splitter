"""Separación de audio en la GPU de Modal, y conversiones de las pistas guardadas. Para subirlo:
    SPLITTER_GPU=L4 modal deploy modal_app.py     # splitter-gpu-l4 (gratis)
    SPLITTER_GPU=L40S modal deploy modal_app.py   # splitter-gpu-l40s (pro)

Las pistas terminadas viven en el Volume SPLITTER_VOLUMEN (app/almacen.py): la GPU las deja ahí en
FLAC con su vista previa en MP3, y `convertir`/`empaquetar` (solo CPU) hacen las descargas.
El servidor web (Render) casi no tiene CPU, así que no convierte audio.
"""
from __future__ import annotations

import os

import modal

SUPPORTED_GPUS = ("T4", "L4", "L40S")
GPU = os.environ.get("SPLITTER_GPU", "L4").upper()
if GPU not in SUPPORTED_GPUS:
    raise ValueError(f"SPLITTER_GPU debe ser uno de {SUPPORTED_GPUS}, no {GPU!r}")

APP_NAME = f"splitter-gpu-{GPU.lower()}"
# Si no hay una libre, usa la siguiente
# Pro (L40S): si no hay una libre, A100 (igual de rápida) y luego L4, para no esperar a que se libere una sola.
GPU_OPTIONS = {"L40S": ["L40S", "A100", "L4"], "L4": ["L4", "T4"]}.get(GPU, [GPU])
# GPUs a la vez. Igual que SPLITTER_PARALLEL_JOBS
MAX_CONTAINERS = int(os.environ.get("SPLITTER_MAX_CONTAINERS", "3"))
MODEL_DIR = "/models"
AUDIOS_DIR = "/audios"
VOLUMEN = os.environ.get("SPLITTER_VOLUMEN", "splitter-audios")

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg")
    # python-dotenv: app/config.py lo importa al arrancar
    .pip_install("audio-separator[gpu]==0.47.0", "audioread", "python-dotenv")
    # El contenedor necesita las mismas variables que al desplegar
    .env({
        "SPLITTER_MODEL_DIR": MODEL_DIR,
        "SPLITTER_DATA_DIR": "/tmp/splitter",
        "SPLITTER_GPU": GPU,
        "SPLITTER_MAX_CONTAINERS": str(MAX_CONTAINERS),
        "SPLITTER_AUTOCAST_2STEM": os.environ.get("SPLITTER_AUTOCAST_2STEM", "1"),
        "SPLITTER_MDXC_OVERLAP": os.environ.get("SPLITTER_MDXC_OVERLAP", "4"),
        "SPLITTER_VOLUMEN": VOLUMEN,
    })
    .add_local_python_source("app")
)
# Para convertir basta ffmpeg: arranca mucho más rápido que la imagen con los modelos
ligera = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg")
    .pip_install("python-dotenv")
    .env({"SPLITTER_DATA_DIR": "/tmp/splitter", "SPLITTER_VOLUMEN": VOLUMEN})
    .add_local_python_source("app")
)

models = modal.Volume.from_name("splitter-models", create_if_missing=True)
audios = modal.Volume.from_name(VOLUMEN, create_if_missing=True)
app = modal.App(APP_NAME, image=image)


@app.cls(
    gpu=GPU_OPTIONS,
    volumes={MODEL_DIR: models, AUDIOS_DIR: audios},
    timeout=20 * 60,
    max_containers=MAX_CONTAINERS,
    # Se apaga a los 2 minutos sin trabajo
    scaledown_window=2 * 60,
)
class Separator:
    @modal.enter()
    def setup(self) -> None:
        from app.engine import RealEngine

        self.engine = RealEngine()

    @modal.method()
    def calentar(self, preset: str) -> None:
        """Lo llama el servidor cuando un usuario Pro elige un archivo: el contenedor arranca y carga el modelo
        mientras el audio sube. Sin trabajo se apaga a los 2 minutos (scaledown_window), como siempre."""
        from app import config

        if preset in config.PRESETS:
            self.engine.precargar(preset)

    @modal.method()
    def device_info(self) -> dict:
        return self.engine.device_info()

    @modal.method()
    def separate(
        self, audio: bytes, filename: str, preset: str, progress_queue_id: str,
        carpeta: str | None = None, wanted: list[str] | None = None,
    ) -> dict:
        """Separa el audio y manda el avance a la cola.
        Con `carpeta`: deja en el Volume las pistas pedidas en FLAC y su vista previa en MP3,
        y devuelve solo sus nombres. Sin ella (servidor viejo): devuelve las pistas en FLAC."""
        import shutil
        import subprocess
        import tempfile
        import time
        from pathlib import Path

        started = time.perf_counter()
        progress = modal.Queue.from_id(progress_queue_id)
        progress.put({"value": 0.0})
        last = 0.0

        def report(fraction: float) -> None:
            nonlocal last
            if fraction - last >= 0.01:
                last = fraction
                progress.put({"value": fraction})

        work = Path(tempfile.mkdtemp())
        try:
            src = work / Path(filename).name
            src.write_bytes(audio)
            files_before = set(os.listdir(MODEL_DIR)) if os.path.isdir(MODEL_DIR) else set()
            files = self.engine.separate(src, work / "out", preset, report)
            if set(os.listdir(MODEL_DIR)) != files_before:
                models.commit()  # guarda el modelo descargado

            if carpeta:
                from app import media

                keep = media.pistas_pedidas(preset, files, wanted or list(files), src, work / "out")
                destino = _carpeta(carpeta)
                destino.mkdir(parents=True, exist_ok=True)
                for stem, wav in keep.items():
                    media.convertir_archivo(wav, destino / f"{stem}.flac", "flac")
                    media.convertir_archivo(wav, destino / f"{stem}.preview.mp3", "mp3", preview=True)
                audios.commit()
                return {"stems": list(keep), "stats": self._stats(started)}

            stems = {}
            for stem, wav in files.items():
                flac = wav.with_suffix(".flac")
                subprocess.run(
                    ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-c:a", "flac", str(flac)],
                    check=True,
                )
                stems[stem] = flac.read_bytes()

            return {"stems": stems, "stats": self._stats(started)}
        finally:
            # Limpia los temporales del trabajo
            shutil.rmtree(work, ignore_errors=True)

    def _stats(self, started: float) -> dict:
        import time

        timings = self.engine.last_timings
        return {
            "gpu": self.engine.device_info().get("device", GPU),
            "gpu_seconds": time.perf_counter() - started,
            "load_seconds": timings["load_seconds"],
            "separate_seconds": timings["separate_seconds"],
        }


def _carpeta(carpeta: str):
    """La carpeta del trabajo dentro del Volume (sin salirse de él)."""
    from pathlib import Path, PurePosixPath

    # Sin resolve(): en Modal el Volume montado es un enlace a otra ruta
    partes = PurePosixPath(carpeta)
    if not carpeta or partes.is_absolute() or ".." in partes.parts:
        raise ValueError(f"Carpeta inválida: {carpeta!r}")
    return Path(AUDIOS_DIR) / partes


_CONVERSION = dict(image=ligera, volumes={AUDIOS_DIR: audios}, timeout=10 * 60, cpu=2, scaledown_window=5 * 60)


@app.function(**_CONVERSION)
def convertir(carpeta: str, stem: str, formato: str) -> str:
    """Deja en el Volume la pista en `formato` ("preview" = MP3 para escuchar). Devuelve su nombre."""
    from app import config, media

    audios.reload()  # ver lo que otros contenedores guardaron
    d = _carpeta(carpeta)
    origen = d / f"{stem}.flac"
    if not origen.exists():
        raise FileNotFoundError(f"{carpeta}/{stem}.flac")
    if formato == "preview":
        destino = media.convertir_archivo(origen, d / f"{stem}.preview.mp3", "mp3", preview=True)
    elif formato in config.OUTPUT_FORMATS:
        destino = media.convertir_archivo(origen, d / f"{stem}.{formato}", formato)
    else:
        raise ValueError(f"Formato no soportado: {formato}")
    audios.commit()
    return destino.name


@app.function(**_CONVERSION)
def empaquetar(carpeta: str, stems: list[str], formato: str, nombre_base: str) -> str:
    """Deja en el Volume el ZIP con las pistas en `formato`. Devuelve su nombre."""
    import uuid
    import zipfile

    from app import config, media

    if formato not in config.OUTPUT_FORMATS:
        raise ValueError(f"Formato no soportado: {formato}")
    audios.reload()
    d = _carpeta(carpeta)
    zip_path = d / f"all.{formato}.zip"
    if not zip_path.exists():
        tmp = zip_path.with_name(f"{zip_path.name}.{uuid.uuid4().hex}.part")
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
                for stem in stems:
                    if stem in config.SOLO_ESCUCHA:
                        continue
                    origen = d / f"{stem}.flac"
                    if not origen.exists():
                        raise FileNotFoundError(f"{carpeta}/{stem}.flac")
                    pista = media.convertir_archivo(origen, d / f"{stem}.{formato}", formato)
                    zf.write(pista, arcname=f"{nombre_base} - {stem}.{formato}")
            tmp.replace(zip_path)
        finally:
            tmp.unlink(missing_ok=True)
        audios.commit()
    return zip_path.name
