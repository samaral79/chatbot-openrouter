#!/usr/bin/env python3
"""Janela para o chatbot do OpenRouter.

Usa o mesmo motor e as mesmas conversas guardadas do chat.py (que tem de estar
na mesma pasta). Precisa de PySide6.

Atalhos: Enter envia · Shift+Enter muda de linha · Esc para · Ctrl+N conversa nova
         Ctrl+1 chat · Ctrl+2 imagens · Ctrl+3 vídeos
"""

from __future__ import annotations

import html
import json
import math
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFontDatabase, QIcon, QKeySequence, QPalette, QShortcut, QTextCursor, QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QCompleter, QDialog, QFileDialog, QTextEdit, QFrame, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QButtonGroup, QPushButton, QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QTextBrowser,
    QToolButton, QVBoxLayout, QWidget,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chat import (  # noqa: E402
    MODELO_PADRAO, SISTEMA_PADRAO, Conversa, ErroAPI, OpenRouter, conversas_guardadas, dinheiro,
    nome_curto, obter_chave, preco_milhao,
)
from ferramentas import FERRAMENTAS, Contexto, esquemas, executar, instrucoes, mostrar_caminho  # noqa: E402

LARGURA_TEXTO = 860  # largura máxima da coluna das mensagens
SUGESTOES = [
    "Explica-me como funciona a internet, como se eu tivesse 10 anos",
    "Escreve um script em Python que organiza a pasta Transferências por tipo",
    "Dá-me ideias para personalizar o KDE Plasma",
]


# ─────────────────────────── cores ───────────────────────────


def misturar(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(
        round(a.red() * (1 - t) + b.red() * t),
        round(a.green() * (1 - t) + b.green() * t),
        round(a.blue() * (1 - t) + b.blue() * t),
    )


class Cores:
    def __init__(self, pal: QPalette):
        self.base = pal.color(QPalette.ColorRole.Base)
        self.janela = pal.color(QPalette.ColorRole.Window)
        self.texto = pal.color(QPalette.ColorRole.Text)
        self.destaque = pal.color(QPalette.ColorRole.Highlight)
        self.apagado = misturar(self.texto, self.base, 0.45)
        self.codigo = misturar(self.base, self.texto, 0.07)
        self.bolha = misturar(self.base, self.destaque, 0.22)
        self.borda = misturar(self.base, self.texto, 0.15)
        self.erro = QColor("#d9534f")


# ─────────────────────────── Markdown ───────────────────────────


def pintar_codigo(doc, cores: Cores) -> None:
    """Fundo nos blocos de código e no código em linha (o Qt não lhes dá nenhum)."""
    mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    b = doc.begin()
    while b.isValid():
        fmt = b.blockFormat()
        e_codigo = fmt.hasProperty(QTextFormat.Property.BlockCodeFence) or fmt.nonBreakableLines()
        cur = QTextCursor(b)
        if e_codigo:
            anterior = b.previous().isValid() and (
                b.previous().blockFormat().hasProperty(QTextFormat.Property.BlockCodeFence)
                or b.previous().blockFormat().nonBreakableLines())
            seguinte = b.next().isValid() and (
                b.next().blockFormat().hasProperty(QTextFormat.Property.BlockCodeFence)
                or b.next().blockFormat().nonBreakableLines())
            fmt.setBackground(cores.codigo)
            fmt.setNonBreakableLines(False)  # deixa as linhas compridas partirem
            fmt.setLeftMargin(0)
            fmt.setTextIndent(12)  # cada linha de código é um bloco: isto dá a margem interior
            fmt.setTopMargin(0 if anterior else 6)
            fmt.setBottomMargin(0 if seguinte else 8)
            cur.setBlockFormat(fmt)
            cur.select(QTextCursor.SelectionType.BlockUnderCursor)
            cf = cur.charFormat()
            cf.setFont(mono)
            cur.mergeCharFormat(cf)
        else:
            it = b.begin()
            while not it.atEnd():
                frag = it.fragment()
                cf = frag.charFormat()
                if cf.fontFixedPitch():
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                    cf.setBackground(cores.codigo)
                    cur.mergeCharFormat(cf)
                it += 1
        b = b.next()


class VistaMarkdown(QTextBrowser):
    """Texto em Markdown que cresce em altura em vez de ter barra de deslocamento."""

    def __init__(self, cores: Cores, parent=None):
        super().__init__(parent)
        self.cores = cores
        self.texto = ""
        self.setOpenExternalLinks(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet("QTextBrowser { background: transparent; }")
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self._ajustar_altura)

    def definir(self, texto: str) -> None:
        self.texto = texto
        self.setMarkdown(texto)
        pintar_codigo(self.document(), self.cores)
        self._ajustar_altura()

    def _ajustar_altura(self, *_):
        self.document().setTextWidth(self.viewport().width())
        altura = math.ceil(self.document().size().height()) + 4
        if self.height() != altura:
            self.setFixedHeight(altura)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._ajustar_altura()

    def wheelEvent(self, e):
        e.ignore()  # o scroll é da lista de mensagens


# ─────────────────────────── mensagens ───────────────────────────


class BolhaUtilizador(QWidget):
    def __init__(self, texto: str, cores: Cores):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 10, 0, 6)
        lay.addStretch(1)
        self.label = QLabel(texto)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.setStyleSheet(
            f"QLabel {{ background: {cores.bolha.name()}; color: {cores.texto.name()};"
            " border-radius: 14px; padding: 9px 14px; }")
        lay.addWidget(self.label)

    def resizeEvent(self, e):
        maximo = int(self.width() * 0.78)
        fm = self.label.fontMetrics()
        natural = max((fm.horizontalAdvance(l) for l in self.label.text().split("\n")), default=0)
        self.label.setFixedWidth(max(60, min(natural + 34, maximo)))
        super().resizeEvent(e)


