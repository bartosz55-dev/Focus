"""Qt widgets for choosing clips: the selection rules, the character library menu and the trimming dialog."""
from functools import partial
from pathlib import Path
from typing import Any, Optional

import cv2
from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLayout, QMenu, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget
)

from scenepack_generator_backend import CharacterLibrary

TEXTS = {
    "English": {
        "rate": "Rate clips", "rate_tip": "Scores every clip after the scan. The rules here need it.",
        "all": "Keep all clips", "clips": "Keep the best clips:", "minutes": "Keep the best minutes:",
        "any": "Anyone", "solo": "Solo only", "together": "With second character",
        "company_tip": "Solo means no other face is visible. People seen from behind are not noticed.",
        "second": "Second character", "second_tip": "Choose it before the scan.",
        "repeats": "No repeats", "repeats_tip": "Of clips with the same shots in recaps, flashbacks and openings only the best one stays.",
        "text": "No burned-in text", "text_tip": "Leaves out clips with subtitles or captions in the picture.",
        "size": "Size limit (GB):", "size_off": "off",
        "size_tip": "The bitrate is lowered to fit, one sound track is kept, and if the picture would suffer the file is split into parts.",
        "image": "Choose image...", "none": "None", "characters": "Characters", "save": "Save current...",
        "save_title": "Save character", "save_prompt": "Name of the character:", "delete": "Delete",
        "no_image": "Choose a reference image or a gallery character first.",
        "score": "Score", "repeat": "repeat", "text_tag": "text", "logo": "logo", "solo_tag": "solo", "together_tag": "together",
        "resume": "A render was interrupted: {name}, {done} of {total} clips are ready.", "continue": "Continue", "discard": "Discard",
        "trim": "Preview and trim", "start": "Start (s)", "end": "End (s)", "play": "Play in the system player", "first": "First frame", "last": "Last frame",
        "phone": "CapCut (4 GB)",
    },
    "Polski": {
        "rate": "Oceniaj klipy", "rate_tip": "Po skanie ocenia każdy klip. Reguły obok z tego korzystają.",
        "all": "Zostaw wszystkie klipy", "clips": "Zostaw najlepsze klipy:", "minutes": "Zostaw najlepsze minuty:",
        "any": "Wszyscy", "solo": "Tylko solo", "together": "Z drugą postacią",
        "company_tip": "Solo znaczy, że nie widać innej twarzy. Osoby stojące tyłem nie są zauważane.",
        "second": "Druga postać", "second_tip": "Wybierz przed skanem.",
        "repeats": "Bez powtórek", "repeats_tip": "Z klipów z tymi samymi ujęciami (streszczenia, retrospekcje, openingi) zostaje tylko najlepszy.",
        "text": "Bez wypalonych napisów", "text_tip": "Pomija klipy z napisami w obrazie.",
        "size": "Limit rozmiaru (GB):", "size_off": "brak",
        "size_tip": "Program obniża bitrate, zostawia jedną ścieżkę audio, a gdy obraz by na tym ucierpiał, dzieli plik na części.",
        "image": "Wybierz obraz...", "none": "Brak", "characters": "Postacie", "save": "Zapisz bieżącą...",
        "save_title": "Zapisz postać", "save_prompt": "Imię postaci:", "delete": "Usuń",
        "no_image": "Najpierw wybierz zdjęcie albo postać z galerii.",
        "score": "Ocena", "repeat": "powtórka", "text_tag": "napisy", "logo": "logo", "solo_tag": "solo", "together_tag": "razem",
        "resume": "Render został przerwany: {name}, gotowe {done} z {total} klipów.", "continue": "Dokończ", "discard": "Odrzuć",
        "trim": "Podgląd i przycinanie", "start": "Początek (s)", "end": "Koniec (s)", "play": "Odtwórz w odtwarzaczu systemowym", "first": "Pierwsza klatka", "last": "Ostatnia klatka",
        "phone": "CapCut (4 GB)",
    },
}


def text(language: str, key: str) -> str:
    return TEXTS.get(language, TEXTS["English"])[key]


def _add_action(menu: QMenu, label: str, action) -> None:
    # Qt hands the click handler a "checked" value, which must not end up as the argument of the action
    menu.addAction(label).triggered.connect(lambda *_: action())


def character_name(path: str) -> str:
    """The name a library portrait was saved under, or the plain file name."""
    return next((c["name"] for c in CharacterLibrary.load() if Path(c["image"]).resolve() == Path(path).resolve()), Path(path).stem)


