"""Geração de imagens pelo OpenRouter (sem Qt: a janela está em imagens_gui.py).

Os modelos de imagem usam o mesmo /chat/completions com ``modalities: ["image", "text"]``;
as imagens vêm em base64 (data URL) no fim da resposta. Cada imagem fica guardada em
~/.local/share/chatbot/imagens/, com um .json ao lado (pedido, modelo, custo, …).
"""

from __future__ import annotations

import base64
import json
import mimetypes
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import httpx

from chat import DADOS, ErroAPI, OpenRouter, _mensagem_erro

IMAGENS = DADOS / "imagens"
PROPORCOES = ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"]
EXTENSOES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}


def modelos_de_imagem(modelos: dict[str, dict]) -> dict[str, dict]:
    """Modelos que devolvem imagens (sem os «auto» do OpenRouter, que não se sabe o que escolhem)."""
    return {
        i: m for i, m in modelos.items()
        if "image" in (m.get("architecture", {}).get("output_modalities") or [])
        and not i.startswith("openrouter/")
    }


def aceita_referencias(modelo: dict | None) -> bool:
    return not modelo or "image" in (modelo.get("architecture", {}).get("input_modalities") or [])


def preco_por_imagem(modelo: dict | None) -> float | None:
    """Estimativa grosseira: ~1300 tokens de saída por imagem de 1024 px."""
    if not modelo:
        return None
    p = modelo.get("pricing", {})
    try:
        por_token = float(p.get("image_output") or p.get("completion") or 0)
    except ValueError:
        return None
    return por_token * 1300 if por_token > 0 else None


def data_url(caminho: Path) -> str:
    tipo = mimetypes.guess_type(caminho.name)[0] or "image/png"
    return f"data:{tipo};base64,{base64.b64encode(caminho.read_bytes()).decode()}"


@dataclass
class Imagem:
    ficheiro: str                 # caminho da imagem
    pedido: str
    modelo: str
    proporcao: str = "1:1"
    custo: float = 0.0
    texto: str = ""               # o que o modelo escreveu além da imagem
    referencias: list[str] = field(default_factory=list)
    criada: str = ""

    @property
    def caminho(self) -> Path:
        return Path(self.ficheiro)

    @property
    def meta(self) -> Path:
        return self.caminho.with_suffix(".json")

    def guardar_meta(self) -> None:
        self.meta.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), encoding="utf-8")

    def apagar(self) -> None:
        self.caminho.unlink(missing_ok=True)
        self.meta.unlink(missing_ok=True)


def imagens_guardadas() -> list[Imagem]:
    """Da mais recente para a mais antiga. Imagens sem .json também aparecem."""
    if not IMAGENS.is_dir():
        return []
    lista = []
    for f in IMAGENS.iterdir():
        if f.suffix.lower() not in EXTENSOES.values():
            continue
        img = None
        meta = f.with_suffix(".json")
        if meta.exists():
            try:
                d = json.loads(meta.read_text(encoding="utf-8"))
                d["ficheiro"] = str(f)
                img = Imagem(**{k: v for k, v in d.items() if k in Imagem.__dataclass_fields__})
            except (OSError, ValueError, TypeError):
                img = None
        if img is None:
            img = Imagem(str(f), "", "", criada=datetime.fromtimestamp(f.stat().st_mtime).isoformat())
        lista.append(img)
    lista.sort(key=lambda i: i.criada or i.caminho.name, reverse=True)
    return lista


def gerar(cli: OpenRouter, modelo: str, pedido: str, proporcao: str = "1:1",
          referencias: list[Path] | None = None, parar: threading.Event | None = None) -> list[Imagem]:
    """Pede a imagem e guarda-a. Devolve as imagens guardadas (normalmente uma).

    Usa streaming só para se poder cortar a ligação quando se carrega em parar."""
    referencias = referencias or []
    conteudo: str | list = pedido
    if referencias:
        conteudo = [{"type": "text", "text": pedido}] + [
            {"type": "image_url", "image_url": {"url": data_url(r)}} for r in referencias]
    corpo = {
        "model": modelo,
        "messages": [{"role": "user", "content": conteudo}],
        "modalities": ["image", "text"],
        "image_config": {"aspect_ratio": proporcao},
        "stream": True,
        "usage": {"include": True},
    }
    texto, urls, custo = "", [], 0.0
    try:
        with cli.http.stream("POST", "/chat/completions", json=corpo) as r:
            if r.status_code != 200:
                r.read()
                raise ErroAPI(_mensagem_erro(r))
            for linha in r.iter_lines():
                if parar is not None and parar.is_set():
                    return []
                if not linha.startswith("data: "):
                    continue
                dados = linha[6:]
                if dados == "[DONE]":
                    break
                pedaco = json.loads(dados)
                if "error" in pedaco:
                    raise ErroAPI(pedaco["error"].get("message", str(pedaco["error"])))
                for escolha in pedaco.get("choices", []):
                    delta = escolha.get("delta") or escolha.get("message") or {}
                    texto += delta.get("content") or ""
                    for im in delta.get("images") or []:
                        if url := (im.get("image_url") or {}).get("url"):
                            urls.append(url)
                if pedaco.get("usage"):
                    custo = float(pedaco["usage"].get("cost") or 0)
    except httpx.HTTPError as e:
        raise ErroAPI(f"falha de rede: {e}") from e

    if not urls:
        raise ErroAPI(texto.strip() or "o modelo não devolveu nenhuma imagem")

    IMAGENS.mkdir(parents=True, exist_ok=True)
    agora = datetime.now()
    feitas = []
    for n, url in enumerate(urls):
        cabeca, _, b64 = url.partition(",")
        tipo = cabeca.removeprefix("data:").split(";")[0]
        nome = agora.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4] + EXTENSOES.get(tipo, ".png")
        caminho = IMAGENS / nome
        caminho.write_bytes(base64.b64decode(b64))
        img = Imagem(str(caminho), pedido, modelo, proporcao,
                     custo / len(urls), texto.strip(), [str(r) for r in referencias],
                     agora.isoformat(timespec="seconds"))
        img.guardar_meta()
        feitas.append(img)
    return feitas