class MensagemAssistente(QWidget):
    copiar = Signal(str)
    repetir = Signal()

    def __init__(self, modelo: str, cores: Cores):
        super().__init__()
        self.cores = cores
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 4)
        lay.setSpacing(4)

        self.cabecalho = QLabel()
        self.cabecalho.setStyleSheet(f"color: {cores.destaque.name()}; font-weight: 600;")
        self.definir_cabecalho(modelo)
        lay.addWidget(self.cabecalho)

        self.estado = QLabel("a pensar")
        self.estado.setStyleSheet(f"color: {cores.apagado.name()}; font-style: italic;")
        lay.addWidget(self.estado)

        self.vista = VistaMarkdown(cores)
        self.vista.hide()
        lay.addWidget(self.vista)

        rodape = QHBoxLayout()
        rodape.setSpacing(2)
        self.info = QLabel()
        self.info.setStyleSheet(f"color: {cores.apagado.name()}; font-size: 9pt;")
        rodape.addWidget(self.info)
        rodape.addStretch(1)
        self.bt_copiar = self._botao("edit-copy", "Copiar resposta",
                                     lambda: self.copiar.emit(self.vista.texto))
        self.bt_repetir = self._botao("view-refresh", "Gerar outra resposta", self.repetir.emit)
        rodape.addWidget(self.bt_copiar)
        rodape.addWidget(self.bt_repetir)
        lay.addLayout(rodape)
        self.mostrar_botoes(False, False)

        self._pontos = 0
        self._relogio = QTimer(self, interval=400, timeout=self._animar)
        self._raciocinio = 0
        self.acao = "a pensar"
        self._relogio.start()

    def _botao(self, icone: str, dica: str, acao) -> QToolButton:
        bt = QToolButton()
        bt.setIcon(QIcon.fromTheme(icone))
        bt.setToolTip(dica)
        bt.setAutoRaise(True)
        bt.clicked.connect(acao)
        return bt

    def definir_cabecalho(self, modelo: str) -> None:
        self.cabecalho.setText("◆ " + nome_curto(modelo))
        self.cabecalho.setToolTip(modelo)

    def _animar(self):
        self._pontos = (self._pontos + 1) % 4
        extra = f" ({self._raciocinio:,} caracteres de raciocínio)" if self._raciocinio else ""
        self.estado.setText(self.acao + "." * self._pontos + extra)

    def definir_acao(self, texto: str) -> None:
        self.acao = texto

    def raciocinio(self, n: int) -> None:
        self._raciocinio += n

    def definir_texto(self, texto: str) -> None:
        if texto and self.estado.isVisible():
            self._relogio.stop()
            self.estado.hide()
            self.vista.show()
        self.vista.definir(texto)

    def mostrar_botoes(self, copiar: bool, repetir: bool) -> None:
        self.bt_copiar.setVisible(copiar)
        self.bt_repetir.setVisible(repetir)


class AvisoErro(QLabel):
    def __init__(self, texto: str, cores: Cores):
        super().__init__("⚠  " + texto)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setStyleSheet(
            f"QLabel {{ color: {cores.erro.name()}; border: 1px solid {cores.erro.name()};"
            " border-radius: 8px; padding: 8px 12px; margin: 6px 0; }")


class Boasvindas(QWidget):
    escolhida = Signal(str)

    def __init__(self, cores: Cores):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 80, 0, 0)
        lay.setSpacing(10)
        titulo = QLabel("Em que posso ajudar?")
        titulo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = titulo.font()
        f.setPointSizeF(f.pointSizeF() * 1.9)
        f.setWeight(f.Weight.DemiBold)
        titulo.setFont(f)
        lay.addWidget(titulo)
        self.sub = QLabel()
        self.sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub.setStyleSheet(f"color: {cores.apagado.name()};")
        lay.addWidget(self.sub)
        lay.addSpacing(18)
        for s in SUGESTOES:
            bt = QPushButton(s)
            bt.setCursor(Qt.CursorShape.PointingHandCursor)
            bt.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 10px 14px; border-radius: 10px;"
                f" border: 1px solid {cores.borda.name()}; background: transparent; }}"
                f"QPushButton:hover {{ background: {cores.codigo.name()}; }}")
            bt.clicked.connect(lambda _=False, s=s: self.escolhida.emit(s))
            lay.addWidget(bt)

    def definir_modelo(self, modelo: str) -> None:
        self.sub.setText(f"a falar com {modelo}")


# ─────────────────────────── ferramentas no ecrã ───────────────────────────

MAX_PASSOS = 25  # rondas seguidas de ferramentas por mensagem, para não ficar em ciclo


