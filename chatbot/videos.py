"""Geração de vídeos pelo OpenRouter (sem Qt: a janela está em videos_gui.py).

A API de vídeo é assíncrona: POST /videos devolve um trabalho, que se vai consultando
até acabar, e no fim descarrega-se o .mp4 de /videos/{id}/content. Cada vídeo fica em
~/.local/share/chatbot/videos/, com um .json ao lado (pedido, modelo, custo, …) e, se
houver ffmpeg, uma miniatura .jpg.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import httpx

from chat import DADOS, ErroAPI, OpenRouter, _mensagem_erro
from imagens import data_url

VIDEOS = DADOS / "videos"
FIM = {"completed", "failed", "cancelled", "expired"}
INTERVALO = 10  # segundos entre consultas ao estado


def modelos_de_video(cli: OpenRouter) -> dict[str, dict]:
    """Os modelos de vídeo têm uma lista própria, com durações, resoluções e preços."""
    try:
        r = cli.http.get("/videos/models")
    except httpx.HTTPError as e:
        raise ErroAPI(f"sem ligação: {e}") from e
    if r.status_code != 200:
        raise ErroAPI(_mensagem_erro(r))
    return {m["id"]: m for m in r.json().get("data", [])}


def preco_por_segundo(modelo: dict | None, audio: bool = True) -> tuple[float, float] | None:
    """Mínimo e máximo por segundo entre os SKUs do modelo (os nomes dos SKUs variam;
    quando dá, separa os que têm áudio dos que não têm)."""
    if not modelo:
        return None
    skus = modelo.get("pricing_skus") or {}
    precos = []
    for nome, valor in skus.items():
        try:
            p = float(valor)
        except (TypeError, ValueError):
            continue
        nome = nome.lower()
        com_audio = "audio" in nome and "no_audio" not in nome and "without" not in nome
        sem_audio = "no_audio" in nome or "without" in nome
        if (audio and sem_audio) or (not audio and com_audio):
            continue
        precos.append(p)
    if not precos:  # se o filtro tirou tudo, usa todos
        precos = [float(v) for v in skus.values() if _numero(v)]
    return (min(precos), max(precos)) if precos else None


def _numero(v) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


@dataclass
class Video:
    ficheiro: str                 # caminho do .mp4
    pedido: str
    modelo: str
    duracao: int = 0
    resolucao: str = ""
    proporcao: str = ""
    audio: bool = True
    custo: float = 0.0
    primeira_frame: str = ""
    criada: str = ""

    @property
    def caminho(self) -> Path:
        return Path(self.ficheiro)

    @property
    def meta(self) -> Path:
        return self.caminho.with_suffix(".json")

    @property
    def miniatura(self) -> Path:
        return self.caminho.with_suffix(".jpg")

    def guardar_meta(self) -> None:
        self.meta.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")

    def apagar(self) -> None:
        for f in (self.caminho, self.meta, self.miniatura):
            f.unlink(missing_ok=True)


def fazer_miniatura(video: Path) -> Path | None:
    """Tira uma frame com o ffmpeg, se estiver instalado."""
    if not shutil.which("ffmpeg"):
        return None
    destino = video.with_suffix(".jpg")
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1", "-i", str(video),
                        "-frames:v", "1", "-vf", "scale=320:-2", str(destino)],
                       check=True, timeout=30, capture_output=True)
    except (subprocess.SubprocessError, OSError):
        return None
    return destino if destino.exists() else None


def videos_guardados() -> list[Video]:
    """Do mais recente para o mais antigo. Vídeos sem .json também aparecem."""
    if not VIDEOS.is_dir():
        return []
    lista = []
    for f in VIDEOS.glob("*.mp4"):
        v = None
        if f.with_suffix(".json").exists():
            try:
                d = json.loads(f.with_suffix(".json").read_text(encoding="utf-8"))
                d["ficheiro"] = str(f)
                v = Video(**{k: x for k, x in d.items() if k in Video.__dataclass_fields__})
            except (OSError, ValueError, TypeError):
                v = None
        if v is None:
            v = Video(str(f), "", "", criada=datetime.fromtimestamp(f.stat().st_mtime).isoformat())
        lista.append(v)
    lista.sort(key=lambda v: v.criada or v.caminho.name, reverse=True)
    return lista


def gerar(cli: OpenRouter, modelo: str, pedido: str, duracao: int | None = None,
          resolucao: str | None = None, proporcao: str | None = None, audio: bool = True,
          primeira_frame: Path | None = None, parar: threading.Event | None = None,
          progresso: Callable[[str, int | None], None] | None = None) -> Video | None:
    """Submete o vídeo, espera que acabe e guarda-o. Devolve None se se carregar em parar."""
    corpo: dict = {"model": modelo, "prompt": pedido}
    if duracao:
        corpo["duration"] = duracao
    if resolucao:
        corpo["resolution"] = resolucao
    if proporcao:
        corpo["aspect_ratio"] = proporcao
    if not audio:
        corpo["generate_audio"] = False
    if primeira_frame:
        corpo["frame_images"] = [{"type": "image_url", "image_url": {"url": data_url(primeira_frame)},
                                  "frame_type": "first_frame"}]
    try:
        r = cli.http.post("/videos", json=corpo)
        if r.status_code not in (200, 201, 202):
            raise ErroAPI(_mensagem_erro(r))
        trabalho = r.json()
        id_trabalho = trabalho["id"]
        url = trabalho.get("polling_url") or f"/videos/{id_trabalho}"
        if url.startswith("/api/v1"):
            url = url.removeprefix("/api/v1")  # o cliente já tem o /api/v1 no base_url

        estado: dict = trabalho
        while estado.get("status") not in FIM:
            for _ in range(INTERVALO):
                if parar is not None and parar.is_set():
                    return None
                time.sleep(1)
            r = cli.http.get(url)
            if r.status_code != 200:
                raise ErroAPI(_mensagem_erro(r))
            estado = r.json()
            if progresso:
                progresso(estado.get("status", "?"), estado.get("progress"))

        if estado["status"] != "completed":
            erro = estado.get("error")
            if isinstance(erro, dict):
                erro = erro.get("message")
            raise ErroAPI(erro or f"o vídeo acabou com o estado «{estado['status']}»")

        # logo a seguir a acabar, o ficheiro pode ainda não estar guardado (dá 404)
        for tentativa in range(6):
            r = cli.http.get(f"/videos/{id_trabalho}/content")
            if r.status_code == 200:
                break
            if r.status_code != 404 or tentativa == 5:
                raise ErroAPI(_mensagem_erro(r))
            time.sleep(5)
    except httpx.HTTPError as e:
        raise ErroAPI(f"falha de rede: {e}") from e

    VIDEOS.mkdir(parents=True, exist_ok=True)
    agora = datetime.now()
    caminho = VIDEOS / (agora.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4] + ".mp4")
    caminho.write_bytes(r.content)
    custo = float((estado.get("usage") or {}).get("cost") or 0)
    v = Video(str(caminho), pedido, modelo, duracao or 0, resolucao or "", proporcao or "", audio,
              custo, str(primeira_frame or ""), agora.isoformat(timespec="seconds"))
    v.guardar_meta()
    fazer_miniatura(caminho)
    return v