class FlowLayout(QLayout):
    """A row that continues on the next line when the window is too narrow. Takes the calls of QHBoxLayout."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []

    def addItem(self, item) -> None:
        self._items.append(item)

    def addLayout(self, layout, _stretch: int = 0) -> None:
        self.addChildLayout(layout)
        self.addItem(layout)

    def addStretch(self, _stretch: int = 0) -> None:
        """Nothing to stretch: every item keeps its natural width."""

    def addSpacing(self, _size: int) -> None:
        """Items are separated by spacing() alone, otherwise a new line could begin with a gap."""

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, move: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        gap = max(0, self.spacing())
        x, y, line, line_height = area.x(), area.y(), [], 0

        def finish_line() -> None:
            if move:
                for item, left, size in line:
                    item.setGeometry(QRect(QPoint(left, y + (line_height - size.height()) // 2), size))

        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint().expandedTo(item.minimumSize())
            size = QSize(min(hint.width(), max(area.width(), item.minimumSize().width())), hint.height())
            if line and x + size.width() > area.x() + area.width():
                finish_line()
                x, y, line, line_height = area.x(), y + line_height + min(gap, 8), [], 0
            line.append((item, x, size))
            x += size.width() + gap
            line_height = max(line_height, size.height())
        finish_line()
        return y + line_height - rect.y() + margins.bottom()


class ClipSelectionPanel(QWidget):
    """Which clips to keep. Set before a scan, or changed afterwards with the table following at once."""
    settings_changed = Signal()
    rules_changed = Signal()

    KEEP = ("all", "clips", "minutes")
    COMPANY = ("any", "solo", "together")

    def __init__(self, language: str, settings: dict):
        super().__init__()
        self.language = language
        self.companion = ""
        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 0, 0, 0)
        first, second = FlowLayout(), FlowLayout()
        for row in (first, second):
            row.setSpacing(12)
            rows.addLayout(row)

        self.chk_rate = QCheckBox()
        self.combo_keep = QComboBox()
        self.combo_keep.addItems([""] * 3)
        self.spin_clips = QSpinBox()
        self.spin_clips.setRange(1, 100000)
        self.spin_minutes = QDoubleSpinBox()
        self.spin_minutes.setRange(0.1, 10000)
        self.spin_minutes.setDecimals(1)
        self.combo_company = QComboBox()
        self.combo_company.addItems([""] * 3)
        self.btn_companion = QPushButton()
        for widget in (self.chk_rate, self.combo_keep, self.spin_clips, self.spin_minutes, self.combo_company, self.btn_companion):
            first.addWidget(widget)

        self.chk_repeats, self.chk_text = QCheckBox(), QCheckBox()
        self.lbl_size = QLabel()
        self.spin_size = QDoubleSpinBox()
        self.spin_size.setRange(0, 1000)
        self.spin_size.setDecimals(1)
        for widget in (self.chk_repeats, self.chk_text, self.lbl_size, self.spin_size):
            second.addWidget(widget)

        self.load(settings)
        self.set_language(language)
        self.btn_companion.clicked.connect(self._choose_companion)
        self.chk_rate.toggled.connect(self._rate_toggled)
        self.spin_size.valueChanged.connect(lambda _: self.settings_changed.emit())
        for signal in (self.combo_keep.currentIndexChanged, self.combo_company.currentIndexChanged, self.spin_clips.valueChanged,
                       self.spin_minutes.valueChanged, self.chk_repeats.toggled, self.chk_text.toggled):
            signal.connect(self._rule_touched)
        self._sync()

    def _rate_toggled(self) -> None:
        self._sync()
        self.settings_changed.emit()

    def _rule_touched(self, *_) -> None:
        self._sync()
        self.settings_changed.emit()
        self.rules_changed.emit()

    def _sync(self) -> None:
        self.spin_clips.setVisible(self.combo_keep.currentIndex() == 1)
        self.spin_minutes.setVisible(self.combo_keep.currentIndex() == 2)
        for widget in (self.combo_keep, self.spin_clips, self.spin_minutes, self.combo_company, self.btn_companion, self.chk_repeats, self.chk_text):
            widget.setEnabled(self.chk_rate.isChecked())

    def set_language(self, language: str) -> None:
        self.language = language
        for widget, key in ((self.chk_rate, "rate"), (self.chk_repeats, "repeats"), (self.chk_text, "text"), (self.lbl_size, "size")):
            widget.setText(text(language, key))
            widget.setToolTip(text(language, f"{key}_tip"))
        for combo, keys in ((self.combo_keep, self.KEEP), (self.combo_company, self.COMPANY)):
            for index, key in enumerate(keys):
                combo.setItemText(index, text(language, key))
        self.combo_company.setToolTip(text(language, "company_tip"))
        self.btn_companion.setToolTip(text(language, "second_tip"))
        self.spin_size.setToolTip(text(language, "size_tip"))
        self.spin_size.setSpecialValueText(text(language, "size_off"))
        self._show_companion()

    def _show_companion(self) -> None:
        name = character_name(self.companion) if self.companion else "-"
        self.btn_companion.setText(f"{text(self.language, 'second')}: {name}")

    def _choose_companion(self) -> None:
        menu = QMenu(self)
        for character in CharacterLibrary.load():
            _add_action(menu, character["name"], partial(self.set_companion, character["image"]))
        menu.addSeparator()
        _add_action(menu, text(self.language, "image"), self._browse_companion)
        _add_action(menu, text(self.language, "none"), partial(self.set_companion, ""))
        menu.exec(self.btn_companion.mapToGlobal(self.btn_companion.rect().bottomLeft()))

    def _browse_companion(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, text(self.language, "second"), "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self.set_companion(path)

    def set_companion(self, path: str) -> None:
        self.companion = path
        self._show_companion()

    @property
    def rates_clips(self) -> bool:
        return self.chk_rate.isChecked()

    @property
    def max_size_gb(self) -> Optional[float]:
        return self.spin_size.value() or None

    def rules(self) -> dict:
        """Arguments for scenepack_analysis.select_clips."""
        keep = self.KEEP[self.combo_keep.currentIndex()]
        return {
            "best_clips": self.spin_clips.value() if keep == "clips" else 0,
            "best_minutes": self.spin_minutes.value() if keep == "minutes" else 0.0,
            "company": self.COMPANY[self.combo_company.currentIndex()],
            "skip_repeats": self.chk_repeats.isChecked(),
            "skip_text": self.chk_text.isChecked(),
        }

    def values(self) -> dict:
        """The state under the names the presets of both apps use."""
        return {
            "rate_clips": self.chk_rate.isChecked(), "keep": self.KEEP[self.combo_keep.currentIndex()],
            "best_clips": self.spin_clips.value(), "best_minutes": round(self.spin_minutes.value(), 1),
            "company": self.COMPANY[self.combo_company.currentIndex()], "skip_repeats": self.chk_repeats.isChecked(),
            "skip_text": self.chk_text.isChecked(), "max_size_gb": round(self.spin_size.value(), 1),
        }

    def load(self, values: dict) -> None:
        self.chk_rate.setChecked(bool(values.get("rate_clips", self.chk_rate.isChecked() or "rate_clips" not in values)))
        if values.get("keep") in self.KEEP:
            self.combo_keep.setCurrentIndex(self.KEEP.index(values["keep"]))
        if values.get("company") in self.COMPANY:
            self.combo_company.setCurrentIndex(self.COMPANY.index(values["company"]))
        for spin, key, default in ((self.spin_clips, "best_clips", 100), (self.spin_minutes, "best_minutes", 10.0), (self.spin_size, "max_size_gb", 0.0)):
            try:
                spin.setValue(type(default)(values.get(key, default)))
            except (TypeError, ValueError):
                spin.setValue(default)
        self.chk_repeats.setChecked(bool(values.get("skip_repeats", False)))
        self.chk_text.setChecked(bool(values.get("skip_text", False)))


class CharacterMenuButton(QPushButton):
    """Saved characters: use one, save the current reference, delete one."""
    chosen = Signal(str, str)  # image path, detection mode

    def __init__(self, language: str, current_reference):
        super().__init__()
        self.current_reference = current_reference  # returns (image path, mode) or None
        self.set_language(language)
        self.clicked.connect(self._open)

    def set_language(self, language: str) -> None:
        self.language = language
        self.setText(text(language, "characters"))

    def _open(self) -> None:
        menu = QMenu(self)
        characters = CharacterLibrary.load()
        for character in characters:
            _add_action(menu, character["name"], partial(self.chosen.emit, character["image"], character["mode"]))
        menu.addSeparator()
        _add_action(menu, text(self.language, "save"), self.save_current)
        if characters:
            delete = menu.addMenu(text(self.language, "delete"))
            for character in characters:
                _add_action(delete, character["name"], partial(CharacterLibrary.delete, character["name"]))
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def save_current(self) -> None:
        reference = self.current_reference()
        if not reference:
            QMessageBox.information(self, text(self.language, "save_title"), text(self.language, "no_image"))
            return
        name, accepted = QInputDialog.getText(self, text(self.language, "save_title"), text(self.language, "save_prompt"))
        if accepted and name.strip():
            try:
                CharacterLibrary.save(name, *reference)
            except (OSError, ValueError) as e:
                QMessageBox.warning(self, text(self.language, "save_title"), str(e))


class ResumeBar(QFrame):
    """Offers to finish an interrupted render."""
    resumed = Signal()
    discarded = Signal()

    def __init__(self, language: str):
        super().__init__()
        self.job: Optional[dict] = None
        row = QHBoxLayout(self)
        self.label = QLabel()
        self.btn_continue, self.btn_discard = QPushButton(), QPushButton()
        self.btn_continue.clicked.connect(self.resumed)
        self.btn_discard.clicked.connect(self.discarded)
        row.addWidget(self.label, 1)
        row.addWidget(self.btn_discard)
        row.addWidget(self.btn_continue)
        self.set_language(language)

    def set_language(self, language: str) -> None:
        self.language = language
        self.btn_continue.setText(text(language, "continue"))
        self.btn_discard.setText(text(language, "discard"))
        self.show_job(self.job)

    def show_job(self, job: Optional[dict]) -> None:
        self.job = job
        self.setVisible(job is not None)
        if job:
            self.label.setText(text(self.language, "resume").format(name=Path(job["output"]).name, done=job["done"], total=job["total"]))


class TrimDialog(QDialog):
    """Shows the first and last frame of a clip and lets both be moved."""
    def __init__(self, parent, video_path: str, start_sec: float, end_sec: float, language: str = "English", on_play=None):
        super().__init__(parent)
        self.setWindowTitle(text(language, "trim"))
        self.capture = cv2.VideoCapture(video_path)
        fps, frames = self.capture.get(cv2.CAP_PROP_FPS), self.capture.get(cv2.CAP_PROP_FRAME_COUNT)
        self.frame_seconds = 1 / fps if fps and fps > 0 else 1 / 24
        length = frames * self.frame_seconds if frames and frames > 0 else end_sec + 60

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"<b>{Path(video_path).name}</b>"))
        grid = QGridLayout()
        layout.addLayout(grid)
        self.frames, self.spins = [], []
        for column, (title, caption, value) in enumerate((("start", "first", start_sec), ("end", "last", end_sec))):
            picture = QLabel()
            picture.setFixedSize(320, 180)
            picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
            spin = QDoubleSpinBox()
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setKeyboardTracking(False)
            spin.setRange(0, max(length, end_sec))
            spin.setValue(value)
            grid.addWidget(QLabel(text(language, caption)), 0, column)
            grid.addWidget(picture, 1, column)
            line = QHBoxLayout()
            line.addWidget(QLabel(text(language, title)))
            line.addWidget(spin, 1)
            grid.addLayout(line, 2, column)
            self.frames.append(picture)
            self.spins.append(spin)
            spin.valueChanged.connect(lambda _, index=column: self._moved(index))

        buttons = QHBoxLayout()
        if on_play:
            btn_play = QPushButton(text(language, "play"))
            btn_play.clicked.connect(on_play)
            buttons.addWidget(btn_play)
        buttons.addStretch()
        btn_cancel, btn_ok = QPushButton("Cancel" if language != "Polski" else "Anuluj"), QPushButton("OK")
        btn_cancel.clicked.connect(self.reject)
        btn_ok.clicked.connect(self.accept)
        btn_ok.setDefault(True)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(btn_ok)
        layout.addLayout(buttons)
        self.finished.connect(lambda _: self.capture.release())
        self._show_frame(0)
        self._show_frame(1)

    def times(self) -> tuple:
        return self.spins[0].value(), self.spins[1].value()

    def _moved(self, index: int) -> None:
        start, end = self.times()
        if end - start < 0.1:
            spin = self.spins[index]
            spin.blockSignals(True)
            spin.setValue(end - 0.1 if index == 0 else start + 0.1)
            spin.blockSignals(False)
        self._show_frame(index)

    def _show_frame(self, index: int) -> None:
        moment = self.spins[index].value() - (self.frame_seconds if index == 1 else 0)
        self.capture.set(cv2.CAP_PROP_POS_MSEC, max(0.0, moment) * 1000.0)
        ok, frame = self.capture.read() if self.capture.isOpened() else (False, None)
        if not ok or frame is None:
            self.frames[index].setText("-")
            return
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.shape[1] * 3, QImage.Format.Format_RGB888).copy()
        self.frames[index].setPixmap(QPixmap.fromImage(image).scaled(
            self.frames[index].size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))


def rating_text(language: str, report: Any) -> str:
    """Score and tags for the table, for example '87 · solo · repeat'."""
    if not report or report.get("score") is None:
        return ""
    tags = [str(report["score"])]
    if report.get("company") == "solo":
        tags.append(text(language, "solo_tag"))
    if report.get("together"):
        tags.append(text(language, "together_tag"))
    if report.get("repeat_of") is not None:
        tags.append(text(language, "repeat"))
    if report.get("text"):
        tags.append(text(language, "text_tag"))
    if report.get("logo"):
        tags.append(text(language, "logo"))
    return " · ".join(tags)