class CartaoFerramenta(QFrame):
    """Uma chamada de ferramenta: resumo e estado numa linha; um clique mostra os detalhes."""

    ESTADOS = {
        "espera": ("à espera de autorização", "apagado"),
        "a_correr": ("a correr…", "apagado"),
        "ok": ("✓ feito", "ok"),
        "erro": ("✗ erro", "erro"),
        "recusado": ("recusado", "erro"),
        "cancelado": ("cancelado", "apagado"),
    }

    def __init__(self, nome: str, args: dict, cores: Cores):
        super().__init__()
        self.cores = cores
        f = FERRAMENTAS.get(nome)
        self.setObjectName("cartao")
        self.setStyleSheet(f"#cartao {{ border: 1px solid {cores.borda.name()}; border-radius: 10px; }}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 2, 10, 2)
        lay.setSpacing(0)
        topo = QHBoxLayout()
        self.seta = QToolButton()
        self.seta.setArrowType(Qt.ArrowType.RightArrow)
        self.seta.setAutoRaise(True)
        self.seta.setCheckable(True)
        self.seta.toggled.connect(self._abrir)
        topo.addWidget(self.seta)
        try:
            resumo = f.resumo(args) if f else nome
        except Exception:  # noqa: BLE001 — argumentos estranhos do modelo
            resumo = nome
        self.titulo = QLabel(f"{f.icone if f else '🔧'}  {resumo}")
        self.titulo.setTextFormat(Qt.TextFormat.PlainText)
        self.titulo.setToolTip(nome)
        topo.addWidget(self.titulo, 1)
        self.estado = QLabel()
        topo.addWidget(self.estado)
        lay.addLayout(topo)

        self.detalhe = QPlainTextEdit(readOnly=True)
        self.detalhe.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.detalhe.setFrameShape(QFrame.Shape.NoFrame)
        self.detalhe.setStyleSheet(f"QPlainTextEdit {{ background: {cores.codigo.name()};"
                                   " border-radius: 6px; }")
        self.detalhe.hide()
        lay.addWidget(self.detalhe)
        self.args = json.dumps(args, ensure_ascii=False, indent=2) if args else ""
        self.resultado = ""

    def mousePressEvent(self, e):
        self.seta.toggle()

    def _abrir(self, aberto: bool) -> None:
        self.seta.setArrowType(Qt.ArrowType.DownArrow if aberto else Qt.ArrowType.RightArrow)
        self._encher()
        self.detalhe.setVisible(aberto)
        self.layout().setContentsMargins(6, 2, 10, 8 if aberto else 2)

    def _encher(self) -> None:
        partes = []
        if self.args:
            partes += ["── argumentos", self.args, ""]
        if self.resultado:
            partes += ["── resultado", self.resultado]
        texto = "\n".join(partes) or "(nada)"
        self.detalhe.setPlainText(texto)
        linhas = min(texto.count("\n") + 1, 18)
        self.detalhe.setFixedHeight(linhas * self.detalhe.fontMetrics().lineSpacing() + 16)

    def definir_estado(self, estado: str, resultado: str | None = None) -> None:
        texto, tipo = self.ESTADOS.get(estado, (estado, "apagado"))
        cor = {"ok": "#4caf7d", "erro": self.cores.erro.name()}.get(tipo, self.cores.apagado.name())
        self.estado.setText(texto)
        self.estado.setStyleSheet(f"color: {cor}; font-size: 9pt;")
        if resultado is not None:
            self.resultado = resultado
            if self.detalhe.isVisible():
                self._encher()


class AvisoTerminada(QFrame):
    nova = Signal()

    def __init__(self, motivo: str, cores: Cores):
        super().__init__()
        self.setObjectName("terminada")
        self.setStyleSheet(f"#terminada {{ border: 1px solid {cores.borda.name()}; border-radius: 12px;"
                           f" background: {cores.codigo.name()}; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        titulo = QLabel("⛔  O assistente terminou esta conversa")
        titulo.setStyleSheet("font-weight: 600;")
        lay.addWidget(titulo)
        texto = QLabel(motivo)
        texto.setWordWrap(True)
        texto.setStyleSheet(f"color: {cores.apagado.name()};")
        lay.addWidget(texto)
        bt = QPushButton(QIcon.fromTheme("document-new"), "Começar uma conversa nova")
        bt.clicked.connect(self.nova.emit)
        linha = QHBoxLayout()
        linha.addWidget(bt)
        linha.addStretch(1)
        lay.addLayout(linha)


def diff_html(texto: str, cores: Cores) -> str:
    """Pinta as linhas de um diff (verde/vermelho) para o diálogo de autorização."""
    linhas = []
    for l in texto.split("\n"):
        e = html.escape(l)
        if l.startswith("+") and not l.startswith("+++"):
            e = f'<span style="color:#4caf7d">{e}</span>'
        elif l.startswith("-") and not l.startswith("---"):
            e = f'<span style="color:{cores.erro.name()}">{e}</span>'
        elif l.startswith("@@") or l.startswith("$ "):
            e = f'<span style="color:{cores.destaque.name()}">{e}</span>'
        linhas.append(e)
    return "<pre style='white-space: pre-wrap'>" + "\n".join(linhas) + "</pre>"


class DialogoAutorizar(QDialog):
    def __init__(self, parent, nome: str, args: dict, ctx: Contexto, cores: Cores):
        super().__init__(parent)
        f = FERRAMENTAS[nome]
        self.escolha = "recusar"
        self.setWindowTitle("Autorizar ferramenta")
        self.resize(640, 420)
        lay = QVBoxLayout(self)
        titulo = QLabel(f"{f.icone}  O assistente quer usar <b>{nome}</b>")
        f_ = titulo.font()
        f_.setPointSizeF(f_.pointSizeF() * 1.15)
        titulo.setFont(f_)
        lay.addWidget(titulo)
        desc = QLabel(f.descricao)
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {cores.apagado.name()};")
        lay.addWidget(desc)
        vista = QTextEdit(readOnly=True)
        vista.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        try:
            previsao = f.previsao(args, ctx) if f.previsao else json.dumps(args, ensure_ascii=False, indent=2)
        except Exception as e:  # noqa: BLE001
            previsao = f"(não consegui preparar a pré-visualização: {e})\n\n{json.dumps(args, ensure_ascii=False, indent=2)}"
        vista.setHtml(diff_html(previsao, cores))
        lay.addWidget(vista, 1)

        botoes = QHBoxLayout()
        for texto, escolha, icone in (("Recusar", "recusar", "dialog-cancel"),
                                      (None, None, None),
                                      ("Permitir sempre nesta conversa", "sempre", "dialog-ok"),
                                      ("Permitir", "permitir", "dialog-ok-apply")):
            if texto is None:
                botoes.addStretch(1)
                continue
            bt = QPushButton(QIcon.fromTheme(icone), texto)
            bt.setAutoDefault(False)  # um Enter perdido não pode autorizar nada
            bt.setDefault(False)
            bt.clicked.connect(lambda _=False, e=escolha: self._escolher(e))
            botoes.addWidget(bt)
        lay.addLayout(botoes)

    def _escolher(self, escolha: str) -> None:
        self.escolha = escolha
        self.accept()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return  # nada de autorizar com Enter
        super().keyPressEvent(e)  # Esc recusa

    def perguntar(self) -> str:
        self.exec()
        return self.escolha


# ─────────────────────────── trabalho em fundo ───────────────────────────


class Sinais(QObject):
    texto = Signal(int, str)
    raciocinio = Signal(int, int)
    uso = Signal(int, object)
    a_preparar = Signal(int, str)
    chamadas = Signal(int, object)
    erro = Signal(int, str)
    fim = Signal(int)
    ferramenta_fim = Signal(int, str, str, str)  # pedido, id da chamada, resultado, estado
    modelos = Signal(object)


def correr_pedido(cli: OpenRouter, pedido: int, modelo: str, mensagens: list[dict],
                  ferramentas: list[dict] | None, sinais: Sinais, parar: threading.Event) -> None:
    gerador = cli.stream(modelo, mensagens, ferramentas)
    try:
        for tipo, valor in gerador:
            if parar.is_set():
                break
            if tipo == "texto":
                sinais.texto.emit(pedido, valor)
            elif tipo == "raciocinio":
                sinais.raciocinio.emit(pedido, len(valor))
            elif tipo == "uso":
                sinais.uso.emit(pedido, valor)
            elif tipo == "a_preparar":
                sinais.a_preparar.emit(pedido, valor)
            elif tipo == "ferramentas":
                sinais.chamadas.emit(pedido, valor)
    except ErroAPI as e:
        sinais.erro.emit(pedido, str(e))
    except Exception as e:  # noqa: BLE001 — qualquer coisa que corra mal aparece na janela
        sinais.erro.emit(pedido, f"{type(e).__name__}: {e}")
    finally:
        gerador.close()
        sinais.fim.emit(pedido)


def correr_ferramenta(pedido: int, chamada: dict, ctx: Contexto, sinais: Sinais) -> None:
    _, resultado, ok = executar(chamada["function"]["name"], chamada["function"]["arguments"], ctx)
    sinais.ferramenta_fim.emit(pedido, chamada["id"], resultado, "ok" if ok else "erro")


# ─────────────────────────── caixa de texto ───────────────────────────


class Entrada(QPlainTextEdit):
    enviar = Signal()
    parar = Signal()

    def __init__(self):
        super().__init__()
        self.setPlaceholderText("Escreve uma mensagem…  (Shift+Enter muda de linha)")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setTabChangesFocus(True)
        self.document().contentsChanged.connect(self._crescer)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._crescer()

    def _crescer(self):
        linhas = max(1, min(8, int(self.document().size().height())))
        altura = self.fontMetrics().lineSpacing() * linhas + 14
        self.setFixedHeight(altura)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                e.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.enviar.emit()
            return
        if e.key() == Qt.Key.Key_Escape:
            self.parar.emit()
            return
        super().keyPressEvent(e)


# ─────────────────────────── janela ───────────────────────────


def ler_args(texto: str | None) -> dict:
    try:
        a = json.loads(texto or "{}")
        return a if isinstance(a, dict) else {}
    except ValueError:
        return {}


class Janela(QMainWindow):
    def __init__(self, cli: OpenRouter):
        super().__init__()
        self.cli = cli
        self.cores = Cores(self.palette())
        self.definicoes = QSettings("chatbot", "chat-gui")
        modelo = str(self.definicoes.value("modelo", MODELO_PADRAO))
        self.conv = Conversa(modelo, SISTEMA_PADRAO)
        self.modelos: dict[str, dict] = {}

        self.sinais = Sinais()
        self.sinais.texto.connect(self._ao_texto)
        self.sinais.raciocinio.connect(self._ao_raciocinio)
        self.sinais.uso.connect(self._ao_uso)
        self.sinais.a_preparar.connect(self._ao_preparar)
        self.sinais.chamadas.connect(self._ao_receber_chamadas)
        self.sinais.erro.connect(self._ao_erro)
        self.sinais.fim.connect(self._ao_fim)
        self.sinais.ferramenta_fim.connect(self._ao_fim_ferramenta)
        self.sinais.modelos.connect(self._ao_receber_modelos)

        self.pedido = 0           # trabalho em curso (resposta ou ferramenta); 0 = nenhum
        self.contador = 0         # sobe sempre, para nunca repetir um número de pedido
        self.parar_evento: threading.Event | None = None
        self.msg_atual: MensagemAssistente | None = None
        self.texto_atual = ""
        self.uso_atual: dict = {}
        self.chamadas_atuais: list[dict] = []
        self.erro_atual: str | None = None
        self.fila: list[dict] = []                 # chamadas de ferramentas por correr
        self.chamada_atual: dict | None = None
        self.cartao_atual: CartaoFerramenta | None = None
        self.permitidas: set[str] = set()          # «permitir sempre nesta conversa»
        self.passos = 0
        self.t0 = 0.0
        self.colar_ao_fundo = True

        self.render = QTimer(self, singleShot=True, interval=50, timeout=self._render)
        self.cronometro = QTimer(self, interval=100, timeout=self._atualizar_estado)

        self.setWindowTitle("Chat · OpenRouter")
        self.setWindowIcon(QIcon.fromTheme("internet-chat", QIcon.fromTheme("dialog-messages")))
        self._montar()
        self.resize(1150, 780)
        if geo := self.definicoes.value("geometria"):
            self.restoreGeometry(geo)

        self._carregar_lista()
        self._mostrar_conversa()
        threading.Thread(target=self._buscar_modelos, daemon=True).start()
        self._mudar_seccao(self.seccoes.currentIndex())

    # ── montagem ──

    def _montar(self) -> None:
        c = self.cores
        divisor = QSplitter()
        divisor.setChildrenCollapsible(False)

        # barra lateral
        lateral = QWidget()
        lateral.setMinimumWidth(200)
        ll = QVBoxLayout(lateral)
        ll.setContentsMargins(8, 8, 4, 8)
        bt_nova = QPushButton(QIcon.fromTheme("document-new"), "Nova conversa")
        bt_nova.clicked.connect(self.nova)
        ll.addWidget(bt_nova)
        self.procura = QLineEdit(placeholderText="Procurar conversas…", clearButtonEnabled=True)
        self.procura.textChanged.connect(self._filtrar_lista)
        ll.addWidget(self.procura)
        self.lista = QListWidget()
        self.lista.setFrameShape(QFrame.Shape.NoFrame)
        self.lista.setWordWrap(True)
        self.lista.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lista.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.lista.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.lista.customContextMenuRequested.connect(self._menu_lista)
        self.lista.itemClicked.connect(self._abrir_item)
        ll.addWidget(self.lista, 1)
        divisor.addWidget(lateral)

        # lado direito
        direita = QWidget()
        dl = QVBoxLayout(direita)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(0)

        topo = QHBoxLayout()
        topo.setContentsMargins(12, 8, 12, 8)
        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo.setMinimumWidth(300)
        self.combo.setMaxVisibleItems(20)
        self.combo.addItem(self.conv.modelo)
        completador = QCompleter(self.combo.model(), self.combo)
        completador.setFilterMode(Qt.MatchFlag.MatchContains)
        completador.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completador.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.combo.setCompleter(completador)
        self.combo.activated.connect(lambda _: self._escolher_modelo(self.combo.currentText()))
        self.combo.lineEdit().editingFinished.connect(
            lambda: self._escolher_modelo(self.combo.currentText()))
        topo.addWidget(self.combo)
        topo.addSpacing(8)
        self.preco = QLabel()
        self.preco.setStyleSheet(f"color: {c.apagado.name()};")
        topo.addWidget(self.preco)
        topo.addStretch(1)

        def botao(icone: str, texto: str, acao, dica: str = "") -> QToolButton:
            bt = QToolButton()
            bt.setIcon(QIcon.fromTheme(icone))
            bt.setText(texto)
            bt.setToolTip(dica)
            bt.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            bt.setAutoRaise(True)
            bt.clicked.connect(acao)
            topo.addWidget(bt)
            return bt

        self.bt_ferramentas = botao("tools", "Ferramentas", self._mudar_ferramentas)
        self.bt_ferramentas.setCheckable(True)
        self.bt_ferramentas.setChecked(self.definicoes.value("ferramentas", True, type=bool))
        self.bt_pasta = botao("folder", "", self._escolher_pasta,
                              "Pasta de trabalho das ferramentas (onde correm os comandos)")
        botao("document-edit", "Instruções", self.editar_sistema)
        botao("document-save-as", "Exportar", self.exportar)
        dl.addLayout(topo)

        linha = QFrame()
        linha.setFrameShape(QFrame.Shape.HLine)
        linha.setStyleSheet(f"color: {c.borda.name()};")
        dl.addWidget(linha)

        # mensagens: coluna centrada com largura máxima
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        fundo = QWidget()
        hl = QHBoxLayout(fundo)
        hl.setContentsMargins(24, 12, 24, 24)
        hl.addStretch(1)
        self.coluna = QWidget()
        self.coluna.setMaximumWidth(LARGURA_TEXTO)
        self.coluna.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.msgs = QVBoxLayout(self.coluna)
        self.msgs.setContentsMargins(0, 0, 0, 0)
        self.msgs.setSpacing(4)
        self.boasvindas = Boasvindas(c)
        self.boasvindas.escolhida.connect(self._usar_sugestao)
        self.msgs.addWidget(self.boasvindas)
        self.msgs.addStretch(1)
        hl.addWidget(self.coluna, 100)
        hl.addStretch(1)
        self.area.setWidget(fundo)
        barra = self.area.verticalScrollBar()
        barra.rangeChanged.connect(self._seguir_fundo)
        barra.valueChanged.connect(
            lambda v: setattr(self, "colar_ao_fundo", v >= barra.maximum() - 40))
        dl.addWidget(self.area, 1)

        # caixa de escrita
        baixo = QHBoxLayout()
        baixo.setContentsMargins(24, 6, 24, 4)
        baixo.addStretch(1)
        caixa = QFrame()
        caixa.setObjectName("caixa")
        caixa.setMaximumWidth(LARGURA_TEXTO)
        caixa.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        caixa.setStyleSheet(
            f"#caixa {{ background: {c.base.name()}; border: 1px solid {c.borda.name()};"
            " border-radius: 16px; }")
        cl = QHBoxLayout(caixa)
        cl.setContentsMargins(12, 6, 6, 6)
        self.entrada = Entrada()
        self.entrada.setStyleSheet("QPlainTextEdit { background: transparent; }")
        self.entrada.enviar.connect(self.enviar)
        self.entrada.parar.connect(self.parar)
        cl.addWidget(self.entrada, 1)
        self.bt_enviar = QPushButton()
        self.bt_enviar.setFixedSize(38, 38)
        self.bt_enviar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bt_enviar.clicked.connect(lambda: self.parar() if self.pedido else self.enviar())
        cl.addWidget(self.bt_enviar, 0, Qt.AlignmentFlag.AlignBottom)
        baixo.addWidget(caixa, 100)
        baixo.addStretch(1)
        dl.addLayout(baixo)

        self.estado = QLabel()
        self.estado.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.estado.setStyleSheet(f"color: {c.apagado.name()}; font-size: 9pt; padding: 2px 0 8px 0;")
        dl.addWidget(self.estado)

        divisor.addWidget(direita)
        divisor.setStretchFactor(1, 1)
        divisor.setSizes([250, 900])

        # secções: chat e imagens, com uma barra estreita à esquerda para trocar
        from imagens_gui import EstudioImagens
        self.estudio = EstudioImagens(self.cli, c, self.definicoes, Entrada)
        self.seccoes = QStackedWidget()
        self.seccoes.addWidget(divisor)
        self.seccoes.addWidget(self.estudio)
        from videos_gui import EstudioVideos
        self.estudio_videos = EstudioVideos(self.cli, c, self.definicoes, Entrada)
        self.seccoes.addWidget(self.estudio_videos)
        barra_seccoes = QWidget()
        barra_seccoes.setObjectName("seccoes")
        barra_seccoes.setStyleSheet(
            f"#seccoes {{ background: {misturar(c.janela, c.texto, 0.04).name()};"
            f" border-right: 1px solid {c.borda.name()}; }}"
            "#seccoes QToolButton { border: none; border-radius: 8px; padding: 6px 2px; }"
            f"#seccoes QToolButton:hover {{ background: {c.codigo.name()}; }}"
            f"#seccoes QToolButton:checked {{ background: {c.bolha.name()}; }}")
        bl = QVBoxLayout(barra_seccoes)
        bl.setContentsMargins(6, 10, 6, 10)
        bl.setSpacing(6)
        self.grupo_seccoes = QButtonGroup(self)
        for n, (icone, reserva, texto, dica) in enumerate([
                ("internet-chat", "dialog-messages", "Chat", "Conversas (Ctrl+1)"),
                ("image-x-generic", "folder-pictures", "Imagens", "Gerar imagens (Ctrl+2)"),
                ("video-x-generic", "folder-videos", "Vídeos", "Gerar vídeos (Ctrl+3)")]):
            bt = QToolButton(text=texto, checkable=True)
            bt.setIcon(QIcon.fromTheme(icone, QIcon.fromTheme(reserva)))
            bt.setIconSize(bt.iconSize() * 1.4)
            bt.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            bt.setToolTip(dica)
            bt.setFixedWidth(68)
            self.grupo_seccoes.addButton(bt, n)
            bl.addWidget(bt)
        bl.addStretch(1)
        self.grupo_seccoes.idClicked.connect(self._mudar_seccao)
        central = QWidget()
        cl = QHBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(barra_seccoes)
        cl.addWidget(self.seccoes, 1)
        self.setCentralWidget(central)
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self._mudar_seccao(0))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self._mudar_seccao(1))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self._mudar_seccao(2))
        self._mudar_seccao(self.definicoes.value("seccao", 0, type=int), focar=False)

        QShortcut(QKeySequence.StandardKey.New, self, activated=self.nova)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.entrada.setFocus)
        self._botao_enviar(True)
        self._mostrar_pasta()
        self._dica_ferramentas()

    def _mudar_seccao(self, n: int, focar: bool = True) -> None:
        n = n if n in (0, 1, 2) else 0
        if n != 2:
            self.estudio_videos.sair()
        self.seccoes.setCurrentIndex(n)
        self.grupo_seccoes.button(n).setChecked(True)
        self.definicoes.setValue("seccao", n)
        self.setWindowTitle(("Chat", "Imagens", "Vídeos")[n] + " · OpenRouter")
        if focar:
            (self.entrada.setFocus, self.estudio.focar, self.estudio_videos.focar)[n]()

    def _botao_enviar(self, enviar: bool) -> None:
        c = self.cores
        if enviar:
            self.bt_enviar.setText("↑")
            self.bt_enviar.setToolTip("Enviar (Enter)")
            cor = c.destaque
        else:
            self.bt_enviar.setText("■")
            self.bt_enviar.setToolTip("Parar (Esc)")
            cor = c.erro
        letra = "#101014" if cor.lightnessF() > 0.55 else "#ffffff"
        self.bt_enviar.setStyleSheet(
            f"QPushButton {{ background: {cor.name()}; color: {letra}; border: none;"
            " border-radius: 19px; font-size: 17px; font-weight: bold; }"
            f"QPushButton:hover {{ background: {cor.lighter(112).name()}; }}"
            f"QPushButton:disabled {{ background: {c.borda.name()}; }}")

    # ── modelos ──

    def _buscar_modelos(self) -> None:
        try:
            self.sinais.modelos.emit(self.cli.modelos())
        except ErroAPI as e:
            self.sinais.modelos.emit({"__erro__": str(e)})

    def _ao_receber_modelos(self, modelos: dict) -> None:
        if "__erro__" in modelos:
            self.preco.setText("sem lista de modelos")
            self.preco.setToolTip(modelos["__erro__"])
            return
        self.modelos = modelos
        self.estudio.definir_modelos(modelos)
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItems(sorted(modelos))
        self.combo.setCurrentText(self.conv.modelo)
        self.combo.blockSignals(False)
        self._mostrar_preco()
        self._dica_ferramentas()

    def _escolher_modelo(self, texto: str) -> None:
        texto = texto.strip()
        if not texto or texto == self.conv.modelo:
            return
        if self.modelos and texto not in self.modelos:
            sem_prefixo = [i for i in self.modelos if i.split("/", 1)[-1] == texto]
            if len(sem_prefixo) == 1:
                texto = sem_prefixo[0]
            else:
                self.combo.setCurrentText(self.conv.modelo)
                self.estado.setText(f"não conheço o modelo «{texto}»")
                return
        self.conv.modelo = texto
        self.combo.setCurrentText(texto)
        self.definicoes.setValue("modelo", texto)
        self.boasvindas.definir_modelo(texto)
        self._mostrar_preco()
        self._dica_ferramentas()
        self._atualizar_estado()

    def _mostrar_preco(self) -> None:
        m = self.modelos.get(self.conv.modelo)
        if not m:
            self.preco.clear()
            return
        p = m.get("pricing", {})
        self.preco.setText(f"{preco_milhao(p.get('prompt'))} / {preco_milhao(p.get('completion'))} por M")
        ctx = m.get("context_length") or 0
        self.preco.setToolTip(f"entrada / saída por milhão de tokens\ncontexto: {ctx:,} tokens")

    def _modelo_aceita_ferramentas(self) -> bool:
        m = self.modelos.get(self.conv.modelo)
        return True if not m else "tools" in (m.get("supported_parameters") or [])

    # ── ferramentas: botões ──

    def _mudar_ferramentas(self) -> None:
        self.definicoes.setValue("ferramentas", self.bt_ferramentas.isChecked())
        self._dica_ferramentas()

    def _dica_ferramentas(self) -> None:
        nomes = ", ".join(FERRAMENTAS)
        if not self._modelo_aceita_ferramentas():
            dica = f"O modelo {self.conv.modelo} não aceita ferramentas: vão ficar desligadas com ele."
        elif self.bt_ferramentas.isChecked():
            dica = ("Ligadas. Comandos, escrita de ficheiros e acessos à web pedem a tua autorização.\n\n"
                    + nomes)
        else:
            dica = "Desligadas: o modelo só conversa."
        self.bt_ferramentas.setToolTip(dica)

    def _mostrar_pasta(self) -> None:
        caminho = mostrar_caminho(self.conv.pasta)
        nome = caminho if len(caminho) <= 24 else "…" + caminho[-23:]
        self.bt_pasta.setText(nome)
        self.bt_pasta.setToolTip(f"Pasta de trabalho das ferramentas:\n{self.conv.pasta}")

    def _escolher_pasta(self) -> None:
        pasta = QFileDialog.getExistingDirectory(self, "Pasta de trabalho", self.conv.pasta)
        if pasta:
            self.conv.pasta = pasta
            self.conv.guardar()
            self._mostrar_pasta()

    # ── lista de conversas ──

    def _carregar_lista(self) -> None:
        self.lista.clear()
        for caminho in conversas_guardadas():
            try:
                c = Conversa.carregar(caminho)
                quando = datetime.strptime(c.id[:15], "%Y%m%d-%H%M%S").strftime("%d/%m · %H:%M")
            except (ValueError, KeyError):
                continue
            marca = "⛔ " if c.terminada else ""
            item = QListWidgetItem(f"{marca}{c.titulo}\n{quando}")
            item.setData(Qt.ItemDataRole.UserRole, str(caminho))
            item.setToolTip(f"{c.modelo} · {len(c.mensagens)} mensagens · {dinheiro(c.custo)}")
            self.lista.addItem(item)
            if c.id == self.conv.id:
                item.setSelected(True)
        self._filtrar_lista(self.procura.text())

    def _filtrar_lista(self, texto: str) -> None:
        t = texto.lower().strip()
        for i in range(self.lista.count()):
            item = self.lista.item(i)
            item.setHidden(bool(t) and t not in item.text().lower())

    def _trocar_conversa(self, conv: Conversa) -> None:
        self.parar()
        self.conv.guardar()
        self.conv = conv
        self.permitidas = set()
        self.combo.setCurrentText(self.conv.modelo)
        self._mostrar_preco()
        self._mostrar_pasta()
        self._dica_ferramentas()
        self._mostrar_conversa()

    def _abrir_item(self, item: QListWidgetItem) -> None:
        caminho = Path(item.data(Qt.ItemDataRole.UserRole))
        if caminho.stem == self.conv.id:
            return
        try:
            conv = Conversa.carregar(caminho)
        except (OSError, ValueError, KeyError) as e:
            QMessageBox.warning(self, "Erro", f"Não consegui abrir a conversa:\n{e}")
            return
        self._trocar_conversa(conv)

    def _menu_lista(self, pos) -> None:
        item = self.lista.itemAt(pos)
        if not item:
            return
        caminho = Path(item.data(Qt.ItemDataRole.UserRole))
        menu = QMenu(self)
        menu.addAction(QIcon.fromTheme("document-save-as"), "Exportar em Markdown…",
                       lambda: self.exportar(Conversa.carregar(caminho)))
        menu.addAction(QIcon.fromTheme("edit-delete"), "Apagar…", lambda: self._apagar(caminho))
        menu.exec(self.lista.viewport().mapToGlobal(pos))

    def _apagar(self, caminho: Path) -> None:
        titulo = Conversa.carregar(caminho).titulo
        resposta = QMessageBox.question(self, "Apagar conversa",
                                        f"Apagar «{titulo}»? Não dá para desfazer.")
        if resposta != QMessageBox.StandardButton.Yes:
            return
        if caminho.stem == self.conv.id:
            self.parar()
            self.conv = Conversa(self.conv.modelo, SISTEMA_PADRAO)
            self.permitidas = set()
            self._mostrar_conversa()
        caminho.unlink(missing_ok=True)
        self._carregar_lista()

    # ── vista da conversa ──

    def _limpar_mensagens(self) -> None:
        while self.msgs.count() > 2:  # ficam as boas-vindas e o espaço final
            w = self.msgs.takeAt(1).widget()
            if w:
                w.deleteLater()

    def _juntar(self, w: QWidget) -> None:
        self.msgs.insertWidget(self.msgs.count() - 1, w)

    def _mostrar_conversa(self) -> None:
        self._limpar_mensagens()
        self.boasvindas.definir_modelo(self.conv.modelo)
        self.boasvindas.setVisible(not self.conv.mensagens)
        ultima = len(self.conv.mensagens) - 1
        for i, m in enumerate(self.conv.mensagens):
            if m["role"] == "user":
                self._juntar(BolhaUtilizador(m["content"], self.cores))
            elif m["role"] == "tool":
                cartao = CartaoFerramenta(m.get("nome", "?"), ler_args(m.get("args")), self.cores)
                cartao.definir_estado(m.get("estado", "ok"), m["content"])
                self._juntar(cartao)
            elif m["content"]:
                w = self._nova_msg_assistente(m.get("modelo", self.conv.modelo))
                w.definir_texto(m["content"])
                w.info.setText(m.get("info", ""))
                w.mostrar_botoes(True, i == ultima and not self.conv.terminada)
        if self.conv.terminada:
            self._mostrar_terminada()
        self._estado_entrada()
        self.colar_ao_fundo = True
        self._atualizar_estado()
        for i in range(self.lista.count()):
            item = self.lista.item(i)
            item.setSelected(Path(item.data(Qt.ItemDataRole.UserRole)).stem == self.conv.id)

    def _mostrar_terminada(self) -> None:
        aviso = AvisoTerminada(self.conv.terminada or "", self.cores)
        aviso.nova.connect(self.nova)
        self._juntar(aviso)

    def _estado_entrada(self) -> None:
        terminada = bool(self.conv.terminada)
        self.entrada.setEnabled(not terminada)
        self.bt_enviar.setEnabled(not terminada)
        self.entrada.setPlaceholderText(
            "Esta conversa foi terminada pelo assistente. Começa outra com Ctrl+N." if terminada
            else "Escreve uma mensagem…  (Shift+Enter muda de linha)")

    def _nova_msg_assistente(self, modelo: str) -> MensagemAssistente:
        w = MensagemAssistente(modelo, self.cores)
        w.copiar.connect(self._copiar)
        w.repetir.connect(self.repetir)
        self._juntar(w)
        return w

    def _seguir_fundo(self, _min, maximo) -> None:
        if self.colar_ao_fundo:
            self.area.verticalScrollBar().setValue(maximo)

    def _copiar(self, texto: str) -> None:
        QApplication.clipboard().setText(texto)
        self.estado.setText("resposta copiada")
        QTimer.singleShot(1500, self._atualizar_estado)

    def _atualizar_estado(self) -> None:
        if self.pedido:
            if self.chamada_atual:
                nome = self.chamada_atual["function"]["name"]
                self.estado.setText(f"a correr {nome}…  ·  Esc para parar")
            else:
                self.estado.setText(f"a escrever com {nome_curto(self.conv.modelo)}… "
                                    f"{time.monotonic() - self.t0:.1f}s  ·  Esc para parar")
            return
        c = self.conv
        if c.mensagens:
            self.estado.setText(f"↑{c.tokens_in:,} ↓{c.tokens_out:,} tokens · {dinheiro(c.custo)} "
                                f"nesta conversa")
        else:
            self.estado.setText("Enter envia · Shift+Enter muda de linha · Ctrl+N conversa nova")

    # ── enviar e receber ──

    def _usar_sugestao(self, texto: str) -> None:
        self.entrada.setPlainText(texto)
        self.enviar()

    def enviar(self) -> None:
        texto = self.entrada.toPlainText().strip()
        if not texto or self.pedido or self.conv.terminada:
            return
        self._escolher_modelo(self.combo.currentText())
        self.entrada.clear()
        self.conv.mensagens.append({"role": "user", "content": texto})
        self.boasvindas.hide()
        self._juntar(BolhaUtilizador(texto, self.cores))
        self.passos = 0
        self._pedir()

    def _pedir(self) -> None:
        for i in range(self.msgs.count()):  # o «gerar outra» só fica na última resposta
            w = self.msgs.itemAt(i).widget()
            if isinstance(w, MensagemAssistente):
                w.mostrar_botoes(True, False)
        self.colar_ao_fundo = True
        self.contador += 1
        self.pedido = self.contador
        self.texto_atual, self.uso_atual, self.erro_atual = "", {}, None
        self.chamadas_atuais = []
        self.msg_atual = self._nova_msg_assistente(self.conv.modelo)
        self.parar_evento = threading.Event()
        self.t0 = time.monotonic()
        usar = self.bt_ferramentas.isChecked() and self._modelo_aceita_ferramentas()
        extra = instrucoes(Path(self.conv.pasta)) if usar else ""
        threading.Thread(
            target=correr_pedido, daemon=True,
            args=(self.cli, self.pedido, self.conv.modelo, self.conv.para_api(extra),
                  esquemas() if usar else None, self.sinais, self.parar_evento),
        ).start()
        self._botao_enviar(False)
        self.cronometro.start()

    def _ao_texto(self, pedido: int, texto: str) -> None:
        if pedido != self.pedido:
            return
        self.texto_atual += texto
        if not self.render.isActive():
            self.render.start()

    def _render(self) -> None:
        if self.msg_atual and self.texto_atual:
            self.msg_atual.definir_texto(self.texto_atual)

    def _ao_raciocinio(self, pedido: int, n: int) -> None:
        if pedido == self.pedido and self.msg_atual:
            self.msg_atual.raciocinio(n)

    def _ao_uso(self, pedido: int, uso: dict) -> None:
        if pedido == self.pedido:
            self.uso_atual = uso

    def _ao_preparar(self, pedido: int, nome: str) -> None:
        if pedido == self.pedido and self.msg_atual:
            self.msg_atual.definir_acao(f"a preparar {nome}")

    def _ao_receber_chamadas(self, pedido: int, chamadas: list) -> None:
        if pedido == self.pedido:
            self.chamadas_atuais = chamadas

    def _ao_erro(self, pedido: int, msg: str) -> None:
        if pedido == self.pedido:
            self.erro_atual = msg

    def _ao_fim(self, pedido: int) -> None:
        if pedido == self.pedido and self.msg_atual is not None:
            self._terminar_resposta(interrompido=False)

    def _terminar_resposta(self, interrompido: bool) -> None:
        """A resposta do modelo acabou: guarda-a e, se pediu ferramentas, corre-as."""
        self.pedido = 0  # sinais que ainda cheguem desta resposta são ignorados
        self.render.stop()
        msg, texto, uso = self.msg_atual, self.texto_atual, self.uso_atual
        chamadas = [] if interrompido else self.chamadas_atuais
        self.msg_atual = None
        segundos = time.monotonic() - self.t0

        if texto or chamadas:
            custo = float(uso.get("cost") or 0)
            tin, tout = uso.get("prompt_tokens", 0), uso.get("completion_tokens", 0)
            partes = [f"{segundos:.1f}s"]
            if uso:
                partes = [f"↑{tin} ↓{tout} tokens", dinheiro(custo)] + partes
            if interrompido:
                partes.append("interrompido")
            info = " · ".join(partes)
            registo = {"role": "assistant", "content": texto, "modelo": self.conv.modelo, "info": info}
            if chamadas:
                registo["tool_calls"] = chamadas
            self.conv.mensagens.append(registo)
            self.conv.custo += custo
            self.conv.tokens_in += tin
            self.conv.tokens_out += tout
            if texto:
                msg.definir_texto(texto)
                msg.info.setText(info)
                msg.mostrar_botoes(True, not chamadas)
            else:
                self.msgs.removeWidget(msg)
                msg.deleteLater()
            self.conv.guardar()
            self._carregar_lista()
        else:
            # sem resposta: se a última coisa foi a pergunta, tira-a e devolve-a à caixa
            self.msgs.removeWidget(msg)
            msg.deleteLater()
            if self.conv.mensagens and self.conv.mensagens[-1]["role"] == "user":
                pergunta = self.conv.mensagens.pop()["content"]
                bolha = self.msgs.itemAt(self.msgs.count() - 2).widget()
                if isinstance(bolha, BolhaUtilizador):
                    self.msgs.removeWidget(bolha)
                    bolha.deleteLater()
                if not self.entrada.toPlainText().strip():
                    self.entrada.setPlainText(pergunta)
                    self.entrada.moveCursor(QTextCursor.MoveOperation.End)
            self.boasvindas.setVisible(not self.conv.mensagens)
            for i in reversed(range(self.msgs.count())):  # devolve o «gerar outra»
                w = self.msgs.itemAt(i).widget()
                if isinstance(w, MensagemAssistente):
                    w.mostrar_botoes(True, True)
                    break
        if self.erro_atual:
            self._juntar(AvisoErro(self.erro_atual, self.cores))

        if chamadas and not self.erro_atual:
            self.fila = list(chamadas)
            self._proxima_ferramenta()
        else:
            self._fim_do_turno()

    # ── ferramentas: ciclo ──

    def _proxima_ferramenta(self) -> None:
        if not self.fila:
            self.chamada_atual = self.cartao_atual = None
            if self.conv.terminada:
                self._fim_do_turno()
                return
            self.passos += 1
            if self.passos >= MAX_PASSOS:
                self._juntar(AvisoErro(f"Parei: foram {MAX_PASSOS} rondas seguidas de ferramentas. "
                                       "Escreve «continua» se quiseres que siga.", self.cores))
                self._fim_do_turno()
                return
            self._pedir()  # devolve os resultados ao modelo
            return

        chamada = self.fila.pop(0)
        nome = chamada["function"]["name"]
        args = ler_args(chamada["function"]["arguments"])
        self.contador += 1
        self.pedido = self.contador
        self.chamada_atual = chamada
        self.cartao_atual = CartaoFerramenta(nome, args, self.cores)
        self._juntar(self.cartao_atual)
        self._botao_enviar(False)
        self.parar_evento = threading.Event()
        ctx = Contexto(Path(self.conv.pasta), self.parar_evento)
        self._atualizar_estado()

        f = FERRAMENTAS.get(nome)
        if f and f.perigosa and nome not in self.permitidas:
            self.cartao_atual.definir_estado("espera")
            escolha = DialogoAutorizar(self, nome, args, ctx, self.cores).perguntar()
            if escolha == "recusar":
                self._guardar_resultado(chamada, "O utilizador recusou esta ação.", "recusado")
                self._agendar_proxima()
                return
            if escolha == "sempre":
                self.permitidas.add(nome)
        self.cartao_atual.definir_estado("a_correr")
        threading.Thread(target=correr_ferramenta, daemon=True,
                         args=(self.pedido, chamada, ctx, self.sinais)).start()

    def _agendar_proxima(self) -> None:
        """Passa à ferramenta seguinte já a seguir, a não ser que entretanto tenhas parado."""
        pedido = self.pedido
        QTimer.singleShot(0, lambda: self._proxima_ferramenta() if self.pedido == pedido else None)

    def _ao_fim_ferramenta(self, pedido: int, id_chamada: str, resultado: str, estado: str) -> None:
        if pedido != self.pedido or not self.chamada_atual or self.chamada_atual["id"] != id_chamada:
            return
        self._guardar_resultado(self.chamada_atual, resultado, estado)
        if self.chamada_atual["function"]["name"] == "terminar_conversa" and estado == "ok":
            motivo = ler_args(self.chamada_atual["function"]["arguments"]).get("motivo")
            self.conv.terminada = motivo or "Sem motivo indicado."
            self.conv.guardar()
            self.fila = []
            self._mostrar_terminada()
            self._carregar_lista()
        self._agendar_proxima()

    def _guardar_resultado(self, chamada: dict, resultado: str, estado: str,
                           cartao: CartaoFerramenta | None = None) -> None:
        nome = chamada["function"]["name"]
        f = FERRAMENTAS.get(nome)
        args = ler_args(chamada["function"]["arguments"])
        try:
            resumo = f.resumo(args) if f else nome
        except Exception:  # noqa: BLE001
            resumo = nome
        self.conv.mensagens.append({
            "role": "tool", "tool_call_id": chamada["id"], "content": resultado,
            "nome": nome, "args": chamada["function"]["arguments"], "estado": estado, "resumo": resumo,
        })
        (cartao or self.cartao_atual).definir_estado(estado, resultado)
        self.conv.guardar()

    def parar(self) -> None:
        if not self.pedido:
            return
        if self.parar_evento:
            self.parar_evento.set()
        if self.msg_atual is not None:  # a meio de uma resposta
            self._terminar_resposta(interrompido=True)
            return
        # a meio das ferramentas: todas as chamadas pedidas têm de ficar com resultado
        if self.chamada_atual:
            self._guardar_resultado(self.chamada_atual, "Interrompido pelo utilizador.", "cancelado")
        for chamada in self.fila:
            args = ler_args(chamada["function"]["arguments"])
            cartao = CartaoFerramenta(chamada["function"]["name"], args, self.cores)
            self._juntar(cartao)
            self._guardar_resultado(chamada, "Cancelado pelo utilizador.", "cancelado", cartao)
        self.fila = []
        self._fim_do_turno()

    def _fim_do_turno(self) -> None:
        self.pedido = 0
        self.chamada_atual = self.cartao_atual = None
        self.cronometro.stop()
        self._botao_enviar(True)
        self._estado_entrada()
        self._atualizar_estado()
        if not self.conv.terminada:
            self.entrada.setFocus()

    # ── outras ações ──

    def repetir(self) -> None:
        if self.pedido or not self.conv.mensagens or self.conv.terminada:
            return
        while self.conv.mensagens and self.conv.mensagens[-1]["role"] != "user":
            self.conv.mensagens.pop()
        if not self.conv.mensagens:
            return
        self.passos = 0
        self._mostrar_conversa()
        self._pedir()

    def nova(self) -> None:
        self._trocar_conversa(Conversa(self.conv.modelo, self.conv.sistema or SISTEMA_PADRAO))
        self._carregar_lista()
        self._mudar_seccao(0)

    def editar_sistema(self) -> None:
        texto, ok = QInputDialog.getMultiLineText(
            self, "Instruções", "O modelo segue isto durante toda a conversa\n"
            "(deixa vazio para não dar instruções):", self.conv.sistema)
        if ok:
            self.conv.sistema = texto.strip()
            self.estado.setText("instruções atualizadas")
            QTimer.singleShot(1500, self._atualizar_estado)

    def exportar(self, conv: Conversa | None = None) -> None:
        conv = conv if isinstance(conv, Conversa) else self.conv
        if not conv.mensagens:
            self.estado.setText("a conversa está vazia")
            return
        sugestao = str(Path.home() / f"conversa-{conv.id[:13]}.md")
        destino, _ = QFileDialog.getSaveFileName(self, "Exportar conversa", sugestao,
                                                 "Markdown (*.md)")
        if destino:
            Path(destino).write_text(conv.markdown())
            self.estado.setText(f"guardada em {destino}")

    def closeEvent(self, e):
        self.parar()
        self.estudio.parar()
        self.conv.guardar()
        self.definicoes.setValue("geometria", self.saveGeometry())
        super().closeEvent(e)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Chat")
    app.setDesktopFileName("chat-openrouter")
    chave = obter_chave()
    if not chave:
        QMessageBox.critical(None, "Falta a chave",
                             "A variável OPENROUTER_API_KEY não está definida "
                             "(nem no ambiente, nem em ~/.config/environment.d).\n"
                             "Cria uma chave em https://openrouter.ai/keys.")
        return 1
    janela = Janela(OpenRouter(chave))
    janela.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
