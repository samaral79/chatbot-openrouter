#!/usr/bin/env python3
"""Chatbot de terminal para o OpenRouter.

Usa a variável de ambiente OPENROUTER_API_KEY.

    ./chat.py                         conversa interativa
    ./chat.py "pergunta"              responde e sai
    echo "texto" | ./chat.py resume   junta o stdin à pergunta
    ./chat.py -m anthropic/claude-haiku-5.5  escolhe o modelo

Dependências: httpx e rich.
"""

from __future__ import annotations

import argparse
import json
import os
import readline
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterator

import httpx
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

API = "https://openrouter.ai/api/v1"
MODELO_PADRAO = os.environ.get("CHATBOT_MODEL", "openai/gpt-6-luna")
SISTEMA_PADRAO = (
    "És um assistente útil. Responde em português de Portugal, de forma clara "
    "e direta, a não ser que te peçam outra língua."
)
DADOS = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "chatbot"
CONVERSAS = DADOS / "conversas"
HISTORICO = DADOS / "historico_input"

COR = "magenta"
console = Console(highlight=False)


# ─────────────────────────── API ───────────────────────────


class ErroAPI(Exception):
    pass


def _mensagem_erro(resposta: httpx.Response) -> str:
    try:
        corpo = resposta.json()
        msg = corpo.get("error", {}).get("message") or json.dumps(corpo)
    except ValueError:
        msg = resposta.text[:300] or resposta.reason_phrase
    if resposta.status_code == 401:
        msg += " (a OPENROUTER_API_KEY está certa?)"
    elif resposta.status_code == 402:
        msg += " (sem créditos no OpenRouter?)"
    return f"HTTP {resposta.status_code}: {msg}"


