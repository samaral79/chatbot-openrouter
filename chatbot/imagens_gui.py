"""Secção «Imagens» da janela: gera imagens com os modelos de imagem do OpenRouter.

Escreve-se o pedido em baixo; pode juntar-se imagens de referência (botão 📎, arrastar
ficheiros para a janela, Ctrl+V com uma imagem copiada, ou «Usar como referência»).
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QImageReader, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QCompleter, QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPushButton, QSizePolicy, QSplitter, QStackedWidget,
    QToolButton, QVBoxLayout, QWidget,
)

from chat import ErroAPI, OpenRouter, dinheiro, nome_curto
from imagens import (
    IMAGENS, PROPORCOES, Imagem, aceita_referencias, gerar, imagens_guardadas, modelos_de_imagem,
    preco_por_imagem,
)

MODELO_IMAGEM = "google/gemini-3.1-flash-lite-image"  # o mais barato que encontrei (~$0.03)
MAX_REFERENCIAS = 4
MINIATURA = 168
SUGESTOES = [
    "Um farol na costa alentejana ao pôr do sol, estilo aguarela",
    "Ícone minimalista de uma raposa, fundo transparente, vetorial",
    "Fotografia de uma rua de Lisboa à noite, com chuva e néons",
]


def ler_miniatura(caminho: Path, lado: int) -> QPixmap:
    leitor = QImageReader(str(caminho))
    leitor.setAutoTransform(True)
    tam = leitor.size()
    if tam.isValid():
        leitor.setScaledSize(tam.scaled(lado, lado, Qt.AspectRatioMode.KeepAspectRatio))
    return QPixmap.fromImage(leitor.read())


class SinaisImagem(QObject):
    feitas = Signal(int, object)   # pedido, lista de Imagem
    erro = Signal(int, str)


class Previa(QLabel):
    """Mostra uma imagem a caber no espaço, sem a deformar."""

    duplo = Signal()

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(200, 160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.original = QPixmap()

    def definir(self, pix: QPixmap) -> None:
        self.original = pix
        self._escalar()

    def _escalar(self) -> None:
        if self.original.isNull():
            self.clear()
            return
        r = self.devicePixelRatioF()
        pix = self.original.scaled(self.size() * r, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
        pix.setDevicePixelRatio(r)
        self.setPixmap(pix)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._escalar()

    def mouseDoubleClickEvent(self, e):
        self.duplo.emit()


class Referencia(QFrame):
    """Miniatura de uma imagem de referência, com um × para a tirar."""

    tirar = Signal(object)

    def __init__(self, caminho: Path, cores):
        super().__init__()
        self.caminho = caminho
        self.setObjectName("ref")
        self.setStyleSheet(f"#ref {{ border: 1px solid {cores.borda.name()}; border-radius: 6px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        img = QLabel()
        img.setPixmap(ler_miniatura(caminho, 40))
        img.setToolTip(str(caminho))
        lay.addWidget(img)
        x = QToolButton(text="×", autoRaise=True)
        x.setToolTip("Tirar esta referência")
        x.clicked.connect(lambda: self.tirar.emit(self))
        lay.addWidget(x, 0, Qt.AlignmentFlag.AlignTop)


class EstudioImagens(QWidget):
    """A secção inteira. `cores` e `classe_entrada` vêm do chat_gui, para ficar com o mesmo aspeto."""

    def __init__(self, cli: OpenRouter, cores, definicoes, classe_entrada):
        super().__init__()
        self.cli = cli
        self.cores = cores
        self.definicoes = definicoes
        self.modelos: dict[str, dict] = {}
        self.modelo = str(definicoes.value("modelo_imagem", MODELO_IMAGEM))
        self.referencias: list[Path] = []
        self.pedido = 0
        self.contador = 0
        self.parar_evento: threading.Event | None = None
        self.t0 = 0.0
        self.texto_pedido = ""
        self.ultimo_erro = ""
        self.custo_sessao = 0.0

        self.sinais = SinaisImagem()
        self.sinais.feitas.connect(self._ao_terminar)
        self.sinais.erro.connect(self._ao_erro)
        self.cronometro = QTimer(self, interval=100, timeout=self._atualizar_estado)

        self.setAcceptDrops(True)
        self._montar(classe_entrada)
        self._carregar()
        self._atualizar_estado()

    # ── montagem ──

    def _montar(self, classe_entrada) -> None:
        c = self.cores
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        topo = QHBoxLayout()
        topo.setContentsMargins(12, 8, 12, 8)
        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo.setMinimumWidth(300)
        self.combo.addItem(self.modelo)
        completador = QCompleter(self.combo.model(), self.combo)
        completador.setFilterMode(Qt.MatchFlag.MatchContains)
        completador.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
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
        topo.addWidget(QLabel("Proporção"))
        self.proporcao = QComboBox()
        self.proporcao.addItems(PROPORCOES)
        self.proporcao.setCurrentText(str(self.definicoes.value("proporcao", "1:1")))
        self.proporcao.currentTextChanged.connect(lambda t: self.definicoes.setValue("proporcao", t))
        topo.addWidget(self.proporcao)
        topo.addSpacing(6)
        bt_pasta = QToolButton(icon=QIcon.fromTheme("folder-pictures", QIcon.fromTheme("folder")),
                               text="Pasta", autoRaise=True)
        bt_pasta.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bt_pasta.setToolTip(f"Abrir a pasta das imagens ({IMAGENS})")
        bt_pasta.clicked.connect(self._abrir_pasta)
        topo.addWidget(bt_pasta)
        lay.addLayout(topo)

        linha = QFrame(frameShape=QFrame.Shape.HLine)
        linha.setStyleSheet(f"color: {c.borda.name()};")
        lay.addWidget(linha)

        # galeria | detalhe
        divisor = QSplitter()
        divisor.setChildrenCollapsible(False)

        self.paginas = QStackedWidget()
        self.paginas.addWidget(self._vazio())
        self.galeria = QListWidget()
        self.galeria.setViewMode(QListWidget.ViewMode.IconMode)
        self.galeria.setIconSize(QSize(MINIATURA, MINIATURA))
        self.galeria.setGridSize(QSize(MINIATURA + 16, MINIATURA + 16))
        self.galeria.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.galeria.setMovement(QListWidget.Movement.Static)
        self.galeria.setUniformItemSizes(True)
        self.galeria.setSpacing(4)
        self.galeria.setFrameShape(QFrame.Shape.NoFrame)
        self.galeria.setStyleSheet("QListWidget { background: transparent; }")
        self.galeria.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.galeria.customContextMenuRequested.connect(self._menu)
        self.galeria.currentItemChanged.connect(lambda item, _: self._mostrar(item))
        self.galeria.itemDoubleClicked.connect(lambda _: self._abrir_externo())
        self.paginas.addWidget(self.galeria)
        divisor.addWidget(self.paginas)

        detalhe = QWidget()
        detalhe.setMinimumWidth(280)
        dl = QVBoxLayout(detalhe)
        dl.setContentsMargins(8, 12, 12, 8)
        self.previa = Previa()
        self.previa.setToolTip("Duplo clique abre na aplicação de imagens")
        self.previa.duplo.connect(self._abrir_externo)
        dl.addWidget(self.previa, 1)
        self.texto = QLabel()
        self.texto.setWordWrap(True)
        self.texto.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dl.addWidget(self.texto)
        self.meta = QLabel()
        self.meta.setWordWrap(True)
        self.meta.setStyleSheet(f"color: {c.apagado.name()}; font-size: 9pt;")
        dl.addWidget(self.meta)
        acoes = QHBoxLayout()
        acoes.setSpacing(2)
        self.botoes = []
        for icone, texto, dica, acao in [
            ("document-save-as", "Guardar", "Guardar uma cópia noutro sítio", self._guardar_como),
            ("edit-copy", "Copiar", "Copiar a imagem", self._copiar),
            ("insert-image", "Referência", "Usar como referência no próximo pedido", self._usar_referencia),
            ("view-refresh", "Repetir", "Pôr o mesmo pedido na caixa", self._repetir_pedido),
            ("edit-delete", "", "Apagar", self._apagar),
        ]:
            bt = QToolButton(icon=QIcon.fromTheme(icone), text=texto, autoRaise=True)
            bt.setToolTip(dica)
            bt.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if texto
                                  else Qt.ToolButtonStyle.ToolButtonIconOnly)
            bt.clicked.connect(acao)
            acoes.addWidget(bt)
            self.botoes.append(bt)
        acoes.addStretch(1)
        dl.addLayout(acoes)
        divisor.addWidget(detalhe)
        divisor.setStretchFactor(0, 3)
        divisor.setStretchFactor(1, 2)
        divisor.setSizes([560, 380])
        lay.addWidget(divisor, 1)

        # caixa do pedido (com as referências por cima)
        baixo = QHBoxLayout()
        baixo.setContentsMargins(24, 6, 24, 4)
        caixa = QFrame(objectName="caixa")
        caixa.setStyleSheet(
            f"#caixa {{ background: {c.base.name()}; border: 1px solid {c.borda.name()};"
            " border-radius: 16px; }")
        cv = QVBoxLayout(caixa)
        cv.setContentsMargins(10, 6, 6, 6)
        cv.setSpacing(4)
        self.faixa_refs = QHBoxLayout()
        self.faixa_refs.setSpacing(6)
        self.faixa_refs.addStretch(1)
        self.caixa_refs = QWidget()
        self.caixa_refs.setLayout(self.faixa_refs)
        self.caixa_refs.hide()
        cv.addWidget(self.caixa_refs)
        cl = QHBoxLayout()
        cl.setContentsMargins(0, 0, 0, 0)
        self.bt_anexar = QToolButton(text="📎", autoRaise=True)
        self.bt_anexar.setToolTip("Juntar imagens de referência (também dá para arrastar ou Ctrl+V)")
        self.bt_anexar.clicked.connect(self._escolher_referencias)
        cl.addWidget(self.bt_anexar, 0, Qt.AlignmentFlag.AlignBottom)
        self.entrada = classe_entrada()
        self.entrada.setPlaceholderText("Descreve a imagem…  (Shift+Enter muda de linha)")
        self.entrada.setStyleSheet("QPlainTextEdit { background: transparent; }")
        self.entrada.enviar.connect(self.gerar)
        self.entrada.parar.connect(self.parar)
        self.entrada.installEventFilter(self)
        cl.addWidget(self.entrada, 1)
        self.bt_gerar = QPushButton()
        self.bt_gerar.setFixedSize(38, 38)
        self.bt_gerar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bt_gerar.clicked.connect(lambda: self.parar() if self.pedido else self.gerar())
        cl.addWidget(self.bt_gerar, 0, Qt.AlignmentFlag.AlignBottom)
        cv.addLayout(cl)
        baixo.addWidget(caixa)
        lay.addLayout(baixo)

        self.estado = QLabel()
        self.estado.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.estado.setStyleSheet(f"color: {c.apagado.name()}; font-size: 9pt; padding: 2px 0 8px 0;")
        lay.addWidget(self.estado)
        self._botao(True)

    def _vazio(self) -> QWidget:
        c = self.cores
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(40, 60, 40, 20)
        lay.setSpacing(10)
        titulo = QLabel("Que imagem queres?")
        titulo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = titulo.font()
        f.setPointSizeF(f.pointSizeF() * 1.7)
        f.setWeight(f.Weight.DemiBold)
        titulo.setFont(f)
        lay.addWidget(titulo)
        sub = QLabel("As imagens ficam guardadas e aparecem aqui.")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet(f"color: {c.apagado.name()};")
        lay.addWidget(sub)
        lay.addSpacing(14)
        for s in SUGESTOES:
            bt = QPushButton(s)
            bt.setCursor(Qt.CursorShape.PointingHandCursor)
            bt.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 10px 14px; border-radius: 10px;"
                f" border: 1px solid {c.borda.name()}; background: transparent; }}"
                f"QPushButton:hover {{ background: {c.codigo.name()}; }}")
            bt.clicked.connect(lambda _=False, s=s: (self.entrada.setPlainText(s), self.entrada.setFocus()))
            lay.addWidget(bt)
        lay.addStretch(1)
        return w

    def _botao(self, gerar: bool) -> None:
        c = self.cores
        cor = c.destaque if gerar else c.erro
        self.bt_gerar.setText("↑" if gerar else "■")
        self.bt_gerar.setToolTip("Gerar (Enter)" if gerar else "Parar (Esc)")
        letra = "#101014" if cor.lightnessF() > 0.55 else "#ffffff"
        self.bt_gerar.setStyleSheet(
            f"QPushButton {{ background: {cor.name()}; color: {letra}; border: none;"
            " border-radius: 19px; font-size: 17px; font-weight: bold; }"
            f"QPushButton:hover {{ background: {cor.lighter(112).name()}; }}")

    # ── modelos ──

    def definir_modelos(self, todos: dict[str, dict]) -> None:
        self.modelos = modelos_de_imagem(todos)
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItems(sorted(self.modelos))
        self.combo.setCurrentText(self.modelo)
        self.combo.blockSignals(False)
        self._mostrar_preco()

    def _escolher_modelo(self, texto: str) -> None:
        texto = texto.strip()
        if not texto or texto == self.modelo:
            return
        if self.modelos and texto not in self.modelos:
            sem_prefixo = [i for i in self.modelos if i.split("/", 1)[-1] == texto]
            if len(sem_prefixo) != 1:
                self.combo.setCurrentText(self.modelo)
                self.estado.setText(f"«{texto}» não é um modelo de imagem que eu conheça")
                return
            texto = sem_prefixo[0]
        self.modelo = texto
        self.combo.setCurrentText(texto)
        self.definicoes.setValue("modelo_imagem", texto)
        self._mostrar_preco()
        self._atualizar_estado()

    def _mostrar_preco(self) -> None:
        m = self.modelos.get(self.modelo)
        p = preco_por_imagem(m)
        self.preco.setText(f"~{dinheiro(p)} por imagem" if p else "")
        self.preco.setToolTip("estimativa para uma imagem de ~1 megapíxel; o custo real aparece "
                              "depois de cada imagem")
        aceita = aceita_referencias(m)
        self.bt_anexar.setEnabled(aceita)
        if not aceita and self.referencias:
            self._limpar_referencias()

    # ── galeria ──

    def _carregar(self) -> None:
        self.galeria.clear()
        for img in imagens_guardadas():
            self._juntar_item(img)
        self.paginas.setCurrentIndex(1 if self.galeria.count() else 0)
        if self.galeria.count():
            self.galeria.setCurrentRow(0)
        else:
            self._mostrar(None)

    def _juntar_item(self, img: Imagem, topo: bool = False) -> QListWidgetItem:
        item = QListWidgetItem(QIcon(ler_miniatura(img.caminho, MINIATURA)), "")
        item.setData(Qt.ItemDataRole.UserRole, img)
        item.setToolTip(img.pedido or img.caminho.name)
        item.setSizeHint(QSize(MINIATURA + 12, MINIATURA + 12))
        if topo:
            self.galeria.insertItem(0, item)
        else:
            self.galeria.addItem(item)
        return item

    def _atual(self) -> Imagem | None:
        item = self.galeria.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _mostrar(self, item: QListWidgetItem | None) -> None:
        img = item.data(Qt.ItemDataRole.UserRole) if item else None
        for bt in self.botoes:
            bt.setEnabled(img is not None)
        if img is None:
            self.previa.definir(QPixmap())
            self.texto.clear()
            self.meta.clear()
            return
        self.previa.definir(QPixmap(str(img.caminho)))
        self.texto.setText(img.pedido or "(sem pedido guardado)")
        partes = []
        if img.modelo:
            partes.append(nome_curto(img.modelo))
        partes.append(img.proporcao)
        if img.custo:
            partes.append(dinheiro(img.custo))
        if img.criada:
            try:
                partes.append(datetime.fromisoformat(img.criada).strftime("%d/%m %H:%M"))
            except ValueError:
                pass
        if img.referencias:
            n = len(img.referencias)
            partes.append(f"{n} referência" + ("s" if n > 1 else ""))
        meta = " · ".join(partes)
        if img.texto:
            meta += f"\n«{img.texto}»"
        self.meta.setText(meta)

    def _menu(self, pos) -> None:
        if not self.galeria.itemAt(pos):
            return
        menu = QMenu(self)
        menu.addAction(QIcon.fromTheme("document-open"), "Abrir", self._abrir_externo)
        menu.addAction(QIcon.fromTheme("document-save-as"), "Guardar como…", self._guardar_como)
        menu.addAction(QIcon.fromTheme("edit-copy"), "Copiar", self._copiar)
        menu.addAction(QIcon.fromTheme("insert-image"), "Usar como referência", self._usar_referencia)
        menu.addAction(QIcon.fromTheme("view-refresh"), "Repetir pedido", self._repetir_pedido)
        menu.addSeparator()
        menu.addAction(QIcon.fromTheme("edit-delete"), "Apagar", self._apagar)
        menu.exec(self.galeria.mapToGlobal(pos))

    def _abrir_externo(self) -> None:
        if img := self._atual():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(img.caminho)))

    def _abrir_pasta(self) -> None:
        IMAGENS.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(IMAGENS)))

    def _guardar_como(self) -> None:
        img = self._atual()
        if not img:
            return
        destino, _ = QFileDialog.getSaveFileName(
            self, "Guardar imagem", str(Path.home() / "Imagens" / img.caminho.name),
            f"Imagem (*{img.caminho.suffix})")
        if destino:
            Path(destino).write_bytes(img.caminho.read_bytes())
            self.estado.setText(f"guardada em {destino}")

    def _copiar(self) -> None:
        if img := self._atual():
            QApplication.clipboard().setPixmap(QPixmap(str(img.caminho)))
            self.estado.setText("imagem copiada")

    def _usar_referencia(self) -> None:
        if img := self._atual():
            self._juntar_referencia(img.caminho)
            self.entrada.setFocus()

    def _repetir_pedido(self) -> None:
        img = self._atual()
        if not img:
            return
        self.entrada.setPlainText(img.pedido)
        if img.proporcao in PROPORCOES:
            self.proporcao.setCurrentText(img.proporcao)
        self._limpar_referencias()
        for r in img.referencias:
            if Path(r).exists():
                self._juntar_referencia(Path(r))
        self.entrada.setFocus()

    def _apagar(self) -> None:
        img = self._atual()
        if not img:
            return
        if QMessageBox.question(self, "Apagar imagem", "Apagar esta imagem? Não dá para desfazer.") \
                != QMessageBox.StandardButton.Yes:
            return
        img.apagar()
        linha = self.galeria.currentRow()
        self.galeria.takeItem(linha)
        if self.galeria.count():
            self.galeria.setCurrentRow(min(linha, self.galeria.count() - 1))
        else:
            self.paginas.setCurrentIndex(0)
            self._mostrar(None)

    # ── referências ──

    def _juntar_referencia(self, caminho: Path) -> None:
        if not aceita_referencias(self.modelos.get(self.modelo)):
            self.estado.setText(f"{nome_curto(self.modelo)} não aceita imagens de referência")
            return
        if caminho in self.referencias:
            return
        if len(self.referencias) >= MAX_REFERENCIAS:
            self.estado.setText(f"no máximo {MAX_REFERENCIAS} referências")
            return
        self.referencias.append(caminho)
        ref = Referencia(caminho, self.cores)
        ref.tirar.connect(self._tirar_referencia)
        self.faixa_refs.insertWidget(self.faixa_refs.count() - 1, ref)
        self.caixa_refs.show()

    def _tirar_referencia(self, ref: Referencia) -> None:
        if ref.caminho in self.referencias:
            self.referencias.remove(ref.caminho)
        ref.deleteLater()
        self.caixa_refs.setVisible(bool(self.referencias))

    def _limpar_referencias(self) -> None:
        self.referencias.clear()
        for i in reversed(range(self.faixa_refs.count())):
            w = self.faixa_refs.itemAt(i).widget()
            if w:
                w.deleteLater()
        self.caixa_refs.hide()

    def _escolher_referencias(self) -> None:
        ficheiros, _ = QFileDialog.getOpenFileNames(
            self, "Imagens de referência", str(Path.home()),
            "Imagens (*.png *.jpg *.jpeg *.webp *.gif)")
        for f in ficheiros:
            self._juntar_referencia(Path(f))

    def _colar_imagem(self) -> bool:
        """Ctrl+V com uma imagem na área de transferência: guarda-a e usa-a como referência."""
        dados = QApplication.clipboard().mimeData()
        if dados.hasUrls():
            locais = [Path(u.toLocalFile()) for u in dados.urls() if u.isLocalFile()]
            imagens = [p for p in locais if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif")]
            if imagens:
                for p in imagens:
                    self._juntar_referencia(p)
                return True
        if not dados.hasImage():
            return False
        imagem = QApplication.clipboard().image()
        if imagem.isNull():
            return False
        pasta = IMAGENS / "coladas"
        pasta.mkdir(parents=True, exist_ok=True)
        caminho = pasta / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4] + ".png")
        imagem.save(str(caminho))
        self._juntar_referencia(caminho)
        return True

    def eventFilter(self, obj, e):
        if obj is self.entrada and e.type() == e.Type.KeyPress \
                and e.matches(QKeySequence.StandardKey.Paste) and self._colar_imagem():
            return True
        return super().eventFilter(obj, e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().hasImage():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = Path(u.toLocalFile())
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                self._juntar_referencia(p)
        e.acceptProposedAction()

    # ── gerar ──

    def gerar(self) -> None:
        texto = self.entrada.toPlainText().strip()
        if not texto or self.pedido:
            return
        self._escolher_modelo(self.combo.currentText())
        self.contador += 1
        self.pedido = self.contador
        self.texto_pedido = texto
        self.ultimo_erro = ""
        self.parar_evento = threading.Event()
        self.t0 = time.monotonic()
        refs = list(self.referencias)
        args = (self.pedido, self.modelo, texto, self.proporcao.currentText(), refs, self.parar_evento)
        threading.Thread(target=self._trabalho, args=args, daemon=True).start()
        self.entrada.clear()
        self._limpar_referencias()
        self._botao(False)
        self.cronometro.start()
        self._atualizar_estado()

    def _trabalho(self, pedido, modelo, texto, proporcao, refs, parar) -> None:
        try:
            feitas = gerar(self.cli, modelo, texto, proporcao, refs, parar)
            self.sinais.feitas.emit(pedido, feitas)
        except ErroAPI as e:
            self.sinais.erro.emit(pedido, str(e))
        except Exception as e:  # noqa: BLE001
            self.sinais.erro.emit(pedido, f"{type(e).__name__}: {e}")

    def _ao_terminar(self, pedido: int, feitas: list) -> None:
        if pedido != self.pedido:
            return
        self._fim()
        if not feitas:
            return
        item = None
        for img in reversed(feitas):
            item = self._juntar_item(img, topo=True)
            self.custo_sessao += img.custo
        self.paginas.setCurrentIndex(1)
        self.galeria.setCurrentItem(item)
        self.galeria.scrollToTop()
        custo = sum(i.custo for i in feitas)
        self.estado.setText(f"feita em {time.monotonic() - self.t0:.1f}s · {dinheiro(custo)}"
                            f" · {dinheiro(self.custo_sessao)} desde que abriste a janela")

    def _ao_erro(self, pedido: int, msg: str) -> None:
        if pedido != self.pedido:
            return
        self._fim()
        self.ultimo_erro = msg
        # devolve o pedido à caixa para se poder corrigir e tentar outra vez
        if not self.entrada.toPlainText().strip():
            self.entrada.setPlainText(self.texto_pedido)
        self.estado.setText(f"⚠ {msg}")
        self.estado.setToolTip(msg)

    def parar(self) -> None:
        if not self.pedido:
            return
        if self.parar_evento:
            self.parar_evento.set()
        self._fim()
        if not self.entrada.toPlainText().strip():
            self.entrada.setPlainText(self.texto_pedido)
        self.estado.setText("parado (se o modelo já tinha começado, o OpenRouter pode cobrar na mesma)")

    def _fim(self) -> None:
        self.pedido = 0
        self.parar_evento = None
        self.cronometro.stop()
        self._botao(True)
        self.estado.setToolTip("")

    def _atualizar_estado(self) -> None:
        if self.pedido:
            self.estado.setText(f"a gerar com {nome_curto(self.modelo)}… "
                                f"{time.monotonic() - self.t0:.1f}s  ·  Esc para parar")
        elif not self.ultimo_erro:
            self.estado.setText("Enter gera · 📎, arrastar ou Ctrl+V juntam imagens de referência")

    def focar(self) -> None:
        self.entrada.setFocus()
