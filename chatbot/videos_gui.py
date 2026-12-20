"""Secção «Vídeos» da janela: gera vídeos com os modelos de vídeo do OpenRouter (Veo, Sora, …).

Funciona como a de imagens: escreve-se o pedido em baixo e o vídeo aparece na galeria quando
acabar (demora uns minutos). O 📎 junta uma imagem como primeira frame, nos modelos que deixam.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPushButton, QSplitter, QStackedWidget, QToolButton,
    QVBoxLayout, QWidget,
)

from chat import ErroAPI, OpenRouter, dinheiro, nome_curto
from imagens_gui import Referencia
from videos import VIDEOS, Video, gerar, modelos_de_video, preco_por_segundo, videos_guardados

try:  # o leitor embutido precisa do QtMultimedia; sem ele, abre-se no leitor do sistema
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget
    TEM_LEITOR = True
except ImportError:
    TEM_LEITOR = False

MODELO_VIDEO = "google/veo-3.1-lite"  # o Veo mais barato
MINIATURA = 168
SUGESTOES = [
    "Drone a voar devagar sobre os telhados de Lisboa ao pôr do sol",
    "Gato laranja a dormir ao lado de uma lareira, câmara a aproximar-se devagar",
    "Ondas a bater nas rochas da Ursa, em câmara lenta, som do mar",
]


class SinaisVideo(QObject):
    feito = Signal(int, object)        # pedido, Video ou None
    erro = Signal(int, str)
    progresso = Signal(int, str, object)  # pedido, estado, percentagem
    modelos = Signal(object)


class EstudioVideos(QWidget):
    """A secção inteira. `cores` e `classe_entrada` vêm do chat_gui, para ficar com o mesmo aspeto."""

    def __init__(self, cli: OpenRouter, cores, definicoes, classe_entrada):
        super().__init__()
        self.cli = cli
        self.cores = cores
        self.definicoes = definicoes
        self.modelos: dict[str, dict] = {}
        self.modelo = str(definicoes.value("modelo_video", MODELO_VIDEO))
        self.primeira_frame: Path | None = None
        self.pedido = 0
        self.contador = 0
        self.parar_evento: threading.Event | None = None
        self.t0 = 0.0
        self.texto_pedido = ""
        self.ultimo_erro = ""
        self.estado_api = ""
        self.custo_sessao = 0.0

        self.sinais = SinaisVideo()
        self.sinais.feito.connect(self._ao_terminar)
        self.sinais.erro.connect(self._ao_erro)
        self.sinais.progresso.connect(self._ao_progresso)
        self.sinais.modelos.connect(self._ao_receber_modelos)
        self.cronometro = QTimer(self, interval=1000, timeout=self._atualizar_estado)

        self._montar(classe_entrada)
        self._carregar()
        self._atualizar_estado()
        threading.Thread(target=self._buscar_modelos, daemon=True).start()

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
        self.combo.setMinimumWidth(260)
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
        self.duracao = self._opcao(topo, "Duração", "duracao_video")
        self.resolucao = self._opcao(topo, "Resolução", "resolucao_video")
        self.proporcao = self._opcao(topo, "Proporção", "proporcao_video")
        self.audio = QCheckBox("Áudio")
        self.audio.setChecked(self.definicoes.value("audio_video", True, type=bool))
        self.audio.toggled.connect(lambda v: (self.definicoes.setValue("audio_video", v),
                                              self._mostrar_preco()))
        topo.addWidget(self.audio)
        topo.addSpacing(6)
        bt_pasta = QToolButton(icon=QIcon.fromTheme("folder-videos", QIcon.fromTheme("folder")),
                               text="Pasta", autoRaise=True)
        bt_pasta.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bt_pasta.setToolTip(f"Abrir a pasta dos vídeos ({VIDEOS})")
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
        detalhe.setMinimumWidth(300)
        dl = QVBoxLayout(detalhe)
        dl.setContentsMargins(8, 12, 12, 8)
        if TEM_LEITOR:
            self.ecra = QVideoWidget()
            self.ecra.setMinimumSize(240, 160)
            self.leitor = QMediaPlayer(self)
            self.saida_audio = QAudioOutput(self)
            self.leitor.setAudioOutput(self.saida_audio)
            self.leitor.setVideoOutput(self.ecra)
            self.leitor.setLoops(-1)  # repete sem parar
            dl.addWidget(self.ecra, 1)
        else:
            self.leitor = None
            self.ecra = QLabel("Sem QtMultimedia: duplo clique abre no leitor do sistema")
            self.ecra.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.ecra.setStyleSheet(f"color: {c.apagado.name()};")
            dl.addWidget(self.ecra, 1)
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
        botoes = [
            ("media-playback-start", "Play/Pausa", "Tocar ou pausar", self._tocar_pausar),
            ("document-open", "Abrir", "Abrir no leitor do sistema", self._abrir_externo),
            ("document-save-as", "Guardar", "Guardar uma cópia noutro sítio", self._guardar_como),
            ("view-refresh", "Repetir", "Pôr o mesmo pedido na caixa", self._repetir_pedido),
            ("edit-delete", "", "Apagar", self._apagar),
        ]
        if not TEM_LEITOR:
            botoes.pop(0)
        for icone, texto, dica, acao in botoes:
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
        divisor.setSizes([520, 420])
        lay.addWidget(divisor, 1)

        # caixa do pedido (com a primeira frame por cima)
        baixo = QHBoxLayout()
        baixo.setContentsMargins(24, 6, 24, 4)
        caixa = QFrame(objectName="caixa")
        caixa.setStyleSheet(
            f"#caixa {{ background: {c.base.name()}; border: 1px solid {c.borda.name()};"
            " border-radius: 16px; }")
        cv = QVBoxLayout(caixa)
        cv.setContentsMargins(10, 6, 6, 6)
        cv.setSpacing(4)
        self.faixa_frame = QHBoxLayout()
        self.faixa_frame.setSpacing(6)
        self.faixa_frame.addStretch(1)
        self.caixa_frame = QWidget()
        self.caixa_frame.setLayout(self.faixa_frame)
        self.caixa_frame.hide()
        cv.addWidget(self.caixa_frame)
        cl = QHBoxLayout()
        cl.setContentsMargins(0, 0, 0, 0)
        self.bt_anexar = QToolButton(text="📎", autoRaise=True)
        self.bt_anexar.setToolTip("Usar uma imagem como primeira frame do vídeo")
        self.bt_anexar.clicked.connect(self._escolher_frame)
        cl.addWidget(self.bt_anexar, 0, Qt.AlignmentFlag.AlignBottom)
        self.entrada = classe_entrada()
        self.entrada.setPlaceholderText("Descreve o vídeo…  (Shift+Enter muda de linha)")
        self.entrada.setStyleSheet("QPlainTextEdit { background: transparent; }")
        self.entrada.enviar.connect(self.gerar)
        self.entrada.parar.connect(self.parar)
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

    def _opcao(self, topo: QHBoxLayout, rotulo: str, chave: str) -> QComboBox:
        topo.addWidget(QLabel(rotulo))
        combo = QComboBox()
        combo.currentTextChanged.connect(
            lambda t: (self.definicoes.setValue(chave, t) if t else None, self._mostrar_preco()))
        topo.addWidget(combo)
        topo.addSpacing(6)
        return combo

    def _vazio(self) -> QWidget:
        c = self.cores
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(40, 60, 40, 20)
        lay.setSpacing(10)
        titulo = QLabel("Que vídeo queres?")
        titulo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = titulo.font()
        f.setPointSizeF(f.pointSizeF() * 1.7)
        f.setWeight(f.Weight.DemiBold)
        titulo.setFont(f)
        lay.addWidget(titulo)
        sub = QLabel("Cada vídeo demora uns minutos. Ficam guardados e aparecem aqui.")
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

    def _buscar_modelos(self) -> None:
        try:
            self.sinais.modelos.emit(modelos_de_video(self.cli))
        except ErroAPI as e:
            self.sinais.modelos.emit({"__erro__": str(e)})

    def _ao_receber_modelos(self, modelos: dict) -> None:
        if "__erro__" in modelos:
            self.preco.setText("sem lista de modelos")
            self.preco.setToolTip(modelos["__erro__"])
            return
        self.modelos = modelos
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItems(sorted(modelos))
        if self.modelo not in modelos and modelos:
            self.modelo = MODELO_VIDEO if MODELO_VIDEO in modelos else sorted(modelos)[0]
        self.combo.setCurrentText(self.modelo)
        self.combo.blockSignals(False)
        self._encher_opcoes()

    def _escolher_modelo(self, texto: str) -> None:
        texto = texto.strip()
        if not texto or texto == self.modelo:
            return
        if self.modelos and texto not in self.modelos:
            sem_prefixo = [i for i in self.modelos if i.split("/", 1)[-1] == texto]
            if len(sem_prefixo) != 1:
                self.combo.setCurrentText(self.modelo)
                self.estado.setText(f"«{texto}» não é um modelo de vídeo que eu conheça")
                return
            texto = sem_prefixo[0]
        self.modelo = texto
        self.combo.setCurrentText(texto)
        self.definicoes.setValue("modelo_video", texto)
        self._encher_opcoes()
        self._atualizar_estado()

    def _encher_opcoes(self) -> None:
        """Mete nas caixas só as durações, resoluções e proporções que o modelo aceita."""
        m = self.modelos.get(self.modelo) or {}
        for combo, chave, campo, sufixo in [
            (self.duracao, "duracao_video", "supported_durations", " s"),
            (self.resolucao, "resolucao_video", "supported_resolutions", ""),
            (self.proporcao, "proporcao_video", "supported_aspect_ratios", ""),
        ]:
            valores = [f"{v}{sufixo}" for v in (m.get(campo) or [])]
            guardado = str(self.definicoes.value(chave, ""))
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(valores)
            if guardado in valores:
                combo.setCurrentText(guardado)
            combo.blockSignals(False)
            combo.setEnabled(bool(valores))
        tem_audio = bool(m.get("generate_audio"))
        self.audio.setEnabled(tem_audio)
        aceita_frame = "first_frame" in (m.get("supported_frame_images") or [])
        self.bt_anexar.setEnabled(aceita_frame)
        if not aceita_frame and self.primeira_frame:
            self._tirar_frame()
        self._mostrar_preco()

    def _duracao(self) -> int | None:
        t = self.duracao.currentText().removesuffix(" s")
        return int(t) if t.isdigit() else None

    def _mostrar_preco(self) -> None:
        m = self.modelos.get(self.modelo)
        audio = self.audio.isChecked() and self.audio.isEnabled()
        p = preco_por_segundo(m, audio)
        d = self._duracao()
        if not p:
            self.preco.setText("")
            return
        baixo, alto = p
        if d:
            self.preco.setText(f"~{dinheiro(baixo * d)}" + (f"–{dinheiro(alto * d)}" if alto != baixo else "")
                               + " por vídeo")
        else:
            self.preco.setText(f"~{dinheiro(baixo)}/s")
        self.preco.setToolTip("estimativa a partir dos preços por segundo do modelo (variam com a "
                              "resolução e o áudio); o custo real aparece depois de cada vídeo")

    # ── galeria ──

    def _carregar(self) -> None:
        self.galeria.clear()
        for v in videos_guardados():
            self._juntar_item(v)
        self.paginas.setCurrentIndex(1 if self.galeria.count() else 0)
        if self.galeria.count():
            self.galeria.setCurrentRow(0)
        else:
            self._mostrar(None)

    def _icone(self, v: Video) -> QIcon:
        if v.miniatura.exists():
            pix = QPixmap(str(v.miniatura))
            if not pix.isNull():
                return QIcon(pix.scaled(MINIATURA, MINIATURA, Qt.AspectRatioMode.KeepAspectRatio,
                                        Qt.TransformationMode.SmoothTransformation))
        return QIcon.fromTheme("video-x-generic", QIcon.fromTheme("media-playback-start"))

    def _juntar_item(self, v: Video, topo: bool = False) -> QListWidgetItem:
        item = QListWidgetItem(self._icone(v), "")
        item.setData(Qt.ItemDataRole.UserRole, v)
        item.setToolTip(v.pedido or v.caminho.name)
        item.setSizeHint(QSize(MINIATURA + 12, MINIATURA + 12))
        if topo:
            self.galeria.insertItem(0, item)
        else:
            self.galeria.addItem(item)
        return item

    def _atual(self) -> Video | None:
        item = self.galeria.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _mostrar(self, item: QListWidgetItem | None) -> None:
        v = item.data(Qt.ItemDataRole.UserRole) if item else None
        for bt in self.botoes:
            bt.setEnabled(v is not None)
        if self.leitor:
            self.leitor.stop()
            self.leitor.setSource(QUrl())
        if v is None:
            self.texto.clear()
            self.meta.clear()
            return
        if self.leitor:
            self.leitor.setSource(QUrl.fromLocalFile(str(v.caminho)))
        self.texto.setText(v.pedido or "(sem pedido guardado)")
        partes = []
        if v.modelo:
            partes.append(nome_curto(v.modelo))
        if v.duracao:
            partes.append(f"{v.duracao} s")
        for x in (v.resolucao, v.proporcao):
            if x:
                partes.append(x)
        if v.modelo and not v.audio:
            partes.append("sem áudio")
        if v.custo:
            partes.append(dinheiro(v.custo))
        if v.criada:
            try:
                partes.append(datetime.fromisoformat(v.criada).strftime("%d/%m %H:%M"))
            except ValueError:
                pass
        if v.primeira_frame:
            partes.append("com primeira frame")
        self.meta.setText(" · ".join(partes))

    def _tocar_pausar(self) -> None:
        if not self.leitor or not self._atual():
            return
        if self.leitor.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.leitor.pause()
        else:
            self.leitor.play()

    def _menu(self, pos) -> None:
        if not self.galeria.itemAt(pos):
            return
        menu = QMenu(self)
        menu.addAction(QIcon.fromTheme("document-open"), "Abrir", self._abrir_externo)
        menu.addAction(QIcon.fromTheme("document-save-as"), "Guardar como…", self._guardar_como)
        menu.addAction(QIcon.fromTheme("view-refresh"), "Repetir pedido", self._repetir_pedido)
        menu.addSeparator()
        menu.addAction(QIcon.fromTheme("edit-delete"), "Apagar", self._apagar)
        menu.exec(self.galeria.mapToGlobal(pos))

    def _abrir_externo(self) -> None:
        if v := self._atual():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(v.caminho)))

    def _abrir_pasta(self) -> None:
        VIDEOS.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(VIDEOS)))

    def _guardar_como(self) -> None:
        v = self._atual()
        if not v:
            return
        destino, _ = QFileDialog.getSaveFileName(
            self, "Guardar vídeo", str(Path.home() / "Vídeos" / v.caminho.name), "Vídeo (*.mp4)")
        if destino:
            Path(destino).write_bytes(v.caminho.read_bytes())
            self.estado.setText(f"guardado em {destino}")

    def _repetir_pedido(self) -> None:
        v = self._atual()
        if not v:
            return
        self.entrada.setPlainText(v.pedido)
        if v.modelo and v.modelo != self.modelo:
            self._escolher_modelo(v.modelo)
        for combo, valor in [(self.duracao, f"{v.duracao} s" if v.duracao else ""),
                             (self.resolucao, v.resolucao), (self.proporcao, v.proporcao)]:
            if valor and combo.findText(valor) >= 0:
                combo.setCurrentText(valor)
        if v.modelo:
            self.audio.setChecked(v.audio)
        self._tirar_frame()
        if v.primeira_frame and Path(v.primeira_frame).exists():
            self._definir_frame(Path(v.primeira_frame))
        self.entrada.setFocus()

    def _apagar(self) -> None:
        v = self._atual()
        if not v:
            return
        if QMessageBox.question(self, "Apagar vídeo", "Apagar este vídeo? Não dá para desfazer.") \
                != QMessageBox.StandardButton.Yes:
            return
        if self.leitor:
            self.leitor.stop()
            self.leitor.setSource(QUrl())
        v.apagar()
        linha = self.galeria.currentRow()
        self.galeria.takeItem(linha)
        if self.galeria.count():
            self.galeria.setCurrentRow(min(linha, self.galeria.count() - 1))
        else:
            self.paginas.setCurrentIndex(0)
            self._mostrar(None)

    # ── primeira frame ──

    def _escolher_frame(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Primeira frame", str(Path.home()),
                                           "Imagens (*.png *.jpg *.jpeg *.webp)")
        if f:
            self._definir_frame(Path(f))

    def _definir_frame(self, caminho: Path) -> None:
        self._tirar_frame()
        self.primeira_frame = caminho
        ref = Referencia(caminho, self.cores)
        ref.tirar.connect(lambda _: self._tirar_frame())
        self.faixa_frame.insertWidget(0, ref)
        self.caixa_frame.show()

    def _tirar_frame(self) -> None:
        self.primeira_frame = None
        for i in reversed(range(self.faixa_frame.count())):
            w = self.faixa_frame.itemAt(i).widget()
            if w:
                w.deleteLater()
        self.caixa_frame.hide()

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
        self.estado_api = "a submeter"
        self.parar_evento = threading.Event()
        self.t0 = time.monotonic()
        audio = self.audio.isChecked() or not self.audio.isEnabled()
        args = (self.pedido, self.modelo, texto, self._duracao(),
                self.resolucao.currentText() or None, self.proporcao.currentText() or None,
                audio, self.primeira_frame, self.parar_evento)
        threading.Thread(target=self._trabalho, args=args, daemon=True).start()
        self.entrada.clear()
        self._tirar_frame()
        self._botao(False)
        self.cronometro.start()
        self._atualizar_estado()

    def _trabalho(self, pedido, modelo, texto, duracao, resolucao, proporcao, audio, frame, parar) -> None:
        try:
            v = gerar(self.cli, modelo, texto, duracao, resolucao, proporcao, audio, frame, parar,
                      lambda estado, pct: self.sinais.progresso.emit(pedido, estado, pct))
            self.sinais.feito.emit(pedido, v)
        except ErroAPI as e:
            self.sinais.erro.emit(pedido, str(e))
        except Exception as e:  # noqa: BLE001
            self.sinais.erro.emit(pedido, f"{type(e).__name__}: {e}")

    def _ao_progresso(self, pedido: int, estado: str, pct) -> None:
        if pedido != self.pedido:
            return
        nomes = {"pending": "na fila", "in_progress": "a gerar"}
        self.estado_api = nomes.get(estado, estado) + (f" {pct}%" if pct is not None else "")
        self._atualizar_estado()

    def _ao_terminar(self, pedido: int, v) -> None:
        if pedido != self.pedido:
            return
        self._fim()
        if v is None:
            return
        self.custo_sessao += v.custo
        item = self._juntar_item(v, topo=True)
        self.paginas.setCurrentIndex(1)
        self.galeria.setCurrentItem(item)
        self.galeria.scrollToTop()
        if self.leitor:
            self.leitor.play()
        minutos, segundos = divmod(int(time.monotonic() - self.t0), 60)
        self.estado.setText(f"feito em {minutos}m{segundos:02d}s · {dinheiro(v.custo)}"
                            f" · {dinheiro(self.custo_sessao)} desde que abriste a janela")

    def _ao_erro(self, pedido: int, msg: str) -> None:
        if pedido != self.pedido:
            return
        self._fim()
        self.ultimo_erro = msg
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
        self.estado.setText("parei de esperar, mas o vídeo pode continuar a ser gerado e cobrado")

    def _fim(self) -> None:
        self.pedido = 0
        self.parar_evento = None
        self.cronometro.stop()
        self._botao(True)
        self.estado.setToolTip("")

    def _atualizar_estado(self) -> None:
        if self.pedido:
            minutos, segundos = divmod(int(time.monotonic() - self.t0), 60)
            self.estado.setText(f"{nome_curto(self.modelo)}: {self.estado_api}… "
                                f"{minutos}m{segundos:02d}s  ·  Esc para parar")
        elif not self.ultimo_erro:
            self.estado.setText("Enter gera · demora uns minutos · 📎 junta uma primeira frame")

    def focar(self) -> None:
        self.entrada.setFocus()

    def sair(self) -> None:
        """Para o leitor quando se troca de secção."""
        if self.leitor:
            self.leitor.pause()