class OpenRouter:
    def __init__(self, chave: str):
        self.http = httpx.Client(
            base_url=API,
            headers={
                "Authorization": f"Bearer {chave}",
                "X-Title": "chat.py",
            },
            timeout=httpx.Timeout(30, read=300),
        )
        self._modelos: dict[str, dict] | None = None

    def modelos(self) -> dict[str, dict]:
        if self._modelos is None:
            try:
                r = self.http.get("/models")
            except httpx.HTTPError as e:
                raise ErroAPI(f"sem ligação: {e}") from e
            if r.status_code != 200:
                raise ErroAPI(_mensagem_erro(r))
            self._modelos = {m["id"]: m for m in r.json()["data"]}
        return self._modelos

    def stream(self, modelo: str, mensagens: list[dict],
               ferramentas: list[dict] | None = None) -> Iterator[tuple[str, object]]:
        """Dá pares (tipo, valor): ("texto", str), ("raciocinio", str), ("uso", dict),
        ("a_preparar", nome da ferramenta) e, no fim, ("ferramentas", lista de tool_calls)."""
        corpo = {
            "model": modelo,
            "messages": mensagens,
            "stream": True,
            "usage": {"include": True},
        }
        if ferramentas:
            corpo["tools"] = ferramentas
        chamadas: dict[int, dict] = {}  # tool_calls vêm aos bocados, por índice
        try:
            with self.http.stream("POST", "/chat/completions", json=corpo) as r:
                if r.status_code != 200:
                    r.read()
                    raise ErroAPI(_mensagem_erro(r))
                for linha in r.iter_lines():
                    if not linha.startswith("data: "):
                        continue  # comentários ": OPENROUTER PROCESSING" e linhas vazias
                    dados = linha[6:]
                    if dados == "[DONE]":
                        break
                    pedaco = json.loads(dados)
                    if "error" in pedaco:
                        raise ErroAPI(pedaco["error"].get("message", str(pedaco["error"])))
                    for escolha in pedaco.get("choices", []):
                        delta = escolha.get("delta", {})
                        if delta.get("reasoning"):
                            yield "raciocinio", delta["reasoning"]
                        if delta.get("content"):
                            yield "texto", delta["content"]
                        for tc in delta.get("tool_calls") or []:
                            c = chamadas.setdefault(tc.get("index", len(chamadas)), {
                                "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                            if tc.get("id"):
                                c["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                c["function"]["name"] += fn["name"]
                                yield "a_preparar", c["function"]["name"]
                            if fn.get("arguments"):
                                c["function"]["arguments"] += fn["arguments"]
                    if pedaco.get("usage"):
                        yield "uso", pedaco["usage"]
        except httpx.HTTPError as e:
            raise ErroAPI(f"falha de rede: {e}") from e
        if chamadas:
            lista = [chamadas[i] for i in sorted(chamadas)]
            for n, c in enumerate(lista):
                c["id"] = c["id"] or f"chamada_{n}"
            yield "ferramentas", lista


# ─────────────────────────── Conversa ───────────────────────────


class Conversa:
    def __init__(self, modelo: str, sistema: str):
        self.id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.modelo = modelo
        self.sistema = sistema
        self.mensagens: list[dict] = []
        self.custo = 0.0
        self.tokens_in = 0
        self.tokens_out = 0
        self.terminada: str | None = None  # motivo, se o assistente terminou a conversa
        self.pasta = str(Path.home())       # pasta de trabalho das ferramentas

    @property
    def titulo(self) -> str:
        for m in self.mensagens:
            if m["role"] == "user":
                t = " ".join(m["content"].split())
                return t[:60] + ("…" if len(t) > 60 else "")
        return "(vazia)"

    def para_api(self, extra_sistema: str = "") -> list[dict]:
        """Mensagens no formato da API (sem os campos que só servem ao ecrã)."""
        sistema = (self.sistema + extra_sistema).strip()
        saida = [{"role": "system", "content": sistema}] if sistema else []
        pendentes: list[str] = []
        for m in self.mensagens:
            if m["role"] != "tool" and pendentes:
                # toda a tool_call precisa de resposta, senão a API recusa a conversa
                saida += [{"role": "tool", "tool_call_id": i, "content": "(sem resultado)"}
                          for i in pendentes]
                pendentes = []
            if m["role"] == "tool":
                saida.append({"role": "tool", "tool_call_id": m["tool_call_id"],
                              "content": m["content"]})
                if m["tool_call_id"] in pendentes:
                    pendentes.remove(m["tool_call_id"])
            elif m["role"] == "assistant" and m.get("tool_calls"):
                saida.append({"role": "assistant", "content": m["content"] or None,
                              "tool_calls": m["tool_calls"]})
                pendentes = [c["id"] for c in m["tool_calls"]]
            else:
                saida.append({"role": m["role"], "content": m["content"]})
        saida += [{"role": "tool", "tool_call_id": i, "content": "(sem resultado)"} for i in pendentes]
        return saida

    def guardar(self) -> None:
        if not self.mensagens:
            return
        CONVERSAS.mkdir(parents=True, exist_ok=True)
        dados = {
            "id": self.id,
            "modelo": self.modelo,
            "sistema": self.sistema,
            "custo": self.custo,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "terminada": self.terminada,
            "pasta": self.pasta,
            "mensagens": self.mensagens,
        }
        (CONVERSAS / f"{self.id}.json").write_text(json.dumps(dados, ensure_ascii=False, indent=1))

    @classmethod
    def carregar(cls, caminho: Path) -> "Conversa":
        dados = json.loads(caminho.read_text())
        c = cls(dados["modelo"], dados.get("sistema", ""))
        c.id = dados["id"]
        c.mensagens = dados["mensagens"]
        c.custo = dados.get("custo", 0.0)
        c.tokens_in = dados.get("tokens_in", 0)
        c.tokens_out = dados.get("tokens_out", 0)
        c.terminada = dados.get("terminada")
        c.pasta = dados.get("pasta") or str(Path.home())
        return c

    def markdown(self) -> str:
        partes = [f"# {self.titulo}", "", f"_Modelo: `{self.modelo}`_", ""]
        for m in self.mensagens:
            if m["role"] == "user":
                partes += ["## 🧑 Tu", "", m["content"], ""]
            elif m["role"] == "tool":
                partes += [f"> 🔧 `{m.get('nome', 'ferramenta')}` → {m['content'][:300]!r}", ""]
            else:
                if m["content"]:
                    partes += [f"## 🤖 {m.get('modelo', self.modelo)}", "", m["content"], ""]
                for c in m.get("tool_calls") or []:
                    partes += [f"> 🔧 chamou `{c['function']['name']}({c['function']['arguments']})`"]
                if m.get("tool_calls"):
                    partes.append("")
        if self.terminada:
            partes += [f"_Conversa terminada pelo assistente: {self.terminada}_", ""]
        return "\n".join(partes)


def conversas_guardadas() -> list[Path]:
    if not CONVERSAS.exists():
        return []
    return sorted(CONVERSAS.glob("*.json"), reverse=True)


# ─────────────────────────── Ecrã ───────────────────────────


def nome_curto(modelo: str) -> str:
    return modelo.split("/", 1)[-1]


def dinheiro(valor: float) -> str:
    if valor == 0:
        return "$0"
    if valor < 0.01:
        return f"${valor:.5f}"
    return f"${valor:.3f}"


def preco_milhao(texto: str | None) -> str:
    try:
        v = float(texto or 0) * 1_000_000
    except ValueError:
        return "?"
    if v < 0:
        return "variável"
    return "grátis" if v == 0 else f"${v:.2f}"


def md(texto: str) -> Markdown:
    """Markdown que respeita quebras de linha simples (como num chat), fora de código e tabelas."""
    saida, em_codigo = [], False
    for linha in texto.split("\n"):
        if linha.lstrip().startswith("```"):
            em_codigo = not em_codigo
        elif not em_codigo and linha.strip() and not linha.lstrip().startswith("|"):
            linha = linha.rstrip() + "  "
        saida.append(linha)
    return Markdown("\n".join(saida), code_theme="monokai")


def cauda_markdown(texto: str, altura: int, largura: int) -> Markdown:
    """Só o fim do texto, para o streaming caber no ecrã sem tremer."""
    linhas = texto.splitlines()
    usadas, inicio = 0, len(linhas)
    while inicio > 0:
        custo = 1 + len(linhas[inicio - 1]) // max(largura - 4, 20)
        if usadas + custo > altura:
            break
        usadas += custo
        inicio -= 1
    cauda = linhas[inicio:]
    # se cortámos a meio de um bloco de código, reabre-o
    if sum(l.lstrip().startswith("```") for l in linhas[:inicio]) % 2:
        cauda = ["```"] + cauda
    return md("\n".join(cauda))


def cabecalho_resposta(modelo: str) -> Text:
    return Text.assemble(("◆ ", COR), (nome_curto(modelo), f"bold {COR}"))


def mostrar_conversa(conv: Conversa) -> None:
    for m in conv.mensagens:
        if m["role"] == "user":
            console.print(Text.assemble(("❯ ", "bold cyan"), (m["content"], "cyan")))
        elif m["role"] == "tool":
            console.print(f"[dim]  🔧 {m.get('resumo') or m.get('nome', 'ferramenta')}[/]")
            continue
        elif m["content"]:
            console.print(cabecalho_resposta(m.get("modelo", conv.modelo)))
            console.print(md(m["content"]))
        else:
            continue
        console.print()


def banner(conv: Conversa) -> None:
    corpo = Text.assemble(
        ("modelo  ", "dim"), (conv.modelo, f"bold {COR}"), "\n",
        ("/ajuda", "bold"), (" comandos · ", "dim"),
        ("Ctrl+C", "bold"), (" interrompe · ", "dim"),
        ("Ctrl+D", "bold"), (" sai · ", "dim"),
        ('"""', "bold"), (" várias linhas", "dim"),
    )
    console.print(Panel(corpo, title=f"[bold {COR}]chat[/] [dim]· OpenRouter[/]",
                        title_align="left", border_style=COR, padding=(0, 1)))


# ─────────────────────────── Responder ───────────────────────────


def responder(cli: OpenRouter, conv: Conversa) -> bool:
    """Pede a resposta ao modelo e mostra-a a chegar. Devolve False se falhou."""
    texto = ""
    raciocinio = 0
    uso: dict = {}
    interrompido = False
    erro: str | None = None
    t0 = time.monotonic()
    spinner = Spinner("dots", Text("a pensar…", style="dim"), style=COR)

    def vista():
        if not texto:
            extra = f" ({raciocinio} caracteres de raciocínio)" if raciocinio else ""
            spinner.update(text=Text(f"a pensar…{extra}", style="dim"))
            return Group(cabecalho_resposta(conv.modelo), spinner)
        return Group(cabecalho_resposta(conv.modelo),
                     cauda_markdown(texto, console.height - 4, console.width))

    gerador = cli.stream(conv.modelo, conv.para_api())
    try:
        with Live(vista(), console=console, refresh_per_second=15, transient=True) as live:
            for tipo, valor in gerador:
                if tipo == "texto":
                    texto += valor
                elif tipo == "raciocinio":
                    raciocinio += len(valor)
                elif tipo == "uso":
                    uso = valor
                live.update(vista())
    except KeyboardInterrupt:
        interrompido = True
    except ErroAPI as e:
        erro = str(e)
    finally:
        gerador.close()

    segundos = time.monotonic() - t0
    if texto:
        console.print(cabecalho_resposta(conv.modelo))
        console.print(md(texto))
        conv.mensagens.append({"role": "assistant", "content": texto, "modelo": conv.modelo})

    if erro:
        console.print(Panel(erro, title="erro", title_align="left", border_style="red"))
    if not texto:
        if interrompido:
            console.print("[dim]interrompido antes da resposta.[/]")
        conv.mensagens.pop()  # tira a pergunta sem resposta, para se poder repetir
        console.print()
        return False

    custo = float(uso.get("cost") or 0)
    tin, tout = uso.get("prompt_tokens", 0), uso.get("completion_tokens", 0)
    conv.custo += custo
    conv.tokens_in += tin
    conv.tokens_out += tout
    rodape = [f"{segundos:.1f}s"]
    if uso:
        rodape.insert(0, f"↑{tin} ↓{tout} tokens")
        rodape.append(dinheiro(custo))
    if interrompido:
        rodape.append("[yellow]interrompido[/]")
    console.print(f"[dim]{' · '.join(rodape)}[/]\n")
    conv.guardar()
    return True


def responder_simples(cli: OpenRouter, conv: Conversa) -> int:
    """Modo de uma só pergunta: com terminal mostra bonito, num pipe escreve texto cru."""
    if sys.stdout.isatty():
        return 0 if responder(cli, conv) else 1
    try:
        for tipo, valor in cli.stream(conv.modelo, conv.para_api()):
            if tipo == "texto":
                sys.stdout.write(valor)
                sys.stdout.flush()
        sys.stdout.write("\n")
        return 0
    except ErroAPI as e:
        print(f"erro: {e}", file=sys.stderr)
        return 1


# ─────────────────────────── Comandos ───────────────────────────

COMANDOS = {
    "/ajuda": "mostra esta ajuda",
    "/modelo": "[id] mostra ou troca o modelo (Tab completa)",
    "/modelos": "[filtro] lista modelos com preços por milhão de tokens",
    "/sistema": "[texto] mostra ou troca a instrução de sistema ('padrao' repõe)",
    "/novo": "começa uma conversa nova",
    "/repetir": "gera outra vez a última resposta",
    "/desfazer": "apaga a última pergunta e resposta",
    "/conversas": "lista as conversas guardadas",
    "/abrir": "N abre a conversa N da lista",
    "/guardar": "[ficheiro.md] exporta a conversa em Markdown",
    "/custo": "tokens e custo desta conversa",
    "/limpar": "limpa o ecrã",
    "/sair": "sai (Ctrl+D também)",
}


class Chat:
    def __init__(self, cli: OpenRouter, conv: Conversa):
        self.cli = cli
        self.conv = conv
        self.lista_conversas: list[Path] = []

    # ── comandos ──

    def cmd_ajuda(self, _: str) -> None:
        t = Table(show_header=False, box=None, padding=(0, 2))
        for nome, desc in COMANDOS.items():
            t.add_row(f"[bold {COR}]{nome}[/]", desc)
        console.print(t)
        console.print('[dim]Texto em várias linhas: escreve """ sozinho, cola, e fecha com """. '
                      "Ou acaba a linha com \\ para continuar.[/]")

    def cmd_modelo(self, arg: str) -> None:
        try:
            modelos = self.cli.modelos()
        except ErroAPI as e:
            modelos = {}
            console.print(f"[yellow]não consegui a lista de modelos: {e}[/]")
        if not arg:
            m = modelos.get(self.conv.modelo, {})
            p = m.get("pricing", {})
            console.print(f"[bold {COR}]{self.conv.modelo}[/]")
            if m:
                console.print(f"[dim]contexto {m.get('context_length') or 0:,} tokens · "
                              f"entrada {preco_milhao(p.get('prompt'))}/M · "
                              f"saída {preco_milhao(p.get('completion'))}/M[/]")
            return
        if modelos and arg not in modelos:
            exatos = [i for i in modelos if i.split("/", 1)[-1] == arg]
            parecidos = [i for i in modelos if arg.lower() in i.lower()]
            if len(exatos) == 1:
                arg = exatos[0]
            elif len(parecidos) == 1:
                arg = parecidos[0]
            else:
                console.print(f"[red]não conheço «{arg}».[/]")
                if parecidos:
                    console.print("[dim]talvez: " + ", ".join(parecidos[:8]) + "[/]")
                return
        self.conv.modelo = arg
        console.print(f"modelo: [bold {COR}]{arg}[/]")

    def cmd_modelos(self, arg: str) -> None:
        try:
            modelos = self.cli.modelos()
        except ErroAPI as e:
            console.print(f"[red]{e}[/]")
            return
        termos = arg.lower().split()
        achados = sorted(i for i in modelos if all(t in i.lower() for t in termos))
        if not achados:
            console.print("[dim]nenhum modelo com esse filtro.[/]")
            return
        t = Table(box=None, header_style="bold", padding=(0, 2))
        t.add_column("modelo", style=COR)
        t.add_column("contexto", justify="right")
        t.add_column("entrada/M", justify="right")
        t.add_column("saída/M", justify="right")
        for i in achados[:40]:
            m, p = modelos[i], modelos[i].get("pricing", {})
            t.add_row(i, f"{m.get('context_length') or 0:,}",
                      preco_milhao(p.get("prompt")), preco_milhao(p.get("completion")))
        console.print(t)
        if len(achados) > 40:
            console.print(f"[dim]… e mais {len(achados) - 40}. Afina o filtro, ex.: /modelos claude[/]")

    def cmd_sistema(self, arg: str) -> None:
        if not arg:
            console.print(Panel(self.conv.sistema or "[dim](nenhuma)[/]", title="sistema",
                                title_align="left", border_style="dim"))
            return
        self.conv.sistema = SISTEMA_PADRAO if arg == "padrao" else arg
        console.print("[dim]instrução de sistema trocada.[/]")

    def cmd_novo(self, _: str) -> None:
        self.conv.guardar()
        self.conv = Conversa(self.conv.modelo, self.conv.sistema)
        console.print("[dim]conversa nova.[/]")

    def cmd_desfazer(self, _: str) -> None:
        if not self.conv.mensagens:
            console.print("[dim]nada para desfazer.[/]")
            return
        if self.conv.mensagens[-1]["role"] == "assistant":
            self.conv.mensagens.pop()
        if self.conv.mensagens and self.conv.mensagens[-1]["role"] == "user":
            self.conv.mensagens.pop()
        self.conv.guardar()
        console.print("[dim]última troca apagada.[/]")

    def cmd_repetir(self, _: str) -> None:
        if not self.conv.mensagens:
            console.print("[dim]ainda não há nada para repetir.[/]")
            return
        if self.conv.mensagens[-1]["role"] == "assistant":
            self.conv.mensagens.pop()
        responder(self.cli, self.conv)

    def cmd_conversas(self, _: str) -> None:
        self.lista_conversas = conversas_guardadas()[:20]
        if not self.lista_conversas:
            console.print("[dim]ainda não há conversas guardadas.[/]")
            return
        t = Table(box=None, header_style="bold", padding=(0, 2))
        t.add_column("#", justify="right", style="bold")
        t.add_column("quando", style="dim")
        t.add_column("título")
        t.add_column("msgs", justify="right", style="dim")
        for n, caminho in enumerate(self.lista_conversas, 1):
            try:
                c = Conversa.carregar(caminho)
            except (ValueError, KeyError):
                continue
            quando = datetime.strptime(c.id[:15], "%Y%m%d-%H%M%S").strftime("%d/%m %H:%M")
            atual = " [green]●[/]" if c.id == self.conv.id else ""
            t.add_row(str(n), quando, c.titulo + atual, str(len(c.mensagens)))
        console.print(t)
        console.print("[dim]/abrir N para continuar uma.[/]")

    def cmd_abrir(self, arg: str) -> None:
        if not self.lista_conversas:
            self.lista_conversas = conversas_guardadas()[:20]
        try:
            caminho = self.lista_conversas[int(arg) - 1]
        except (ValueError, IndexError):
            console.print("[red]uso: /abrir N (vê o número em /conversas)[/]")
            return
        self.conv.guardar()
        self.conv = Conversa.carregar(caminho)
        console.clear()
        banner(self.conv)
        mostrar_conversa(self.conv)

    def cmd_guardar(self, arg: str) -> None:
        if not self.conv.mensagens:
            console.print("[dim]a conversa está vazia.[/]")
            return
        destino = Path(arg or f"conversa-{self.conv.id[:13]}.md").expanduser()
        if destino.suffix != ".md":
            destino = destino.with_suffix(".md")
        destino.write_text(self.conv.markdown())
        console.print(f"guardada em [bold]{destino.resolve()}[/]")

    def cmd_custo(self, _: str) -> None:
        c = self.conv
        console.print(f"↑{c.tokens_in:,} ↓{c.tokens_out:,} tokens · [bold]{dinheiro(c.custo)}[/] "
                      f"[dim]nesta conversa ({len(c.mensagens)} mensagens)[/]")

    def cmd_limpar(self, _: str) -> None:
        console.clear()
        banner(self.conv)

    # ── entrada ──

    def completar(self, texto: str, estado: int) -> str | None:
        linha = readline.get_line_buffer()
        if linha.startswith("/modelo "):
            try:
                opcoes = [i for i in self.cli.modelos() if i.startswith(texto)]
            except ErroAPI:
                opcoes = []
        elif " " not in linha:
            opcoes = [c + " " for c in COMANDOS if c.startswith(texto)]
        else:
            opcoes = []
        return opcoes[estado] if estado < len(opcoes) else None

    def ler(self) -> str:
        prompt = "\001\033[1;36m\002❯ \001\033[0m\002"
        mais = "\001\033[2m\002┆ \001\033[0m\002"
        linha = input(prompt)
        if linha.strip() == '"""':
            partes = []
            while (l := input(mais)).strip() != '"""':
                partes.append(l)
            return "\n".join(partes)
        partes = []
        while linha.endswith("\\"):
            partes.append(linha[:-1])
            linha = input(mais)
        partes.append(linha)
        return "\n".join(partes)

    def correr(self) -> None:
        readline.set_completer(self.completar)
        readline.set_completer_delims(" \t\n")
        readline.parse_and_bind("tab: complete")
        DADOS.mkdir(parents=True, exist_ok=True)
        try:
            readline.read_history_file(HISTORICO)
        except OSError:
            pass
        readline.set_history_length(1000)

        banner(self.conv)
        if self.conv.mensagens:
            mostrar_conversa(self.conv)
        try:
            while True:
                try:
                    entrada = self.ler().strip()
                except KeyboardInterrupt:
                    console.print("\n[dim](Ctrl+D ou /sair para sair)[/]")
                    continue
                if not entrada:
                    continue
                if entrada.startswith("/"):
                    nome, _, arg = entrada.partition(" ")
                    if nome in ("/sair", "/q"):
                        break
                    funcao = getattr(self, "cmd_" + nome[1:], None)
                    if funcao is None or nome not in COMANDOS:
                        console.print(f"[red]comando desconhecido: {nome}[/] [dim](vê /ajuda)[/]")
                    else:
                        funcao(arg.strip())
                    continue
                self.conv.mensagens.append({"role": "user", "content": entrada})
                responder(self.cli, self.conv)
        except EOFError:
            console.print()
        finally:
            self.conv.guardar()
            try:
                readline.write_history_file(HISTORICO)
            except OSError:
                pass
            if self.conv.custo:
                console.print(f"[dim]até já · esta conversa custou {dinheiro(self.conv.custo)}[/]")
            else:
                console.print("[dim]até já[/]")


# ─────────────────────────── Arranque ───────────────────────────


def obter_chave() -> str | None:
    """Do ambiente, ou dos ficheiros do environment.d (programas abertos antes de a definires)."""
    if chave := os.environ.get("OPENROUTER_API_KEY"):
        return chave
    for ficheiro in sorted((Path.home() / ".config/environment.d").glob("*.conf")):
        try:
            for linha in ficheiro.read_text().splitlines():
                nome, _, valor = linha.strip().partition("=")
                if nome == "OPENROUTER_API_KEY" and valor:
                    return valor.strip().strip("\"'")
        except OSError:
            continue
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Chatbot de terminal para o OpenRouter.")
    ap.add_argument("pergunta", nargs="*", help="pergunta única (sem ela abre a conversa)")
    ap.add_argument("-m", "--modelo", default=MODELO_PADRAO, help=f"modelo (padrão: {MODELO_PADRAO})")
    ap.add_argument("-s", "--sistema", default=SISTEMA_PADRAO, help="instrução de sistema")
    ap.add_argument("-c", "--continuar", action="store_true", help="continua a última conversa")
    args = ap.parse_args()

    chave = obter_chave()
    if not chave:
        console.print("[red]Falta a variável OPENROUTER_API_KEY.[/] "
                      "Cria uma chave em https://openrouter.ai/keys e exporta-a.")
        return 1
    cli = OpenRouter(chave)

    pergunta = " ".join(args.pergunta)
    if not sys.stdin.isatty():
        entrada = sys.stdin.read().strip()
        pergunta = f"{pergunta}\n\n{entrada}".strip() if entrada else pergunta
    if pergunta:
        conv = Conversa(args.modelo, args.sistema)
        conv.mensagens.append({"role": "user", "content": pergunta})
        return responder_simples(cli, conv)

    conv = Conversa(args.modelo, args.sistema)
    if args.continuar and (guardadas := conversas_guardadas()):
        conv = Conversa.carregar(guardadas[0])
    Chat(cli, conv).correr()
    return 0


if __name__ == "__main__":
    sys.exit(main())
