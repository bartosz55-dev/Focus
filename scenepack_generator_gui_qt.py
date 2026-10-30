import os
import sys
import json
import logging
import subprocess
import platform
import shutil
from pathlib import Path
from typing import List, Tuple, Optional, Any, Dict, Union, Set, Callable

# macOS specific GUI fixes to prevent Cocoa/Qt/OpenCV collisions and window hiding
if sys.platform == "darwin":
    os.environ["QT_MAC_WANTS_LAYER"] = "1"
    os.environ["OPENCV_UI_BACKEND"] = "none"

import cv2

from PySide6.QtCore import Qt, QUrl, QTimer, Slot, QRectF, QPropertyAnimation, QEasingCurve, QParallelAnimationGroup, QSequentialAnimationGroup, QPoint
from PySide6.QtGui import QFont, QPixmap, QImage, QDesktopServices, QPainter, QColor, QPen, QIcon, QLinearGradient
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QLineEdit, QCheckBox, QSlider, QProgressBar, QComboBox,
    QScrollArea, QTabWidget, QFrame, QMessageBox, QFileDialog, QTextEdit,
    QSplitter, QStackedWidget, QButtonGroup, QRadioButton, QAbstractItemView,
    QTableWidget, QTableWidgetItem, QHeaderView, QSizePolicy, QDialog, QSplashScreen,
    QGraphicsOpacityEffect, QListWidget, QListWidgetItem, QColorDialog, QInputDialog
)
import gc

# Import shared backend engine and helpers from scenepack_generator_backend
import scenepack_generator_backend as sg_engine
from scenepack_generator_backend import (
    ScenePackGenerator, get_translation, canonicalize_mode, APP_VERSION,
    get_changelog_text, get_app_dir, parse_video_paths, natural_sort_key,
    SleepInhibitor, PresetManager, generate_scene_standard_filename,
    ThreadOptimizer, SystemTelemetry
)
from scenepack_generator_workers_qt import (
    QtLogHandler, QtQueueProxy, ScanWorker, RenderWorker, GalleryScanWorker, AudioTrackWorker, MasterConcatWorker
)

def fix_qt_ampersand(text: str) -> str:
    if not text:
        return ""
    import re
    return re.sub(r'(?<!&)&(?!&)', '&&', text)

def get_application_icon() -> QIcon:
    """Load or programmatically render high-resolution Focus window and taskbar icon."""
    search_dirs = []
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        search_dirs.append(Path(meipass))
    search_dirs.extend([
        Path(get_app_dir()),
        Path(__file__).parent,
    ])
    
    # Check Windows-specific icon format first on Windows, PNG/ICNS on macOS
    file_candidates = ["icon.ico", "icon.png", "icon.icns"] if sys.platform == "win32" else ["icon.png", "icon.icns", "icon.ico"]
    for d in search_dirs:
        for fname in file_candidates:
            p = d / fname
            if p.exists() and p.is_file():
                ic = QIcon(str(p.resolve()))
                if not ic.isNull():
                    return ic

    # Vector fallback render: Apple HIG Dark Obsidian Glass Squircle with centered Focus Reticle
    size = 256
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    
    # Outer dark obsidian gradient squircle
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#1C1E26"))
    grad.setColorAt(1.0, QColor("#0A0B0E"))
    painter.setBrush(grad)
    painter.setPen(QPen(QColor(255, 255, 255, 25), 2))
    painter.drawRoundedRect(16, 16, size - 32, size - 32, 54, 54)
    
    # Viewfinder reticle corners (Modern Focus Branding)
    pen = QPen(QColor("#8B5CF6"), 14, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    m, l = 68, 36
    # Top-Left
    painter.drawPolyline([QPoint(m, m + l), QPoint(m, m), QPoint(m + l, m)])
    # Top-Right
    painter.drawPolyline([QPoint(size - m - l, m), QPoint(size - m, m), QPoint(size - m, m + l)])
    # Bottom-Left
    painter.drawPolyline([QPoint(m, size - m - l), QPoint(m, size - m), QPoint(m + l, size - m)])
    # Bottom-Right
    painter.drawPolyline([QPoint(size - m - l, size - m), QPoint(size - m, size - m), QPoint(size - m, size - m - l)])
    
    # Center focus point
    painter.setBrush(QColor("#C4B5FD"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(QPoint(size // 2, size // 2), 10, 10)
    painter.end()
    return QIcon(pix)

def get_system_font(size: int = 10, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """Returns native system font (San Francisco on macOS, Segoe UI on Windows)."""
    family = ".AppleSystemUIFont" if sys.platform == "darwin" else "Segoe UI"
    return QFont(family, size, weight)


def detect_default_system_language() -> str:
    """
    Detects the operating system language and maps to a supported language in Focus.
    Defaults to 'English' if unsupported or indeterminate.
    """
    try:
        from PySide6.QtCore import QLocale
        lang_code = QLocale.system().name().lower()
        if lang_code.startswith("pl"):
            return "Polski"
        elif lang_code.startswith("de"):
            return "Deutsch"
        elif lang_code.startswith("es"):
            return "Español"
        elif lang_code.startswith("fr"):
            return "Français"
        elif lang_code.startswith("ru"):
            return "Русский"
        elif lang_code.startswith("uk"):
            return "Українська"
        elif lang_code.startswith("ja"):
            return "日本語"
    except Exception:
        pass
    try:
        import locale
        loc_tuple = locale.getlocale()
        loc = (loc_tuple[0] or "en").lower() if loc_tuple and loc_tuple[0] else "en"
        if loc.startswith("pl"):
            return "Polski"
        elif loc.startswith("de"):
            return "Deutsch"
        elif loc.startswith("es"):
            return "Español"
        elif loc.startswith("fr"):
            return "Français"
        elif loc.startswith("ru"):
            return "Русский"
        elif loc.startswith("uk"):
            return "Українська"
        elif loc.startswith("ja"):
            return "日本語"
    except Exception:
        pass
    return "English"


class ModernCard(QFrame):
    """Rounded container frame with border styling for grouping UI elements."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ModernCard")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

class ToastNotification(QFrame):
    """Modern floating Toast Notification overlay at top-right."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ToastNotification")
        self.setStyleSheet("""
            QFrame#ToastNotification {
                background-color: rgba(20, 24, 33, 0.95);
                border: 1px solid rgba(0, 229, 255, 0.5);
                border-radius: 8px;
            }
        """)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        self.lbl_icon = QLabel("✨")
        self.lbl_icon.setFont(get_system_font(12))
        layout.addWidget(self.lbl_icon)
        
        self.lbl_msg = QLabel("")
        self.lbl_msg.setFont(get_system_font(10, QFont.Weight.Bold))
        self.lbl_msg.setStyleSheet("color: #FFFFFF;")
        layout.addWidget(self.lbl_msg)
        
        self.opacity_effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.opacity_effect)
        self.hide()
        
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.fade_out)

    def show_toast(self, text: str, icon: str = "✨", duration_ms: int = 3200):
        self.lbl_msg.setText(text)
        self.lbl_icon.setText(icon)
        self.adjustSize()
        if self.parent():
            p_rect = self.parent().rect()
            self.move(p_rect.width() - self.width() - 24, 24)
            self.raise_()
        
        self.show()
        self.opacity_effect.setOpacity(0.0)
        self.anim = QPropertyAnimation(self.opacity_effect, b"opacity", self)
        self.anim.setDuration(250)
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(1.0)
        self.anim.setEasingCurve(QEasingCurve.OutQuad)
        self.anim.start()
        
        self.timer.start(duration_ms)

    def show_message(self, text: str, icon: str = "✨", duration_ms: int = 3200):
        self.show_toast(text, icon, duration_ms)

    def fade_out(self):
        self.anim = QPropertyAnimation(self.opacity_effect, b"opacity", self)
        self.anim.setDuration(300)
        self.anim.setStartValue(1.0)
        self.anim.setEndValue(0.0)
        self.anim.setEasingCurve(QEasingCurve.InQuad)
        self.anim.finished.connect(self.hide)
        self.anim.start()

class MiniPreviewDialog(QDialog):
    """Mini-preview dialog showing segment preview information and option to play."""
    def __init__(self, parent, video_path: str, start_sec: float, end_sec: float):
        super().__init__(parent)
        self.setWindowTitle(f"Clip Preview ({start_sec:.2f}s - {end_sec:.2f}s)")
        self.setMinimumSize(440, 260)
        self.video_path = video_path
        self.start_sec = start_sec
        self.end_sec = end_sec

        layout = QVBoxLayout(self)
        
        lbl_info = QLabel(f"<b>Video:</b> {Path(video_path).name}<br><b>Segment:</b> {start_sec:.2f}s to {end_sec:.2f}s (Duration: {end_sec - start_sec:.2f}s)")
        lbl_info.setWordWrap(True)
        layout.addWidget(lbl_info)

        self.lbl_frame = QLabel()
        self.lbl_frame.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_frame.setFixedHeight(150)
        layout.addWidget(self.lbl_frame)

        self._load_preview_frame()

        btn_layout = QHBoxLayout()
        btn_play = QPushButton("▶️ Play Video in System Player")
        btn_play.clicked.connect(self._play_video)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(btn_play)
        btn_layout.addWidget(btn_close)
        layout.addLayout(btn_layout)

    def _load_preview_frame(self):
        try:
            cap = cv2.VideoCapture(self.video_path)
            cap.set(cv2.CAP_PROP_POS_MSEC, int(self.start_sec * 1000.0))
            ret, frame = cap.read()
            cap.release()

            if ret and frame is not None:
                h, w = frame.shape[:2]
                new_w = 320
                new_h = int(h * (new_w / w))
                frame_resized = cv2.resize(frame, (new_w, new_h))
                rgb = cv2.cvtColor(frame_resized, cv2.COLOR_BGR2RGB)
                qimg = QImage(rgb.data, new_w, new_h, new_w * 3, QImage.Format.Format_RGB888).copy()
                self.lbl_frame.setPixmap(QPixmap.fromImage(qimg))
            else:
                self.lbl_frame.setText("Preview frame unavailable")
        except Exception as e:
            logging.error(f"Failed to load preview frame: {e}")
            self.lbl_frame.setText("Preview frame unavailable")

    def _play_video(self):
        if self.video_path and os.path.exists(self.video_path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.video_path))

class PreferencesDialog(QDialog):
    """
    Modern Apple/macOS-styled Preferences & Settings Dialog.
    Allows changing Appearance (Dark/Light/System), 8 Accent Colors, Language, Audio Feedback, and Default Modes.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.main_app = parent
        self.selected_theme = getattr(parent, "current_theme", "violet") if parent else "violet"
        self.setModal(True)
        self.setFixedSize(540, 560)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self._init_ui()
        self.retranslate_dialog()

    def _init_ui(self):
        self.setObjectName("PreferencesDialog")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        # Header
        header_layout = QVBoxLayout()
        header_layout.setSpacing(4)
        self.lbl_title = QLabel(f"Focus Preferences ({APP_VERSION})")
        self.lbl_title.setFont(get_system_font(18, QFont.Weight.Bold))
        header_layout.addWidget(self.lbl_title)
        
        self.lbl_sub = QLabel("Customize appearance, accent theme, language, and behavior")
        self.lbl_sub.setObjectName("SubText")
        self.lbl_sub.setFont(get_system_font(10))
        header_layout.addWidget(self.lbl_sub)
        layout.addLayout(header_layout)

        # Scrollable Settings Container
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll_widget = QWidget()
        self.settings_layout = QVBoxLayout(scroll_widget)
        self.settings_layout.setContentsMargins(0, 0, 8, 0)
        self.settings_layout.setSpacing(12)
        scroll.setWidget(scroll_widget)
        layout.addWidget(scroll)

        # --- Card 1: Appearance Mode (Dark / Light / System) ---
        card_app = ModernCard(self)
        app_layout = QVBoxLayout(card_app)
        app_layout.setContentsMargins(16, 14, 16, 14)
        app_layout.setSpacing(10)

        self.lbl_card_app = QLabel("Appearance Mode")
        self.lbl_card_app.setFont(get_system_font(11, QFont.Weight.Bold))
        app_layout.addWidget(self.lbl_card_app)

        self.btn_group_mode = QButtonGroup(self)
        mode_btn_box = QHBoxLayout()
        mode_btn_box.setSpacing(8)

        self.btn_dark = QPushButton("🌙 Dark")
        self.btn_light = QPushButton("☀️ Light")
        self.btn_system = QPushButton("🖥️ System")

        cur_mode = self.main_app.settings.get("appearance_mode", "Dark") if (self.main_app and hasattr(self.main_app, "settings")) else "Dark"
        for btn, name in [(self.btn_dark, "Dark"), (self.btn_light, "Light"), (self.btn_system, "System")]:
            btn.setCheckable(True)
            btn.setObjectName("ModeBtn")
            self.btn_group_mode.addButton(btn)
            mode_btn_box.addWidget(btn)
            if cur_mode == name:
                btn.setChecked(True)
            btn.clicked.connect(lambda _, m=name: self._on_appearance_changed(m))

        app_layout.addLayout(mode_btn_box)
        self.settings_layout.addWidget(card_app)

        # --- Card 2: Accent Color Palette ---
        card_color = ModernCard(self)
        color_layout = QVBoxLayout(card_color)
        color_layout.setContentsMargins(16, 14, 16, 14)
        color_layout.setSpacing(10)

        self.lbl_card_color = QLabel("Accent Color")
        self.lbl_card_color.setFont(get_system_font(11, QFont.Weight.Bold))
        color_layout.addWidget(self.lbl_card_color)

        self.swatch_box = QHBoxLayout()
        self.swatch_box.setSpacing(10)

        self.color_swatches = {
            "violet": ("#8B5CF6", "Violet"),
            "blue": ("#2563EB", "Blue"),
            "green": ("#10B981", "Emerald"),
            "indigo": ("#6366F1", "Indigo"),
            "pink": ("#EC4899", "Rose"),
            "orange": ("#F97316", "Orange"),
            "red": ("#EF4444", "Crimson"),
            "yellow": ("#F59E0B", "Amber")
        }

        self.swatch_buttons = {}
        cur_theme = getattr(self.main_app, "current_theme", self.selected_theme)
        for key, (hex_val, name) in self.color_swatches.items():
            btn = QPushButton()
            btn.setFixedSize(36, 36)
            btn.setToolTip(name)
            btn.setCursor(Qt.PointingHandCursor)
            is_selected = (key == cur_theme)
            self._style_swatch_button(btn, hex_val, is_selected)
            btn.clicked.connect(lambda _, k=key: self._on_theme_color_changed(k))
            self.swatch_box.addWidget(btn)
            self.swatch_buttons[key] = (btn, hex_val)

        # Custom Accent Color Picker Button
        self.btn_custom_color = QPushButton("+")
        self.btn_custom_color.setFixedSize(36, 36)
        cur_lang = getattr(self.main_app, "current_lang", "English") if self.main_app else "English"
        self.btn_custom_color.setToolTip(get_translation(cur_lang, "custom_color_btn"))
        self.btn_custom_color.setCursor(Qt.PointingHandCursor)
        self._update_custom_swatch_style()
        self.btn_custom_color.clicked.connect(self._open_custom_color_picker)
        self.swatch_box.addWidget(self.btn_custom_color)

        color_layout.addLayout(self.swatch_box)
        self.settings_layout.addWidget(card_color)

        # --- Card 3: Language ---
        card_lang = ModernCard(self)
        lang_layout = QVBoxLayout(card_lang)
        lang_layout.setContentsMargins(16, 14, 16, 14)
        lang_layout.setSpacing(10)

        self.lbl_card_lang = QLabel("Interface Language")
        self.lbl_card_lang.setFont(get_system_font(11, QFont.Weight.Bold))
        lang_layout.addWidget(self.lbl_card_lang)

        self.combo_lang = QComboBox()
        self.combo_lang.addItems(["Polski", "English", "Deutsch", "Español", "Français", "Русский", "Українська", "日本語"])
        self.combo_lang.setCurrentText(cur_lang)
        self.combo_lang.currentTextChanged.connect(self._on_language_changed)
        lang_layout.addWidget(self.combo_lang)
        self.settings_layout.addWidget(card_lang)

        # --- Card 4: Audio Feedback & System Behavior ---
        card_audio = ModernCard(self)
        audio_layout = QVBoxLayout(card_audio)
        audio_layout.setContentsMargins(16, 14, 16, 14)
        audio_layout.setSpacing(10)

        self.lbl_card_behavior = QLabel("Audio & Behavior")
        self.lbl_card_behavior.setFont(get_system_font(11, QFont.Weight.Bold))
        audio_layout.addWidget(self.lbl_card_behavior)

        self.chk_sound = QCheckBox(get_translation(cur_lang, "settings_sound"))
        self.chk_sound.setChecked(self.main_app.settings.get("play_sound", True) if (self.main_app and hasattr(self.main_app, "settings")) else True)
        self.chk_sound.toggled.connect(self._on_sound_toggled)
        audio_layout.addWidget(self.chk_sound)

        self.chk_prevent_sleep = QCheckBox(get_translation(cur_lang, "prevent_sleep_enable"))
        self.chk_prevent_sleep.setChecked(self.main_app.settings.get("prevent_sleep", True) if (self.main_app and hasattr(self.main_app, "settings")) else True)
        self.chk_prevent_sleep.toggled.connect(self._on_prevent_sleep_toggled)
        audio_layout.addWidget(self.chk_prevent_sleep)

        self.settings_layout.addWidget(card_audio)

        # --- Card 5: Hardware Acceleration & GPU Diagnostics ---
        card_hw = ModernCard(self)
        hw_layout = QVBoxLayout(card_hw)
        hw_layout.setContentsMargins(16, 14, 16, 14)
        hw_layout.setSpacing(8)

        lbl_hw_title = QLabel("⚡ Hardware Acceleration & GPU" if cur_lang != "Polski" else "⚡ Akceleracja Sprzętowa & GPU")
        lbl_hw_title.setFont(get_system_font(11, QFont.Weight.Bold))
        hw_layout.addWidget(lbl_hw_title)

        hw_encoders = SystemTelemetry.get_hardware_encoders()
        cpu_name = SystemTelemetry.get_cpu_brand()

        lbl_cpu = QLabel(f"• CPU: {cpu_name}")
        lbl_cpu.setStyleSheet("color: #94A3B8; font-size: 11px;")
        hw_layout.addWidget(lbl_cpu)

        has_gpu = hw_encoders and "None" not in hw_encoders
        if cur_lang == "Polski":
            gpu_text = f"• Aktywne enkodery GPU: {hw_encoders}" if has_gpu else "• Enkodery GPU: Brak (Używanie procesora CPU)"
            zero_rpm_text = "ℹ️ Uwaga: Kodowanie wideo odbywa się w dedykowanym koprocesorze ASIC (NVENC / AMD AMF VCN), pobierając tylko ~10-15W. W nowoczesnych kartach wentylatory pozostają wyłączone (0 RPM) poniżej ~55°C."
        else:
            gpu_text = f"• Active GPU Encoders: {hw_encoders}" if has_gpu else "• GPU Encoders: None (Using CPU software encoding)"
            zero_rpm_text = "ℹ️ Note: GPU video encoding runs on dedicated hardware ASICs (NVENC / AMD AMF VCN), consuming very low power (~10-15W). Modern GPU fans stay stopped (0 RPM) under ~55°C."

        lbl_gpu = QLabel(gpu_text)
        lbl_gpu.setStyleSheet("color: #10B981; font-weight: bold; font-size: 11px;" if has_gpu else "color: #F59E0B; font-size: 11px;")
        hw_layout.addWidget(lbl_gpu)

        scan_threads = ThreadOptimizer.get_optimal_threads("cpu_scan")
        render_hw_threads = ThreadOptimizer.get_optimal_threads("render_hardware")
        if cur_lang == "Polski":
            threads_text = f"• Automatyczne skalowanie: {scan_threads} wątków detekcji | {render_hw_threads} wątków GPU render"
        else:
            threads_text = f"• Auto Thread Scaling: {scan_threads} scan threads | {render_hw_threads} GPU render threads"
        lbl_threads = QLabel(threads_text)
        lbl_threads.setStyleSheet("color: #38BDF8; font-weight: bold; font-size: 11px;")
        hw_layout.addWidget(lbl_threads)

        lbl_zero_rpm = QLabel(zero_rpm_text)
        lbl_zero_rpm.setWordWrap(True)
        lbl_zero_rpm.setStyleSheet("color: #64748B; font-size: 10px; font-style: italic; line-height: 1.3;")
        hw_layout.addWidget(lbl_zero_rpm)

        self.settings_layout.addWidget(card_hw)

        # --- Card 6: Application Version & Release Information ---
        card_ver = ModernCard(self)
        ver_layout = QVBoxLayout(card_ver)
        ver_layout.setContentsMargins(16, 14, 16, 14)
        ver_layout.setSpacing(8)

        lbl_ver_title = QLabel(f"ℹ️ Focus AI Studio {APP_VERSION}")
        lbl_ver_title.setFont(get_system_font(11, QFont.Weight.Bold))
        ver_layout.addWidget(lbl_ver_title)

        ver_desc_text = (
            "Wydanie v2.4.3 • Universal NLE Timeline Suite, EBU R128 Loudness Normalization & Camera Cut Snapping"
            if cur_lang == "Polski" else
            "Release v2.4.3 • Universal NLE Timeline Suite, EBU R128 Loudness Normalization & Camera Cut Snapping"
        )
        lbl_ver_desc = QLabel(ver_desc_text)
        lbl_ver_desc.setStyleSheet("color: #94A3B8; font-size: 11px;")
        ver_layout.addWidget(lbl_ver_desc)

        btn_view_changelog = QPushButton("📜 " + ("Zobacz pełną historię zmian (Changelog)" if cur_lang == "Polski" else "View Full Changelog & Release Notes"))
        btn_view_changelog.setCursor(Qt.PointingHandCursor)
        btn_view_changelog.setStyleSheet("color: #38BDF8; background: rgba(56, 189, 248, 0.08); border: 1px solid rgba(56, 189, 248, 0.25); border-radius: 6px; padding: 6px 12px; font-weight: bold; font-size: 11px;")
        if self.main_app and hasattr(self.main_app, "open_changelog"):
            btn_view_changelog.clicked.connect(lambda: (self.accept(), self.main_app.open_changelog()))
        ver_layout.addWidget(btn_view_changelog)

        self.settings_layout.addWidget(card_ver)

        # Bottom Done Button
        btn_box = QHBoxLayout()
        btn_box.addStretch()
        self.btn_done = QPushButton("Done")
        self.btn_done.setObjectName("PrimaryActionBtn")
        self.btn_done.setMinimumWidth(110)
        self.btn_done.clicked.connect(self.accept)
        btn_box.addWidget(self.btn_done)
        layout.addLayout(btn_box)

    def _style_swatch_button(self, btn: QPushButton, hex_val: str, selected: bool):
        border = "3px solid #FFFFFF" if selected else "1px solid rgba(255,255,255,0.25)"
        btn.setStyleSheet(f"""
            QPushButton {{
                background-color: {hex_val};
                border: {border};
                border-radius: 18px;
            }}
            QPushButton:hover {{
                border: 2px solid #FFFFFF;
            }}
        """)

    def _update_custom_swatch_style(self):
        cur = getattr(self.main_app, "current_theme", self.selected_theme)
        is_custom = cur.startswith("#")
        border = "3px solid #FFFFFF" if is_custom else "1px solid rgba(255,255,255,0.3)"
        bg = cur if is_custom else "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #EC4899, stop:0.5 #8B5CF6, stop:1 #3B82F6)"
        self.btn_custom_color.setStyleSheet(f"""
            QPushButton {{
                background: {bg};
                color: #FFFFFF;
                font-weight: bold;
                font-size: 15px;
                border: {border};
                border-radius: 18px;
            }}
            QPushButton:hover {{
                border: 2px solid #FFFFFF;
            }}
        """)

    def _open_custom_color_picker(self):
        cur_col = getattr(self.main_app, "current_theme", self.selected_theme)
        init_col = QColor(cur_col) if cur_col.startswith("#") else QColor("#8B5CF6")
        cur_lang = getattr(self.main_app, "current_lang", "English") if self.main_app else "English"
        color = QColorDialog.getColor(init_col, self, get_translation(cur_lang, "custom_color_btn"))
        if color.isValid():
            hex_str = color.name()
            self._on_theme_color_changed(hex_str)

    def _on_appearance_changed(self, mode: str):
        if self.main_app:
            self.main_app.settings["appearance_mode"] = mode
            self.main_app._apply_theme(self.main_app.current_theme, mode)
            self.main_app.save_current_settings()

    def _on_theme_color_changed(self, theme_key: str):
        self.selected_theme = theme_key
        if self.main_app:
            self.main_app.current_theme = theme_key
            self.main_app.settings["theme"] = theme_key
            self.main_app._apply_theme(theme_key)
            self.main_app.save_current_settings()
        for k, (btn, hex_v) in self.swatch_buttons.items():
            self._style_swatch_button(btn, hex_v, (k == theme_key))
        self._update_custom_swatch_style()

    def _on_language_changed(self, lang_name: str):
        if self.main_app:
            self.main_app.current_lang = lang_name
            self.main_app.settings["language"] = lang_name
            self.main_app._apply_language(lang_name)
            self.main_app.save_current_settings()
        self.retranslate_dialog()

    def _on_sound_toggled(self, checked: bool):
        if self.main_app:
            self.main_app.settings["play_sound"] = checked
            self.main_app.save_current_settings()

    def _on_prevent_sleep_toggled(self, checked: bool):
        if self.main_app:
            self.main_app.settings["prevent_sleep"] = checked
            self.main_app.prevent_sleep_enabled = checked
            self.main_app.save_current_settings()

    def retranslate_dialog(self):
        lang = getattr(self.main_app, "current_lang", "English") if self.main_app else "English"
        self.setWindowTitle(get_translation(lang, "settings_title"))
        self.lbl_title.setText(get_translation(lang, "settings_title"))
        self.lbl_card_app.setText(get_translation(lang, "settings_appearance"))
        self.lbl_card_color.setText(get_translation(lang, "settings_accent"))
        self.lbl_card_lang.setText(get_translation(lang, "settings_lang"))
        self.chk_sound.setText(get_translation(lang, "settings_sound"))
        if hasattr(self, "chk_prevent_sleep"):
            self.chk_prevent_sleep.setText(get_translation(lang, "prevent_sleep_enable"))
        if hasattr(self, "btn_custom_color"):
            self.btn_custom_color.setToolTip(get_translation(lang, "custom_color_btn"))
        self.btn_done.setText(get_translation(lang, "settings_done"))
        self.btn_dark.setText(f"🌙 {get_translation(lang, 'mode_dark')}")
        self.btn_light.setText(f"☀️ {get_translation(lang, 'mode_light')}")
        self.btn_system.setText(f"🖥️ {get_translation(lang, 'mode_system')}")


class FocusApp(QMainWindow):
    """
    Main Application Window in PySide6 (Qt 6).
    Replaces CustomTkinter with a high-performance, responsive Modern Dark Studio UI.
    """
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Focus - AI Scenepack Generator ({APP_VERSION})")
        self.setWindowIcon(get_application_icon())
        self.resize(1150, 780)
        self.setMinimumSize(950, 650)

        # State and settings
        self.settings = self.load_settings()
        self.current_theme = self.settings.get("theme", "violet")
        self.current_lang = self.settings.get("language", "English")
        self.current_mode = self.settings.get("default_mode", "Real Faces")
        self.prevent_sleep_enabled = bool(self.settings.get("prevent_sleep", True))

        # Selected data
        self.video_path_str = ""
        self.image_path_str = ""
        self.output_path_str = ""
        self.selected_ref_data = None
        self.scanned_intervals: List[Tuple[float, float, float]] = []
        self.review_checkboxes: List[Tuple[Tuple[float, float, float], QCheckBox]] = []

        # Threading workers
        self.queue_proxy = QtQueueProxy()
        self._setup_proxy_connections()
        self.scan_worker: Optional[ScanWorker] = None
        self.render_worker: Optional[RenderWorker] = None
        self.gallery_worker: Optional[GalleryScanWorker] = None
        self.audio_worker: Optional[AudioTrackWorker] = None

        self.batch_queue_files: List[str] = []
        self.current_batch_index: int = -1
        self.is_batch_running: bool = False

        # Setup UI
        self._init_ui()
        self.toast = ToastNotification(self)
        self._apply_theme(self.current_theme)
        self._apply_language(self.current_lang)
        self._setup_logging()

        logging.info("Focus GUI (PySide6 / Qt 6) initialized successfully.")
        self.queue_proxy.put(("log", "Welcome to Focus! AI Scenepack Generator ready."))

    def _tr(self, key: str, default: str = "") -> str:
        """Helper to get translated string with fallback."""
        val = get_translation(self.current_lang, key)
        return val if val != key else (default or key)

    def _acquire_sleep_lock(self, task_name: str = "Focus active task"):
        """Prevents OS sleep/screen off during intensive scanning/rendering tasks."""
        if getattr(self, 'prevent_sleep_enabled', True):
            SleepInhibitor.prevent_sleep()

    def _release_sleep_lock(self):
        """Allows OS sleep once rendering/scanning jobs finish."""
        SleepInhibitor.allow_sleep()

    def load_settings(self) -> dict:
        default_settings = {
            "pad_before": 2.0, "pad_after": 2.0, "max_gap_tolerance": 1.5,
            "min_scene_duration": 1.0, "frame_skip": 15, "vad_enabled": True,
            "vad_buffer": 300, "vad_speaker_enabled": True, "vad_speaker_threshold": 0.68,
            "skip_intro": True, "skip_outro": False, "intro_mode": "Auto Chapters (MKV/MP4)",
            "intro_duration": 90, "export_quality": "Auto (Match Source Bitrate)",
            "video_codec": "Auto (Fastest Hardware H.264)", "container_format": "MP4 (.mp4)",
            "play_sound": True, "appearance_mode": "Dark", "theme": "violet",
            "language": "English", "default_mode": "Real Faces",
            "prevent_sleep": True, "auto_render": False, "export_clips_folder": False,
            "snap_to_shots": True, "audio_normalize": False, "deinterlace": False
        }
        settings_path = Path.home() / ".focus_settings.json"
        if not settings_path.exists():
            settings_path = Path("settings.json")
        if settings_path.exists():
            try:
                with open(settings_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    default_settings.update(loaded)
            except Exception as e:
                logging.warning(f"Failed to load settings from {settings_path}: {e}")
        return default_settings

    def save_current_settings(self, *_):
        try:
            self.settings.update({
                "pad_before": float(self.input_pad_before.text() or 2.0),
                "pad_after": float(self.input_pad_after.text() or 2.0),
                "max_gap_tolerance": float(self.input_max_gap.text() or 1.5),
                "min_scene_duration": float(self.input_min_scene.text() or 1.0),
                "frame_skip": int(self.input_frame_skip.text() or 15),
                "export_quality": self.combo_export_quality.currentText(),
                "video_codec": getattr(self, 'combo_video_codec', None) and self.combo_video_codec.currentText() or "Auto (Fastest Hardware H.264)",
                "container_format": getattr(self, 'combo_container', None) and self.combo_container.currentText() or "MP4 (.mp4)",
                "aspect_ratio": self.combo_aspect.currentText(),
                "vad_enabled": self.chk_vad.isChecked(),
                "vad_buffer": int(self.input_vad_buffer.text() or 300),
                "vad_speaker_enabled": self.chk_speaker.isChecked(),
                "vad_speaker_threshold": float(self.slider_speaker.value()) / 100.0,
                "skip_intro": getattr(self, 'chk_skip_intro', None) and self.chk_skip_intro.isChecked(),
                "skip_outro": getattr(self, 'chk_skip_outro', None) and self.chk_skip_outro.isChecked(),
                "intro_mode": getattr(self, 'combo_intro_mode', None) and self.combo_intro_mode.currentText(),
                "intro_duration": float(getattr(self, 'input_intro_duration', None) and self.input_intro_duration.text() or 90),
                "auto_render": getattr(self, 'chk_auto_render', None) and self.chk_auto_render.isChecked(),
                "export_clips_folder": getattr(self, 'chk_export_clips_folder', None) and self.chk_export_clips_folder.isChecked(),
                "auto_crop_black_bars": getattr(self, 'chk_auto_crop', None) and self.chk_auto_crop.isChecked(),
                "export_timeline_xml": getattr(self, 'chk_export_xml', None) and self.chk_export_xml.isChecked(),
                "snap_to_shots": getattr(self, 'chk_snap_cuts', None) and self.chk_snap_cuts.isChecked(),
                "audio_normalize": getattr(self, 'chk_audio_normalize', None) and self.chk_audio_normalize.isChecked(),
                "deinterlace": getattr(self, 'chk_deinterlace', None) and self.chk_deinterlace.isChecked(),
                "prevent_sleep": getattr(self, 'prevent_sleep_enabled', True),
                "play_sound": self.settings.get("play_sound", True),
                "appearance_mode": self.settings.get("appearance_mode", "Dark"),
                "theme": self.current_theme,
                "language": self.current_lang,
                "default_mode": self.current_mode
            })
            settings_path = Path.home() / ".focus_settings.json"
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=4)
        except Exception as e:
            logging.debug(f"Note: Could not save settings: {e}")

    def open_preferences(self):
        dlg = PreferencesDialog(self)
        dlg.exec()

    def _setup_proxy_connections(self):
        self.queue_proxy.log_signal.connect(self._on_log_msg)
        self.queue_proxy.progress_signal.connect(self._on_progress_update)
        self.queue_proxy.gallery_progress_signal.connect(self._on_gallery_progress)
        self.queue_proxy.gallery_status_signal.connect(self._on_gallery_status)
        self.queue_proxy.gallery_error_signal.connect(self._on_gallery_error)
        self.queue_proxy.gallery_results_signal.connect(self._on_gallery_results)
        self.queue_proxy.gallery_cancelled_signal.connect(self._on_gallery_cancelled)
        self.queue_proxy.show_review_signal.connect(self._on_show_review_checklist)
        self.queue_proxy.render_complete_signal.connect(self._on_render_complete)
        self.queue_proxy.error_signal.connect(self._on_error_msg)
        self.queue_proxy.reset_btn_signal.connect(self._on_reset_buttons)
        self.queue_proxy.audio_tracks_signal.connect(self._on_audio_tracks_loaded)
        self.queue_proxy.master_concat_complete_signal.connect(self._on_master_concat_complete)
        self.queue_proxy.episode_progress_signal.connect(self._on_episode_progress)

    @Slot(list)
    def _on_audio_tracks_loaded(self, tracks):
        self.combo_audio_track.clear()
        for stream_idx, label in tracks:
            self.combo_audio_track.addItem(label, stream_idx)
        self.combo_audio_track.addItem(self._tr("audio_all_tracks", "Keep All Audio Tracks (Multi-Audio)"), -1)
        valid_paths = self.get_input_video_paths()
        if hasattr(self, 'lbl_video_path') and valid_paths:
            if len(valid_paths) == 1:
                self.lbl_video_path.setText(valid_paths[0].name)
            else:
                names = [p.name for p in valid_paths]
                if len(names) <= 2:
                    display_txt = f"🎬 {len(valid_paths)} Videos Selected ({', '.join(names)})"
                else:
                    display_txt = f"🎬 {len(valid_paths)} Videos Selected ({names[0]}, {names[1]}... +{len(names)-2} more)"
                self.lbl_video_path.setText(display_txt)

    def _setup_logging(self):
        handler = QtLogHandler(self.queue_proxy.log_signal)
        handler.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s", "%H:%M:%S"))
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.INFO)

    def _init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # --- SIDEBAR NAV ---
        self.sidebar = QFrame()
        self.sidebar.setObjectName("SidebarNav")
        self.sidebar.setFixedWidth(240)
        self.sidebar.setMinimumWidth(240)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(14, 20, 14, 18)
        sidebar_layout.setSpacing(6)

        # Logo & App Title (Clean, professional typography without emojis)
        logo_box = QHBoxLayout()
        logo_box.setSpacing(6)
        self.lbl_logo = QLabel("FOCUS")
        self.lbl_logo.setObjectName("LogoText")
        self.lbl_logo.setFont(get_system_font(20, QFont.Weight.Bold))
        logo_box.addWidget(self.lbl_logo)

        self.lbl_ver_badge = QLabel(APP_VERSION)
        self.lbl_ver_badge.setFont(get_system_font(10, QFont.Weight.Bold))
        self.lbl_ver_badge.setStyleSheet("color: #38BDF8; background-color: rgba(56, 189, 248, 0.12); border-radius: 4px; padding: 2px 6px;")
        logo_box.addWidget(self.lbl_ver_badge)
        logo_box.addStretch()
        sidebar_layout.addLayout(logo_box)
        sidebar_layout.addSpacing(14)

        # Section: Navigation / Workflow
        self.lbl_wf = QLabel(get_translation(self.current_lang, "sec_workflow"))
        self.lbl_wf.setObjectName("SectionHeader")
        sidebar_layout.addWidget(self.lbl_wf)

        self.btn_sidebar_gen = QPushButton(f"🎬 {get_translation(self.current_lang, 'generator_tab')}")
        self.btn_sidebar_gen.setObjectName("SidebarNavBtn")
        self.btn_sidebar_gen.setCheckable(True)
        self.btn_sidebar_gen.setChecked(True)
        self.btn_sidebar_gen.clicked.connect(lambda: self._switch_main_view(0))
        sidebar_layout.addWidget(self.btn_sidebar_gen)

        self.btn_sidebar_gal = QPushButton(f"✨ {get_translation(self.current_lang, 'gallery_tab')}")
        self.btn_sidebar_gal.setObjectName("SidebarNavBtn")
        self.btn_sidebar_gal.setCheckable(True)
        self.btn_sidebar_gal.clicked.connect(lambda: self._switch_main_view(1))
        sidebar_layout.addWidget(self.btn_sidebar_gal)

        sidebar_layout.addSpacing(12)

        # Section: Resources
        self.lbl_res = QLabel(get_translation(self.current_lang, "sec_resources"))
        self.lbl_res.setObjectName("SectionHeader")
        sidebar_layout.addWidget(self.lbl_res)

        self.btn_tutorial = QPushButton(f"📖 {get_translation(self.current_lang, 'how_to_use')}")
        self.btn_tutorial.setObjectName("SidebarBtn")
        self.btn_tutorial.clicked.connect(self.open_tutorial)
        sidebar_layout.addWidget(self.btn_tutorial)

        self.btn_changelog = QPushButton(f"📜 {get_translation(self.current_lang, 'changelog')}")
        self.btn_changelog.setObjectName("SidebarBtn")
        self.btn_changelog.clicked.connect(self.open_changelog)
        sidebar_layout.addWidget(self.btn_changelog)

        sidebar_layout.addStretch()

        # Section: Preferences / Settings Button at Bottom
        self.btn_settings = QPushButton(f"⚙️ {get_translation(self.current_lang, 'settings_btn')}")
        self.btn_settings.setObjectName("SidebarSettingsBtn")
        self.btn_settings.clicked.connect(self.open_preferences)
        sidebar_layout.addWidget(self.btn_settings)

        self.lbl_sidebar_ver = QLabel(f"Focus Studio {APP_VERSION}")
        self.lbl_sidebar_ver.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sidebar_ver.setStyleSheet("color: #64748B; font-size: 11px; margin-top: 6px;")
        sidebar_layout.addWidget(self.lbl_sidebar_ver)

        main_layout.addWidget(self.sidebar)

        # --- MAIN CONTENT AREA ---
        self.content_area = QWidget()
        content_layout = QVBoxLayout(self.content_area)
        content_layout.setContentsMargins(24, 20, 24, 20)
        content_layout.setSpacing(16)
        main_layout.addWidget(self.content_area)

        # Header bar (Dashboard + Single Source Model Switcher)
        header_layout = QHBoxLayout()
        self.lbl_dashboard = QLabel(get_translation(self.current_lang, "dashboard"))
        self.lbl_dashboard.setFont(get_system_font(20, QFont.Weight.Bold))
        header_layout.addWidget(self.lbl_dashboard)
        header_layout.addStretch(1)

        # Mode switcher buttons (Real Faces vs Anime)
        self.btn_mode_real = QPushButton(get_translation(self.current_lang, "real_faces"))
        self.btn_mode_anime = QPushButton(get_translation(self.current_lang, "anime"))
        for b in (self.btn_mode_real, self.btn_mode_anime):
            b.setCheckable(True)
            b.setObjectName("ModeBtn")
            b.setFixedHeight(34)
            b.setMinimumWidth(165)
            b.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        if self.current_mode == "Anime":
            self.btn_mode_anime.setChecked(True)
        else:
            self.btn_mode_real.setChecked(True)
        self.btn_mode_real.clicked.connect(lambda: self._on_mode_switched("Real Faces"))
        self.btn_mode_anime.clicked.connect(lambda: self._on_mode_switched("Anime"))

        mode_box = QHBoxLayout()
        mode_box.setSpacing(8)
        mode_box.addWidget(self.btn_mode_real)
        mode_box.addWidget(self.btn_mode_anime)
        header_layout.addLayout(mode_box)

        content_layout.addLayout(header_layout)

        # Stacked Widget for Generator vs Gallery
        self.stacked_view = QStackedWidget()
        content_layout.addWidget(self.stacked_view)

        # --- VIEW 0: GENERATOR TAB ---
        self.page_generator = QWidget()
        gen_layout = QVBoxLayout(self.page_generator)
        gen_layout.setContentsMargins(0, 0, 0, 0)
        gen_layout.setSpacing(14)
        self.stacked_view.addWidget(self.page_generator)

        # Scrollable container for Generator
        scroll_gen = QScrollArea()
        scroll_gen.setWidgetResizable(True)
        scroll_gen.setFrameShape(QFrame.NoFrame)
        scroll_gen.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        gen_container = QWidget()
        self.gen_content_layout = QVBoxLayout(gen_container)
        self.gen_content_layout.setContentsMargins(0, 0, 8, 0)
        self.gen_content_layout.setSpacing(14)
        scroll_gen.setWidget(gen_container)
        gen_layout.addWidget(scroll_gen)

        # 1. Quick Presets Toolbar & Custom Presets Hub
        self.presets_card = ModernCard(self)
        presets_layout = QHBoxLayout(self.presets_card)
        presets_layout.setContentsMargins(14, 10, 14, 10)
        presets_layout.setSpacing(8)

        self.lbl_presets_head = QLabel("⚡ Quick Presets:")
        self.lbl_presets_head.setFont(get_system_font(11, QFont.Weight.Bold))
        presets_layout.addWidget(self.lbl_presets_head)

        self.btn_autotune = QPushButton(get_translation(self.current_lang, "preset_auto"))
        self.btn_autotune.setObjectName("AccentBtn")
        self.btn_autotune.clicked.connect(self.apply_auto_tune)
        presets_layout.addWidget(self.btn_autotune)

        self.btn_preset_tiktok = QPushButton(get_translation(self.current_lang, "preset_tiktok"))
        self.btn_preset_tiktok.clicked.connect(lambda: self._apply_smart_preset("tiktok"))
        presets_layout.addWidget(self.btn_preset_tiktok)

        self.btn_preset_youtube = QPushButton(get_translation(self.current_lang, "preset_youtube"))
        self.btn_preset_youtube.clicked.connect(lambda: self._apply_smart_preset("youtube"))
        presets_layout.addWidget(self.btn_preset_youtube)

        self.btn_preset_draft = QPushButton(get_translation(self.current_lang, "preset_draft"))
        self.btn_preset_draft.clicked.connect(lambda: self._apply_smart_preset("draft"))
        presets_layout.addWidget(self.btn_preset_draft)

        presets_layout.addSpacing(10)

        self.combo_custom_presets = QComboBox()
        self.combo_custom_presets.setFixedHeight(30)
        self.combo_custom_presets.setMinimumWidth(150)
        self._refresh_custom_presets_combo()
        self.combo_custom_presets.currentIndexChanged.connect(self._on_custom_preset_selected)
        presets_layout.addWidget(self.combo_custom_presets)

        self.btn_save_preset = QPushButton(self._tr("preset_save_btn", "Save Preset..."))
        self.btn_save_preset.setFixedHeight(30)
        self.btn_save_preset.clicked.connect(self._save_custom_preset_dialog)
        presets_layout.addWidget(self.btn_save_preset)

        self.btn_delete_preset = QPushButton(self._tr("preset_delete_btn", "Delete"))
        self.btn_delete_preset.setFixedHeight(30)
        self.btn_delete_preset.clicked.connect(self._delete_custom_preset_dialog)
        presets_layout.addWidget(self.btn_delete_preset)

        presets_layout.addStretch()
        self.gen_content_layout.addWidget(self.presets_card)

        # 2. Unified Media & Reference Hub
        self.files_card = ModernCard(self)
        files_layout = QVBoxLayout(self.files_card)
        files_layout.setContentsMargins(16, 14, 16, 14)
        files_layout.setSpacing(10)

        # Row 1: Video selection + Folder + Clear + Master/Separate output mode
        top_v_row = QHBoxLayout()
        self.btn_select_video = QPushButton(f"📁 {get_translation(self.current_lang, 'sel_video')}")
        self.btn_select_video.setObjectName("AccentBtn")
        self.btn_select_video.clicked.connect(self.select_video)
        top_v_row.addWidget(self.btn_select_video)

        self.btn_select_folder = QPushButton(f"📂 {get_translation(self.current_lang, 'sel_folder')}")
        self.btn_select_folder.clicked.connect(self.add_folder_videos)
        top_v_row.addWidget(self.btn_select_folder)

        self.btn_clear_batch = QPushButton(f"🗑️ {get_translation(self.current_lang, 'clear')}")
        self.btn_clear_batch.clicked.connect(self.clear_batch_queue)
        top_v_row.addWidget(self.btn_clear_batch)

        top_v_row.addSpacing(16)
        self.lbl_batch_mode = QLabel(get_translation(self.current_lang, "output_mode"))
        self.lbl_batch_mode.setFont(get_system_font(10, QFont.Weight.Bold))
        top_v_row.addWidget(self.lbl_batch_mode)

        self.radio_batch_single = QRadioButton(f"📦 {get_translation(self.current_lang, 'master_scenepack')}")
        self.radio_batch_separate = QRadioButton(f"📁 {get_translation(self.current_lang, 'separate_episodes')}")
        self.radio_batch_single.setChecked(True)
        top_v_row.addWidget(self.radio_batch_single)
        top_v_row.addWidget(self.radio_batch_separate)
        top_v_row.addStretch()
        files_layout.addLayout(top_v_row)

        # Row 2: Selected Videos Status Badge
        self.lbl_video_path = QLabel(get_translation(self.current_lang, "no_video"))
        self.lbl_video_path.setObjectName("PathLabel")
        self.lbl_video_path.setMinimumHeight(38)
        files_layout.addWidget(self.lbl_video_path)

        # Row 3: Reference Face & Output Save Location (Clean 2-column)
        ref_out_grid = QGridLayout()
        ref_out_grid.setSpacing(10)

        ref_btn_box = QHBoxLayout()
        ref_btn_box.setContentsMargins(0, 0, 0, 0)
        ref_btn_box.setSpacing(6)

        self.btn_select_image = QPushButton(f"👤 {get_translation(self.current_lang, 'sel_ref')}")
        self.btn_select_image.setFixedHeight(36)
        self.btn_select_image.clicked.connect(self.select_image)

        self.btn_add_image = QPushButton(get_translation(self.current_lang, "add_ref"))
        self.btn_add_image.setFixedHeight(36)
        self.btn_add_image.setToolTip(get_translation(self.current_lang, "tt_add_ref"))
        self.btn_add_image.clicked.connect(self.add_more_images)

        self.btn_clear_image = QPushButton("🗑️")
        self.btn_clear_image.setFixedWidth(36)
        self.btn_clear_image.setFixedHeight(36)
        self.btn_clear_image.setToolTip(get_translation(self.current_lang, "clear_ref"))
        self.btn_clear_image.clicked.connect(self.clear_reference_images)

        ref_btn_box.addWidget(self.btn_select_image)
        ref_btn_box.addWidget(self.btn_add_image)
        ref_btn_box.addWidget(self.btn_clear_image)

        self.lbl_image_path = QLabel(get_translation(self.current_lang, "no_image"))
        self.lbl_image_path.setObjectName("PathLabel")
        self.lbl_image_path.setMinimumHeight(38)
        ref_out_grid.addLayout(ref_btn_box, 0, 0)
        ref_out_grid.addWidget(self.lbl_image_path, 0, 1)

        self.btn_select_output = QPushButton(f"💾 {get_translation(self.current_lang, 'sel_output')}")
        self.btn_select_output.setFixedHeight(36)
        self.btn_select_output.clicked.connect(self.select_output)
        self.lbl_output_path = QLabel(get_translation(self.current_lang, "no_output"))
        self.lbl_output_path.setObjectName("PathLabel")
        self.lbl_output_path.setMinimumHeight(38)
        ref_out_grid.addWidget(self.btn_select_output, 1, 0)
        ref_out_grid.addWidget(self.lbl_output_path, 1, 1)

        ref_out_grid.setColumnStretch(0, 0)
        ref_out_grid.setColumnStretch(1, 1)
        files_layout.addLayout(ref_out_grid)

        # Row 4: Audio Track Selector (with Multi-Audio Stream Preservation)
        box_a = QHBoxLayout()
        self.lbl_audio_track = QLabel(f"🎧 {get_translation(self.current_lang, 'audio_track')}")
        self.combo_audio_track = QComboBox()
        self.combo_audio_track.addItem("Default Audio Stream (Track 1)", 0)
        self.combo_audio_track.addItem(self._tr("audio_all_tracks", "Keep All Audio Tracks (Multi-Audio)"), -1)
        self.combo_audio_track.setFixedHeight(34)
        box_a.addWidget(self.lbl_audio_track)
        box_a.addWidget(self.combo_audio_track, 1)
        files_layout.addLayout(box_a)

        self.gen_content_layout.addWidget(self.files_card)

        # 3. Tuning & Speech Protection Card (Overhauled Thematic Sections & Clean Unit Badges)
        self.settings_card = ModernCard(self)
        set_layout = QVBoxLayout(self.settings_card)
        set_layout.setContentsMargins(18, 16, 18, 16)
        set_layout.setSpacing(14)

        self.lbl_settings_head = QLabel(f"⚙️ {get_translation(self.current_lang, 'sec_tuning')}")
        self.lbl_settings_head.setFont(get_system_font(12, QFont.Weight.Bold))
        set_layout.addWidget(self.lbl_settings_head)

        # Section A: Timing & Scene Padding (Clean 4-column with 's' unit labels)
        timing_group = QWidget()
        timing_layout = QVBoxLayout(timing_group)
        timing_layout.setContentsMargins(0, 0, 0, 0)
        timing_layout.setSpacing(6)

        lbl_timing_sub = QLabel("⏱️ Timing & Scene Margins")
        lbl_timing_sub.setFont(get_system_font(10, QFont.Weight.Bold))
        lbl_timing_sub.setObjectName("SubText")
        timing_layout.addWidget(lbl_timing_sub)

        timing_row = QHBoxLayout()
        timing_row.setSpacing(14)

        # Pad Before
        box_pb = QHBoxLayout()
        box_pb.setSpacing(6)
        self.lbl_pad_before = QLabel(get_translation(self.current_lang, "pad_before"))
        self.input_pad_before = QLineEdit(str(self.settings.get("pad_before", 2.0)))
        self.input_pad_before.setFixedWidth(54)
        self.input_pad_before.setFixedHeight(30)
        self.input_pad_before.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_unit_pb = QLabel("s")
        lbl_unit_pb.setObjectName("SubText")
        box_pb.addWidget(self.lbl_pad_before)
        box_pb.addWidget(self.input_pad_before)
        box_pb.addWidget(lbl_unit_pb)
        timing_row.addLayout(box_pb)

        # Pad After
        box_pa = QHBoxLayout()
        box_pa.setSpacing(6)
        self.lbl_pad_after = QLabel(get_translation(self.current_lang, "pad_after"))
        self.input_pad_after = QLineEdit(str(self.settings.get("pad_after", 2.0)))
        self.input_pad_after.setFixedWidth(54)
        self.input_pad_after.setFixedHeight(30)
        self.input_pad_after.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_unit_pa = QLabel("s")
        lbl_unit_pa.setObjectName("SubText")
        box_pa.addWidget(self.lbl_pad_after)
        box_pa.addWidget(self.input_pad_after)
        box_pa.addWidget(lbl_unit_pa)
        timing_row.addLayout(box_pa)

        # Max Gap
        box_mg = QHBoxLayout()
        box_mg.setSpacing(6)
        self.lbl_max_gap = QLabel(get_translation(self.current_lang, "max_gap"))
        self.input_max_gap = QLineEdit(str(self.settings.get("max_gap_tolerance", 1.5)))
        self.input_max_gap.setFixedWidth(54)
        self.input_max_gap.setFixedHeight(30)
        self.input_max_gap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_unit_mg = QLabel("s")
        lbl_unit_mg.setObjectName("SubText")
        box_mg.addWidget(self.lbl_max_gap)
        box_mg.addWidget(self.input_max_gap)
        box_mg.addWidget(lbl_unit_mg)
        timing_row.addLayout(box_mg)

        # Min Scene
        box_ms = QHBoxLayout()
        box_ms.setSpacing(6)
        self.lbl_min_scene = QLabel(get_translation(self.current_lang, "min_scene"))
        self.input_min_scene = QLineEdit(str(self.settings.get("min_scene_duration", 1.0)))
        self.input_min_scene.setFixedWidth(54)
        self.input_min_scene.setFixedHeight(30)
        self.input_min_scene.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_unit_ms = QLabel("s")
        lbl_unit_ms.setObjectName("SubText")
        box_ms.addWidget(self.lbl_min_scene)
        box_ms.addWidget(self.input_min_scene)
        box_ms.addWidget(lbl_unit_ms)
        timing_row.addLayout(box_ms)

        timing_row.addStretch()
        timing_layout.addLayout(timing_row)
        set_layout.addWidget(timing_group)

        # Section B: Scan Speed & Video Framing (Frame Skip, Aspect Ratio, Export Quality)
        detect_group = QWidget()
        detect_layout = QVBoxLayout(detect_group)
        detect_layout.setContentsMargins(0, 0, 0, 0)
        detect_layout.setSpacing(6)

        lbl_detect_sub = QLabel("🎯 Scan Speed & Video Framing")
        lbl_detect_sub.setFont(get_system_font(10, QFont.Weight.Bold))
        lbl_detect_sub.setObjectName("SubText")
        detect_layout.addWidget(lbl_detect_sub)

        detect_row = QHBoxLayout()
        detect_row.setSpacing(16)

        # Frame Skip
        box_fs = QHBoxLayout()
        box_fs.setSpacing(6)
        self.lbl_frame_skip = QLabel(get_translation(self.current_lang, "frame_skip"))
        self.input_frame_skip = QLineEdit(str(self.settings.get("frame_skip", 15)))
        self.input_frame_skip.setFixedWidth(54)
        self.input_frame_skip.setFixedHeight(30)
        self.input_frame_skip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_unit_fs = QLabel("frames")
        lbl_unit_fs.setObjectName("SubText")
        box_fs.addWidget(self.lbl_frame_skip)
        box_fs.addWidget(self.input_frame_skip)
        box_fs.addWidget(lbl_unit_fs)
        detect_row.addLayout(box_fs)

        # Aspect Ratio
        box_ar = QHBoxLayout()
        box_ar.setSpacing(6)
        self.lbl_aspect_title = QLabel(get_translation(self.current_lang, "aspect_label"))
        self.combo_aspect = QComboBox()
        self.combo_aspect.addItems([
            get_translation(self.current_lang, "aspect_16_9"),
            get_translation(self.current_lang, "aspect_9_16_vert"),
            get_translation(self.current_lang, "aspect_9_16_blur")
        ])
        self.combo_aspect.setFixedHeight(30)
        box_ar.addWidget(self.lbl_aspect_title)
        box_ar.addWidget(self.combo_aspect)
        detect_row.addLayout(box_ar)

        # Export Quality
        box_eq = QHBoxLayout()
        box_eq.setSpacing(6)
        self.lbl_quality_title = QLabel(get_translation(self.current_lang, "export_quality"))
        self.combo_export_quality = QComboBox()
        self.combo_export_quality.addItems([
            "Auto (Match Source Bitrate)",
            "Maximum (Master / CRF 14 / 35 Mbps)",
            "High (Crystal Clear / CRF 16 / 20 Mbps)",
            "Medium (Standard / CRF 20 / 10 Mbps)",
            "Draft / Fast (CRF 24 / 4 Mbps)"
        ])
        self.combo_export_quality.setFixedHeight(30)
        saved_quality = self.settings.get("export_quality", "Auto (Match Source Bitrate)")
        idx = self.combo_export_quality.findText(saved_quality)
        if idx >= 0:
            self.combo_export_quality.setCurrentIndex(idx)
        else:
            for i in range(self.combo_export_quality.count()):
                if "auto" in saved_quality.lower() and "auto" in self.combo_export_quality.itemText(i).lower():
                    self.combo_export_quality.setCurrentIndex(i)
                    break
                elif "high" in saved_quality.lower() and "high" in self.combo_export_quality.itemText(i).lower():
                    self.combo_export_quality.setCurrentIndex(i)
                    break
                elif "max" in saved_quality.lower() and "max" in self.combo_export_quality.itemText(i).lower():
                    self.combo_export_quality.setCurrentIndex(i)
                    break
                elif "medium" in saved_quality.lower() and "medium" in self.combo_export_quality.itemText(i).lower():
                    self.combo_export_quality.setCurrentIndex(i)
                    break
            else:
                self.combo_export_quality.setCurrentIndex(0)
        self.combo_export_quality.currentTextChanged.connect(self.save_current_settings)
        box_eq.addWidget(self.lbl_quality_title)
        box_eq.addWidget(self.combo_export_quality, 1)
        detect_row.addLayout(box_eq)

        detect_layout.addLayout(detect_row)

        # Codec & Container Row
        codec_row = QHBoxLayout()
        codec_row.setSpacing(16)

        # Video Codec
        box_vc = QHBoxLayout()
        box_vc.setSpacing(6)
        self.lbl_video_codec = QLabel(get_translation(self.current_lang, "video_codec"))
        self.combo_video_codec = QComboBox()
        self.combo_video_codec.addItems([
            "Auto (Fastest Hardware H.264)",
            "H.264 / AVC (Universal Compatibility)",
            "H.265 / HEVC (High Efficiency)",
            "AV1 (Next-Gen Open Standard)",
            "Apple ProRes (Editing Master)"
        ])
        self.combo_video_codec.setFixedHeight(30)
        saved_codec = self.settings.get("video_codec", "Auto (Fastest Hardware H.264)")
        idx_codec = self.combo_video_codec.findText(saved_codec)
        if idx_codec >= 0:
            self.combo_video_codec.setCurrentIndex(idx_codec)
        else:
            for i in range(self.combo_video_codec.count()):
                if saved_codec.lower() in self.combo_video_codec.itemText(i).lower():
                    self.combo_video_codec.setCurrentIndex(i)
                    break
        self.combo_video_codec.currentTextChanged.connect(self._on_video_codec_changed)
        box_vc.addWidget(self.lbl_video_codec)
        box_vc.addWidget(self.combo_video_codec, 1)
        codec_row.addLayout(box_vc)

        # Container Format
        box_cnt = QHBoxLayout()
        box_cnt.setSpacing(6)
        self.lbl_container = QLabel(get_translation(self.current_lang, "container_format"))
        self.combo_container = QComboBox()
        self.combo_container.addItems([
            "MP4 (.mp4)",
            "MKV (.mkv)",
            "MOV (.mov)"
        ])
        self.combo_container.setFixedHeight(30)
        saved_container = self.settings.get("container_format", "MP4 (.mp4)")
        idx_cnt = self.combo_container.findText(saved_container)
        if idx_cnt >= 0:
            self.combo_container.setCurrentIndex(idx_cnt)
        else:
            for i in range(self.combo_container.count()):
                if saved_container.lower() in self.combo_container.itemText(i).lower():
                    self.combo_container.setCurrentIndex(i)
                    break
        self.combo_container.currentTextChanged.connect(self._on_container_format_changed)
        box_cnt.addWidget(self.lbl_container)
        box_cnt.addWidget(self.combo_container, 1)
        codec_row.addLayout(box_cnt)

        detect_layout.addLayout(codec_row)
        set_layout.addWidget(detect_group)

        for edit in (self.input_pad_before, self.input_pad_after, self.input_max_gap, self.input_min_scene, self.input_frame_skip):
            edit.editingFinished.connect(self.save_current_settings)

        # Section C: Audio & Dialogue Protection (VAD & Speaker Verification)
        audio_group = QWidget()
        audio_layout = QVBoxLayout(audio_group)
        audio_layout.setContentsMargins(0, 0, 0, 0)
        audio_layout.setSpacing(6)

        lbl_audio_sub = QLabel("🎙️ Dialogue Protection & Voice Verification")
        lbl_audio_sub.setFont(get_system_font(10, QFont.Weight.Bold))
        lbl_audio_sub.setObjectName("SubText")
        audio_layout.addWidget(lbl_audio_sub)

        vad_row = QHBoxLayout()
        vad_row.setSpacing(14)
        self.chk_vad = QCheckBox(get_translation(self.current_lang, "vad_enable"))
        self.chk_vad.setChecked(self.settings.get("vad_enabled", True))
        self.chk_vad.toggled.connect(self.save_current_settings)
        vad_row.addWidget(self.chk_vad)

        self.lbl_vad_buf = QLabel(get_translation(self.current_lang, "vad_buffer"))
        self.lbl_vad_buf.setFont(get_system_font(10))
        vad_row.addWidget(self.lbl_vad_buf)
        self.input_vad_buffer = QLineEdit(str(self.settings.get("vad_buffer", 300)))
        self.input_vad_buffer.setFixedWidth(54)
        self.input_vad_buffer.setFixedHeight(28)
        self.input_vad_buffer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.input_vad_buffer.editingFinished.connect(self.save_current_settings)
        lbl_unit_buf = QLabel("ms")
        lbl_unit_buf.setObjectName("SubText")
        vad_row.addWidget(self.input_vad_buffer)
        vad_row.addWidget(lbl_unit_buf)

        vad_row.addSpacing(12)
        self.chk_speaker = QCheckBox(get_translation(self.current_lang, "vad_speaker_enable"))
        self.chk_speaker.setChecked(self.settings.get("vad_speaker_enabled", True))
        self.chk_speaker.toggled.connect(self.save_current_settings)
        vad_row.addWidget(self.chk_speaker)

        self.lbl_speaker_thresh = QLabel(get_translation(self.current_lang, "vad_speaker_threshold"))
        self.lbl_speaker_thresh.setFont(get_system_font(10))
        vad_row.addWidget(self.lbl_speaker_thresh)

        init_thresh = min(85, max(30, int(self.settings.get("vad_speaker_threshold", 0.65) * 100)))
        self.slider_speaker = QSlider(Qt.Horizontal)
        self.slider_speaker.setRange(30, 85)
        self.slider_speaker.setValue(init_thresh)
        self.slider_speaker.setFixedWidth(120)
        self.slider_speaker.setToolTip("Target Voice Matching Threshold (0.50: Lenient, 0.65: Balanced, 0.75: Strict)")
        self.lbl_speaker_val = QLabel(f"{init_thresh/100:.2f}")
        self.lbl_speaker_val.setFont(get_system_font(10, QFont.Weight.Bold))
        self.lbl_speaker_val.setFixedWidth(36)
        self.slider_speaker.valueChanged.connect(lambda v: (self.lbl_speaker_val.setText(f"{v/100:.2f}"), self.save_current_settings()))
        vad_row.addWidget(self.slider_speaker)
        vad_row.addWidget(self.lbl_speaker_val)
        vad_row.addStretch()
        audio_layout.addLayout(vad_row)
        set_layout.addWidget(audio_group)

        # Section D: Intro / Outro & Automation
        auto_group = QWidget()
        auto_layout = QVBoxLayout(auto_group)
        auto_layout.setContentsMargins(0, 0, 0, 0)
        auto_layout.setSpacing(6)

        lbl_auto_sub = QLabel("⏭️ Intro / Outro Skipping & Automation")
        lbl_auto_sub.setFont(get_system_font(10, QFont.Weight.Bold))
        lbl_auto_sub.setObjectName("SubText")
        auto_layout.addWidget(lbl_auto_sub)

        intro_box = QHBoxLayout()
        intro_box.setSpacing(12)
        self.chk_skip_intro = QCheckBox(get_translation(self.current_lang, "skip_intro_enable"))
        self.chk_skip_intro.setChecked(self.settings.get("skip_intro", True))
        self.chk_skip_intro.toggled.connect(self.save_current_settings)
        intro_box.addWidget(self.chk_skip_intro)

        self.chk_skip_outro = QCheckBox(get_translation(self.current_lang, "skip_outro_enable"))
        self.chk_skip_outro.setChecked(self.settings.get("skip_outro", False))
        self.chk_skip_outro.toggled.connect(self.save_current_settings)
        intro_box.addWidget(self.chk_skip_outro)

        self.lbl_intro_mode = QLabel(get_translation(self.current_lang, "intro_mode_title"))
        self.lbl_intro_mode.setFont(get_system_font(10))
        intro_box.addWidget(self.lbl_intro_mode)

        self.combo_intro_mode = QComboBox()
        self.combo_intro_mode.addItems([
            "Auto Chapters (MKV/MP4)",
            "First 90s (Standard OP)",
            "Custom Duration"
        ])
        saved_intro_mode = self.settings.get("intro_mode", "Auto Chapters (MKV/MP4)")
        idx = self.combo_intro_mode.findText(saved_intro_mode)
        if idx >= 0:
            self.combo_intro_mode.setCurrentIndex(idx)
        self.combo_intro_mode.currentIndexChanged.connect(self._on_intro_mode_changed)
        intro_box.addWidget(self.combo_intro_mode)

        self.lbl_intro_dur = QLabel(get_translation(self.current_lang, "intro_duration_lbl"))
        self.lbl_intro_dur.setFont(get_system_font(10))
        intro_box.addWidget(self.lbl_intro_dur)
        self.input_intro_duration = QLineEdit(str(self.settings.get("intro_duration", 90)))
        self.input_intro_duration.setFixedWidth(50)
        self.input_intro_duration.setFixedHeight(28)
        self.input_intro_duration.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.input_intro_duration.editingFinished.connect(self.save_current_settings)
        lbl_unit_dur = QLabel("s")
        lbl_unit_dur.setObjectName("SubText")
        intro_box.addWidget(self.input_intro_duration)
        intro_box.addWidget(lbl_unit_dur)

        intro_box.addSpacing(14)
        self.chk_auto_render = QCheckBox(get_translation(self.current_lang, "auto_render_enable"))
        self.chk_auto_render.setChecked(self.settings.get("auto_render", False))
        self.chk_auto_render.toggled.connect(self.save_current_settings)
        intro_box.addWidget(self.chk_auto_render)

        intro_box.addSpacing(14)
        self.chk_export_clips_folder = QCheckBox(get_translation(self.current_lang, "export_clips_folder_enable"))
        self.chk_export_clips_folder.setChecked(self.settings.get("export_clips_folder", False))
        self.chk_export_clips_folder.setToolTip(get_translation(self.current_lang, "tt_export_clips_folder"))
        self.chk_export_clips_folder.toggled.connect(self.save_current_settings)
        intro_box.addWidget(self.chk_export_clips_folder)

        intro_box.addStretch()
        auto_layout.addLayout(intro_box)

        # Row 2: NLE Export & Footage Conditioning Options
        export_opts_box = QHBoxLayout()
        export_opts_box.setSpacing(14)

        self.chk_auto_crop = QCheckBox(get_translation(self.current_lang, "auto_crop_enable"))
        self.chk_auto_crop.setChecked(self.settings.get("auto_crop_black_bars", True))
        self.chk_auto_crop.setToolTip(get_translation(self.current_lang, "tt_auto_crop"))
        self.chk_auto_crop.toggled.connect(self.save_current_settings)
        export_opts_box.addWidget(self.chk_auto_crop)

        self.chk_export_xml = QCheckBox(get_translation(self.current_lang, "export_xml_enable"))
        self.chk_export_xml.setChecked(self.settings.get("export_timeline_xml", True))
        self.chk_export_xml.setToolTip(get_translation(self.current_lang, "tt_export_xml"))
        self.chk_export_xml.toggled.connect(self.save_current_settings)
        export_opts_box.addWidget(self.chk_export_xml)

        self.chk_snap_cuts = QCheckBox(get_translation(self.current_lang, "snap_cuts_enable"))
        self.chk_snap_cuts.setChecked(self.settings.get("snap_to_shots", True))
        self.chk_snap_cuts.setToolTip(get_translation(self.current_lang, "tt_snap_cuts"))
        self.chk_snap_cuts.toggled.connect(self.save_current_settings)
        export_opts_box.addWidget(self.chk_snap_cuts)

        self.chk_audio_normalize = QCheckBox(get_translation(self.current_lang, "audio_normalize_enable"))
        self.chk_audio_normalize.setChecked(self.settings.get("audio_normalize", False))
        self.chk_audio_normalize.setToolTip(get_translation(self.current_lang, "tt_audio_normalize"))
        self.chk_audio_normalize.toggled.connect(self.save_current_settings)
        export_opts_box.addWidget(self.chk_audio_normalize)

        self.chk_deinterlace = QCheckBox(get_translation(self.current_lang, "deinterlace_enable"))
        self.chk_deinterlace.setChecked(self.settings.get("deinterlace", False))
        self.chk_deinterlace.setToolTip(get_translation(self.current_lang, "tt_deinterlace"))
        self.chk_deinterlace.toggled.connect(self.save_current_settings)
        export_opts_box.addWidget(self.chk_deinterlace)

        export_opts_box.addStretch()
        auto_layout.addLayout(export_opts_box)

        # Editor Compatibility Badge Row
        compat_row = QHBoxLayout()
        compat_row.setContentsMargins(0, 8, 0, 0)
        self.lbl_compat_badge = QLabel("✓ CapCut, Premiere & Resolve Suite • CFR Accurate • EBU R128 Loudness • XML & EDL Ready")
        self.lbl_compat_badge.setObjectName("CompatBadge")
        self.lbl_compat_badge.setToolTip("Standards-compliant video and audio pipeline guaranteeing zero audio desync and seamless NLE timeline editing.")
        compat_row.addWidget(self.lbl_compat_badge)
        compat_row.addStretch()
        auto_layout.addLayout(compat_row)
        set_layout.addWidget(auto_group)

        # Sync initial visibility of custom duration
        is_custom = "custom" in self.combo_intro_mode.currentText().lower() or "własny" in self.combo_intro_mode.currentText().lower()
        self.lbl_intro_dur.setVisible(is_custom)
        self.input_intro_duration.setVisible(is_custom)
        lbl_unit_dur.setVisible(is_custom)

        self.gen_content_layout.addWidget(self.settings_card)

        # 4. Action & Multi-Episode Progress Card
        self.action_card = ModernCard(self)
        action_layout = QVBoxLayout(self.action_card)
        action_layout.setContentsMargins(16, 14, 16, 14)
        action_layout.setSpacing(10)

        action_btns_row = QHBoxLayout()
        action_btns_row.setSpacing(10)

        self.btn_generate = QPushButton(get_translation(self.current_lang, "generate"))
        self.btn_generate.setObjectName("PrimaryActionBtn")
        self.btn_generate.setFixedHeight(46)
        self.btn_generate.setFont(get_system_font(13, QFont.Weight.Bold))
        self.btn_generate.clicked.connect(self.start_scan)
        action_btns_row.addWidget(self.btn_generate, 3)

        self.btn_main_load_scan = QPushButton(get_translation(self.current_lang, "load_scan_btn"))
        self.btn_main_load_scan.setFixedHeight(46)
        self.btn_main_load_scan.setFont(get_system_font(11, QFont.Weight.Bold))
        self.btn_main_load_scan.clicked.connect(self.load_scan_from_file)
        action_btns_row.addWidget(self.btn_main_load_scan, 1)

        action_layout.addLayout(action_btns_row)

        # Multi-Episode Badge (Hidden by default, shown during multi-video jobs)
        self.lbl_episode_badge = QLabel("🎬 Episode [1/1]: Ready")
        self.lbl_episode_badge.setObjectName("EpisodeBadge")
        self.lbl_episode_badge.setVisible(False)
        action_layout.addWidget(self.lbl_episode_badge)

        # Current Episode Progress Bar
        self.episode_progress_bar = QProgressBar()
        self.episode_progress_bar.setObjectName("EpisodeProgressBar")
        self.episode_progress_bar.setRange(0, 1000)
        self.episode_progress_bar.setValue(0)
        self.episode_progress_bar.setTextVisible(False)
        self.episode_progress_bar.setFixedHeight(6)
        self.episode_progress_bar.setVisible(False)
        action_layout.addWidget(self.episode_progress_bar)

        prog_box = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        prog_box.addWidget(self.progress_bar, 1)

        self.lbl_eta = QLabel("Ready")
        self.lbl_eta.setObjectName("EtaLabel")
        prog_box.addWidget(self.lbl_eta)
        action_layout.addLayout(prog_box)

        self.gen_content_layout.addWidget(self.action_card)

        # 5. Review Results Card (hidden initially until scan complete)
        self.review_card = ModernCard(self)
        self.review_card.setVisible(False)
        rev_layout = QVBoxLayout(self.review_card)

        rev_head = QHBoxLayout()
        self.lbl_review_title = QLabel("2. Review Detected Clips")
        self.lbl_review_title.setFont(get_system_font(14, QFont.Weight.Bold))
        rev_head.addWidget(self.lbl_review_title)
        rev_head.addStretch()

        self.btn_select_all = QPushButton(f"✅ {get_translation(self.current_lang, 'select_all')}")
        self.btn_select_all.setObjectName("ModeBtn")
        self.btn_select_all.setFixedHeight(28)
        self.btn_select_all.clicked.connect(lambda: self._set_all_review_clips(True))
        rev_head.addWidget(self.btn_select_all)

        self.btn_deselect_all = QPushButton(f"❌ {get_translation(self.current_lang, 'deselect_all')}")
        self.btn_deselect_all.setObjectName("ModeBtn")
        self.btn_deselect_all.setFixedHeight(28)
        self.btn_deselect_all.clicked.connect(lambda: self._set_all_review_clips(False))
        rev_head.addWidget(self.btn_deselect_all)
        rev_layout.addLayout(rev_head)

        self.table_review = QTableWidget(0, 6)
        self.table_review.setHorizontalHeaderLabels(["Include", "Thumbnail", "Start Time", "End Time", "Duration (s)", "Mini-Preview"])
        self.table_review.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_review.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_review.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table_review.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table_review.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table_review.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table_review.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table_review.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table_review.setFixedHeight(220)
        rev_layout.addWidget(self.table_review)

        rev_btns = QHBoxLayout()
        self.btn_load_scan = QPushButton(get_translation(self.current_lang, "load_scan_btn"))
        self.btn_load_scan.clicked.connect(self.load_scan_from_file)
        rev_btns.addWidget(self.btn_load_scan)

        self.btn_play_orig = QPushButton("Play Original Video")
        self.btn_play_orig.clicked.connect(self.play_original)
        rev_btns.addWidget(self.btn_play_orig)

        self.btn_play_res = QPushButton("Play Last Result")
        self.btn_play_res.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.output_path_str)) if self.output_path_str and os.path.exists(self.output_path_str) else None)
        rev_btns.addWidget(self.btn_play_res)

        rev_btns.addStretch()
        self.btn_render = QPushButton("2. Render Selected Clips")
        self.btn_render.setObjectName("PrimaryActionBtn")
        self.btn_render.setFixedHeight(40)
        self.btn_render.clicked.connect(self.start_render)
        rev_btns.addWidget(self.btn_render)
        rev_layout.addLayout(rev_btns)

        self.gen_content_layout.addWidget(self.review_card)

        # 6. Real-time Log Textbox & Diagnostics Bar
        self.log_card = ModernCard(self)
        log_layout = QVBoxLayout(self.log_card)
        
        log_header = QHBoxLayout()
        self.lbl_log_title = QLabel("Processing Logs")
        self.lbl_log_title.setFont(get_system_font(11, QFont.Weight.Bold))
        log_header.addWidget(self.lbl_log_title)
        log_header.addStretch()
        
        self.input_log_filter = QLineEdit()
        self.input_log_filter.setPlaceholderText("Filter logs...")
        self.input_log_filter.setFixedWidth(140)
        log_header.addWidget(self.input_log_filter)
        
        self.btn_copy_diag = QPushButton("Copy Diagnostics")
        self.btn_copy_diag.clicked.connect(self.copy_diagnostics)
        log_header.addWidget(self.btn_copy_diag)
        log_layout.addLayout(log_header)

        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setFixedHeight(140)
        self.txt_log.setObjectName("LogConsole")
        self.txt_log.setFont(QFont("Consolas", 10))
        log_layout.addWidget(self.txt_log)
        self.gen_content_layout.addWidget(self.log_card)

        # --- VIEW 1: BETA / CHARACTER GALLERY TAB ---
        self.page_gallery = QWidget()
        gal_layout = QVBoxLayout(self.page_gallery)
        gal_layout.setContentsMargins(0, 0, 0, 0)
        gal_layout.setSpacing(14)
        self.stacked_view.addWidget(self.page_gallery)

        self.gal_top_card = ModernCard(self)
        gt_layout = QVBoxLayout(self.gal_top_card)
        self.lbl_gal_title = QLabel("Face & Character Detection Gallery")
        self.lbl_gal_title.setFont(get_system_font(16, QFont.Weight.Bold))
        self.lbl_gal_sub = QLabel("Scan your video to automatically discover all unique characters. Click any face card to select it as the Reference Face!")
        self.lbl_gal_sub.setObjectName("SubText")
        gt_layout.addWidget(self.lbl_gal_title)
        gt_layout.addWidget(self.lbl_gal_sub)

        gal_btn_box = QHBoxLayout()
        self.btn_gal_scan = QPushButton("Scan Video for Characters")
        self.btn_gal_scan.setObjectName("PrimaryActionBtn")
        self.btn_gal_scan.setFixedHeight(40)
        self.btn_gal_scan.clicked.connect(self.start_gallery_scan)
        gal_btn_box.addWidget(self.btn_gal_scan)

        self.btn_gal_cancel = QPushButton("Cancel Scan")
        self.btn_gal_cancel.setEnabled(False)
        self.btn_gal_cancel.clicked.connect(self.cancel_gallery_scan)
        gal_btn_box.addWidget(self.btn_gal_cancel)
        gal_btn_box.addStretch()
        gt_layout.addLayout(gal_btn_box)

        gal_prog_box = QHBoxLayout()
        self.gal_progress_bar = QProgressBar()
        self.gal_progress_bar.setRange(0, 1000)
        self.gal_progress_bar.setValue(0)
        self.gal_progress_bar.setTextVisible(False)
        self.gal_progress_bar.setFixedHeight(8)
        gal_prog_box.addWidget(self.gal_progress_bar, 1)

        self.lbl_gal_status = QLabel("Ready to scan characters")
        self.lbl_gal_status.setObjectName("EtaLabel")
        gal_prog_box.addWidget(self.lbl_gal_status)
        gt_layout.addLayout(gal_prog_box)
        gal_layout.addWidget(self.gal_top_card)

        # Gallery Grid Scroll Area
        self.scroll_gal = QScrollArea()
        self.scroll_gal.setWidgetResizable(True)
        self.scroll_gal.setFrameShape(QFrame.NoFrame)
        self.gal_grid_container = QWidget()
        self.gal_grid_layout = QGridLayout(self.gal_grid_container)
        self.gal_grid_layout.setSpacing(16)
        self.gal_grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll_gal.setWidget(self.gal_grid_container)
        gal_layout.addWidget(self.scroll_gal)

    def _apply_theme(self, theme_name: str = None, appearance_mode: str = None):
        if theme_name:
            self.current_theme = theme_name
        if appearance_mode:
            self.settings["appearance_mode"] = appearance_mode

        mode = self.settings.get("appearance_mode", "Dark")
        if mode == "System":
            try:
                import darkdetect
                is_dark = darkdetect.isDark() if hasattr(darkdetect, 'isDark') else True
                if is_dark is None:
                    is_dark = True
            except Exception:
                is_dark = True
        else:
            is_dark = (mode != "Light")

        colors = {
            "violet": ("#8B5CF6", "#A78BFA", "#6D28D9", "#C4B5FD"),
            "blue": ("#2563EB", "#3B82F6", "#1D4ED8", "#93C5FD"),
            "green": ("#059669", "#10B981", "#047857", "#6EE7B7"),
            "indigo": ("#4F46E5", "#6366F1", "#3730A3", "#A5B4FC"),
            "pink": ("#DB2777", "#EC4899", "#9D174D", "#F9A8D4"),
            "orange": ("#EA580C", "#F97316", "#C2410C", "#FDBA74"),
            "red": ("#DC2626", "#EF4444", "#B91C1C", "#FCA5A5"),
            "yellow": ("#D97706", "#F59E0B", "#B45309", "#FCD34D")
        }
        if self.current_theme.startswith("#"):
            qc = QColor(self.current_theme)
            if not qc.isValid():
                qc = QColor("#8B5CF6")
            primary = qc.name()
            hover = qc.lighter(115).name()
            active = qc.darker(120).name()
            light_tint = qc.lighter(140).name()
        else:
            primary, hover, active, light_tint = colors.get(self.current_theme, colors["violet"])

        if is_dark:
            bg_main = "#0B0E14"
            bg_sidebar = "#0E1117"
            border_sidebar = "#1C2029"
            bg_card = "#14171F"
            border_card = "#222733"
            bg_input = "#181C25"
            border_input = "#2D3545"
            text_main = "#F8FAFC"
            text_sub = "#94A3B8"
            text_muted = "#64748B"
            btn_bg = "#1B202B"
            btn_hover = "#252B3A"
            btn_border = "#2E3748"
            btn_pressed = "#131720"
            table_bg = "#14171F"
            table_alt = "#181C25"
            log_bg = "#0B0E14"
            log_text = "#38BDF8"
            dialog_bg = "#11141C"
        else:
            bg_main = "#F1F5F9"
            bg_sidebar = "#FFFFFF"
            border_sidebar = "#E2E8F0"
            bg_card = "#FFFFFF"
            border_card = "#E2E8F0"
            bg_input = "#F8FAFC"
            border_input = "#CBD5E1"
            text_main = "#0F172A"
            text_sub = "#475569"
            text_muted = "#94A3B8"
            btn_bg = "#FFFFFF"
            btn_hover = "#F8FAFC"
            btn_border = "#CBD5E1"
            btn_pressed = "#E2E8F0"
            table_bg = "#FFFFFF"
            table_alt = "#F8FAFC"
            log_bg = "#1E293B"
            log_text = "#38BDF8"
            dialog_bg = "#FFFFFF"

        font_stack = "'.AppleSystemUIFont', 'Helvetica Neue', 'Arial'" if sys.platform == "darwin" else "'Segoe UI', 'Segoe UI Variable', 'Arial'"

        qss = f"""
        QMainWindow, QWidget {{
            background-color: {bg_main};
            color: {text_main};
            font-family: {font_stack};
        }}
        /* Modern Minimalist Scrollbars */
        QScrollBar:vertical {{
            border: none;
            background: transparent;
            width: 8px;
            margin: 0px;
        }}
        QScrollBar::handle:vertical {{
            background: {border_card};
            min-height: 28px;
            border-radius: 4px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {primary};
        }}
        QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical {{
            border: none;
            background: transparent;
            height: 0px;
            width: 0px;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: transparent;
        }}

        QScrollBar:horizontal {{
            border: none;
            background: transparent;
            height: 8px;
            margin: 0px;
        }}
        QScrollBar::handle:horizontal {{
            background: {border_card};
            min-width: 28px;
            border-radius: 4px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {primary};
        }}
        QScrollBar::sub-line:horizontal, QScrollBar::add-line:horizontal {{
            border: none;
            background: transparent;
            height: 0px;
            width: 0px;
        }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
            background: transparent;
        }}

        QFrame#SidebarNav {{
            background-color: {bg_sidebar};
            border-right: 1px solid {border_sidebar};
        }}
        QFrame#ModernCard {{
            background-color: {bg_card};
            border: 1px solid {border_card};
            border-radius: 12px;
        }}
        QDialog, QFrame#PreferencesDialog {{
            background-color: {dialog_bg};
            color: {text_main};
        }}
        QLabel {{
            color: {text_main};
            background: transparent;
        }}
        QLabel#SubText, QLabel#PathLabel, QLabel#EtaLabel {{
            color: {text_sub};
        }}
        QLabel#SectionHeader {{
            color: {text_muted};
            font-size: 11px;
            font-weight: bold;
            letter-spacing: 1px;
        }}
        QLabel#LogoText {{
            color: {primary};
            font-weight: bold;
        }}
        QPushButton {{
            background-color: {btn_bg};
            border: 1px solid {btn_border};
            border-radius: 8px;
            color: {text_main};
            padding: 8px 14px;
            font-size: 13px;
            font-weight: 500;
        }}
        QPushButton:hover {{
            background-color: {btn_hover};
            border-color: {primary};
        }}
        QPushButton:pressed {{
            background-color: {btn_pressed};
        }}
        QPushButton:disabled {{
            background-color: {btn_bg};
            color: {text_muted};
            border-color: {btn_border};
            opacity: 0.6;
        }}
        QPushButton#SidebarBtn, QPushButton#SidebarNavBtn, QPushButton#SidebarSettingsBtn {{
            background: transparent;
            border: 1px solid transparent;
            text-align: left;
            padding: 9px 12px;
            border-radius: 8px;
            color: {text_main};
            font-size: 12px;
            font-weight: 500;
        }}
        QPushButton#SidebarBtn:hover, QPushButton#SidebarNavBtn:hover, QPushButton#SidebarSettingsBtn:hover {{
            background-color: {btn_hover};
            border-color: {border_card};
        }}
        QPushButton#SidebarNavBtn:checked {{
            background-color: {primary};
            color: #FFFFFF;
            border-color: {hover};
            font-weight: bold;
        }}
        QPushButton#PrimaryActionBtn, QPushButton#AccentBtn {{
            background-color: {primary};
            border: 1px solid {hover};
            color: #FFFFFF;
            font-weight: bold;
        }}
        QPushButton#PrimaryActionBtn:hover, QPushButton#AccentBtn:hover {{
            background-color: {hover};
        }}
        QPushButton#ModeBtn {{
            background-color: {btn_bg};
            border: 1px solid {btn_border};
            border-radius: 6px;
            padding: 6px 18px;
            min-width: 155px;
            color: {text_main};
            font-weight: 500;
        }}
        QPushButton#ModeBtn:hover {{
            border-color: {primary};
        }}
        QPushButton#ModeBtn:checked {{
            background-color: {primary};
            border-color: {hover};
            color: #FFFFFF;
            font-weight: bold;
        }}
        QLineEdit, QComboBox {{
            background-color: {bg_input};
            border: 1px solid {border_input};
            border-radius: 6px;
            color: {text_main};
            padding: 6px 10px;
            selection-background-color: {primary};
        }}
        QLineEdit:focus, QComboBox:focus {{
            border-color: {primary};
        }}
        QComboBox::drop-down {{
            border: none;
            padding-right: 6px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {bg_card};
            border: 1px solid {border_card};
            selection-background-color: {primary};
            selection-color: #FFFFFF;
            color: {text_main};
        }}
        QCheckBox {{
            spacing: 8px;
            background: transparent;
            color: {text_main};
        }}
        QCheckBox::indicator {{
            width: 18px;
            height: 18px;
            border-radius: 4px;
            border: 1px solid {border_input};
            background-color: {bg_input};
        }}
        QCheckBox::indicator:checked {{
            background-color: {primary};
            border-color: {hover};
        }}
        QRadioButton {{
            spacing: 8px;
            background: transparent;
            color: {text_main};
            font-size: 12px;
        }}
        QRadioButton::indicator {{
            width: 16px;
            height: 16px;
            border-radius: 8px;
            border: 1px solid {border_input};
            background-color: {bg_input};
        }}
        QRadioButton::indicator:checked {{
            background-color: {primary};
            border-color: {hover};
        }}
        QProgressBar {{
            background-color: {btn_bg};
            border: none;
            border-radius: 4px;
        }}
        QProgressBar::chunk {{
            background-color: {primary};
            border-radius: 4px;
        }}
        QSlider::groove:horizontal {{
            height: 6px;
            background: {btn_bg};
            border-radius: 3px;
        }}
        QSlider::handle:horizontal {{
            background: {primary};
            width: 16px;
            margin: -5px 0;
            border-radius: 8px;
        }}
        QSlider::handle:horizontal:hover {{
            background: {hover};
        }}
        QLabel#EpisodeBadge {{
            background-color: rgba(37, 99, 235, 0.12);
            border: 1px solid {primary};
            border-radius: 6px;
            padding: 6px 12px;
            font-weight: bold;
            color: {primary};
        }}
        QLabel#CompatBadge {{
            background-color: rgba(16, 185, 129, 0.12);
            border: 1px solid #10b981;
            border-radius: 6px;
            padding: 5px 12px;
            font-size: 11px;
            font-weight: bold;
            color: #10b981;
        }}
        QProgressBar#EpisodeProgressBar {{
            background-color: {btn_bg};
            border: none;
            border-radius: 3px;
        }}
        QProgressBar#EpisodeProgressBar::chunk {{
            background-color: {hover};
            border-radius: 3px;
        }}
        QTableWidget {{
            background-color: {table_bg};
            border: 1px solid {border_card};
            border-radius: 8px;
            gridline-color: {border_card};
            color: {text_main};
        }}
        QHeaderView::section {{
            background-color: {bg_input};
            color: {text_sub};
            padding: 6px;
            border: none;
            border-bottom: 1px solid {border_card};
            font-weight: bold;
        }}
        QTextEdit#LogConsole {{
            background-color: {log_bg};
            border: 1px solid {border_sidebar};
            border-radius: 8px;
            color: {log_text};
        }}
        """
        app = QApplication.instance()
        if app:
            app.setStyleSheet(qss)
        self.setStyleSheet(qss)

        path_style = f"background-color: {bg_input}; border: 1px solid {border_input}; border-radius: 8px; padding: 8px 14px; color: {text_main}; font-weight: 500; font-size: 12px;"
        if hasattr(self, "lbl_video_path"):
            self.lbl_video_path.setStyleSheet(path_style)
        if hasattr(self, "lbl_image_path"):
            self.lbl_image_path.setStyleSheet(path_style)
        if hasattr(self, "lbl_output_path"):
            self.lbl_output_path.setStyleSheet(path_style)

        self.save_current_settings()

    def _apply_language(self, lang_name: str):
        self.current_lang = lang_name
        self.lbl_dashboard.setText(get_translation(lang_name, "dashboard"))
        if hasattr(self, "lbl_wf"):
            self.lbl_wf.setText(get_translation(lang_name, "sec_workflow"))
        if hasattr(self, "lbl_res"):
            self.lbl_res.setText(get_translation(lang_name, "sec_resources"))
        if hasattr(self, "btn_sidebar_gen"):
            self.btn_sidebar_gen.setText(f"🎬 {get_translation(lang_name, 'generator_tab')}")
        if hasattr(self, "btn_sidebar_gal"):
            self.btn_sidebar_gal.setText(f"✨ {get_translation(lang_name, 'gallery_tab')}")
        if hasattr(self, "btn_tutorial"):
            self.btn_tutorial.setText(f"📖 {get_translation(lang_name, 'how_to_use')}")
        if hasattr(self, "btn_changelog"):
            self.btn_changelog.setText(f"📜 {get_translation(lang_name, 'changelog')}")
        if hasattr(self, "btn_settings"):
            self.btn_settings.setText(f"⚙️ {get_translation(lang_name, 'settings_btn')}")

        self.btn_mode_real.setText(get_translation(lang_name, "real_faces"))
        self.btn_mode_anime.setText(get_translation(lang_name, "anime"))

        if hasattr(self, "lbl_presets_head"):
            self.lbl_presets_head.setText(f"⚡ {get_translation(lang_name, 'preset_label')}")
        if hasattr(self, "btn_autotune"):
            self.btn_autotune.setText(get_translation(lang_name, "preset_auto"))
        if hasattr(self, "btn_preset_tiktok"):
            self.btn_preset_tiktok.setText(get_translation(lang_name, "preset_tiktok"))
        if hasattr(self, "btn_preset_youtube"):
            self.btn_preset_youtube.setText(get_translation(lang_name, "preset_youtube"))
        if hasattr(self, "btn_preset_draft"):
            self.btn_preset_draft.setText(get_translation(lang_name, "preset_draft"))

        if hasattr(self, "btn_select_video"):
            self.btn_select_video.setText(f"📁 {get_translation(lang_name, 'sel_video')}")
        if hasattr(self, "btn_select_folder"):
            self.btn_select_folder.setText(f"📂 {get_translation(lang_name, 'sel_folder')}")
        if hasattr(self, "btn_clear_batch"):
            self.btn_clear_batch.setText(f"🗑️ {get_translation(lang_name, 'clear')}")
        if hasattr(self, "lbl_batch_mode"):
            self.lbl_batch_mode.setText(get_translation(lang_name, "output_mode"))
        if hasattr(self, "radio_batch_single"):
            self.radio_batch_single.setText(f"📦 {get_translation(lang_name, 'master_scenepack')}")
        if hasattr(self, "radio_batch_separate"):
            self.radio_batch_separate.setText(f"📁 {get_translation(lang_name, 'separate_episodes')}")

        if hasattr(self, "btn_select_image"):
            self.btn_select_image.setText(f"👤 {get_translation(lang_name, 'sel_ref')}")
        if hasattr(self, "btn_add_image"):
            self.btn_add_image.setText(get_translation(lang_name, "add_ref"))
            self.btn_add_image.setToolTip(get_translation(lang_name, "tt_add_ref"))
        if hasattr(self, "btn_clear_image"):
            self.btn_clear_image.setToolTip(get_translation(lang_name, "clear_ref"))
        if hasattr(self, "lbl_image_path"):
            if not self.image_path_str and self.selected_ref_data is None:
                self.lbl_image_path.setText(get_translation(lang_name, "no_image"))
            elif self.image_path_str:
                self.set_reference_images(self.image_path_str.split(";"), show_toast=False)
        if hasattr(self, "btn_select_output"):
            self.btn_select_output.setText(f"💾 {get_translation(lang_name, 'sel_output')}")
        if hasattr(self, "lbl_audio_track"):
            self.lbl_audio_track.setText(f"🎧 {get_translation(lang_name, 'audio_track')}")

        if hasattr(self, "lbl_settings_head"):
            self.lbl_settings_head.setText(f"⚙️ {get_translation(lang_name, 'sec_tuning')}")
        if hasattr(self, "lbl_pad_before"):
            self.lbl_pad_before.setText(get_translation(lang_name, "pad_before"))
        if hasattr(self, "lbl_pad_after"):
            self.lbl_pad_after.setText(get_translation(lang_name, "pad_after"))
        if hasattr(self, "lbl_max_gap"):
            self.lbl_max_gap.setText(get_translation(lang_name, "max_gap"))
        if hasattr(self, "lbl_min_scene"):
            self.lbl_min_scene.setText(get_translation(lang_name, "min_scene"))
        if hasattr(self, "lbl_frame_skip"):
            self.lbl_frame_skip.setText(get_translation(lang_name, "frame_skip"))
        if hasattr(self, "lbl_aspect_title"):
            self.lbl_aspect_title.setText(get_translation(lang_name, "aspect_label"))
        if hasattr(self, "lbl_quality_title"):
            self.lbl_quality_title.setText(get_translation(lang_name, "export_quality"))
        if hasattr(self, "lbl_video_codec"):
            self.lbl_video_codec.setText(get_translation(lang_name, "video_codec"))
        if hasattr(self, "lbl_container"):
            self.lbl_container.setText(get_translation(lang_name, "container_format"))

        if hasattr(self, "chk_vad"):
            self.chk_vad.setText(get_translation(lang_name, "vad_enable"))
        if hasattr(self, "lbl_vad_buf"):
            self.lbl_vad_buf.setText(get_translation(lang_name, "vad_buffer"))
        if hasattr(self, "chk_speaker"):
            self.chk_speaker.setText(get_translation(lang_name, "vad_speaker_enable"))
        if hasattr(self, "lbl_speaker_thresh"):
            self.lbl_speaker_thresh.setText(get_translation(lang_name, "vad_speaker_threshold"))
        if hasattr(self, "chk_skip_intro"):
            self.chk_skip_intro.setText(get_translation(lang_name, "skip_intro_enable"))
        if hasattr(self, "chk_skip_outro"):
            self.chk_skip_outro.setText(get_translation(lang_name, "skip_outro_enable"))
        if hasattr(self, "lbl_intro_mode"):
            self.lbl_intro_mode.setText(get_translation(lang_name, "intro_mode_title"))
        if hasattr(self, "lbl_intro_dur"):
            self.lbl_intro_dur.setText(get_translation(lang_name, "intro_duration_lbl"))

        if hasattr(self, "btn_generate"):
            self.btn_generate.setText(get_translation(lang_name, "generate"))
        if hasattr(self, "btn_main_load_scan"):
            self.btn_main_load_scan.setText(get_translation(lang_name, "load_scan_btn"))
        if hasattr(self, "btn_load_scan"):
            self.btn_load_scan.setText(get_translation(lang_name, "load_scan_btn"))
        if hasattr(self, "lbl_review_title"):
            self.lbl_review_title.setText(get_translation(lang_name, "review_title"))
        if hasattr(self, "btn_save_preset"):
            self.btn_save_preset.setText(get_translation(lang_name, "preset_save_btn"))
        if hasattr(self, "btn_delete_preset"):
            self.btn_delete_preset.setText(get_translation(lang_name, "preset_delete_btn"))
        if hasattr(self, "chk_auto_render"):
            self.chk_auto_render.setText(get_translation(lang_name, "auto_render_enable"))
        if hasattr(self, "chk_export_clips_folder"):
            self.chk_export_clips_folder.setText(get_translation(lang_name, "export_clips_folder_enable"))
            self.chk_export_clips_folder.setToolTip(get_translation(lang_name, "tt_export_clips_folder"))
        if hasattr(self, "chk_auto_crop"):
            self.chk_auto_crop.setText(get_translation(lang_name, "auto_crop_enable"))
            self.chk_auto_crop.setToolTip(get_translation(lang_name, "tt_auto_crop"))
        if hasattr(self, "chk_export_xml"):
            self.chk_export_xml.setText(get_translation(lang_name, "export_xml_enable"))
            self.chk_export_xml.setToolTip(get_translation(lang_name, "tt_export_xml"))
        if hasattr(self, "chk_snap_cuts"):
            self.chk_snap_cuts.setText(get_translation(lang_name, "snap_cuts_enable"))
            self.chk_snap_cuts.setToolTip(get_translation(lang_name, "tt_snap_cuts"))
        if hasattr(self, "chk_audio_normalize"):
            self.chk_audio_normalize.setText(get_translation(lang_name, "audio_normalize_enable"))
            self.chk_audio_normalize.setToolTip(get_translation(lang_name, "tt_audio_normalize"))
        if hasattr(self, "chk_deinterlace"):
            self.chk_deinterlace.setText(get_translation(lang_name, "deinterlace_enable"))
            self.chk_deinterlace.setToolTip(get_translation(lang_name, "tt_deinterlace"))
        if hasattr(self, "btn_select_all"):
            self.btn_select_all.setText(f"✅ {get_translation(lang_name, 'select_all')}")
        if hasattr(self, "btn_deselect_all"):
            self.btn_deselect_all.setText(f"❌ {get_translation(lang_name, 'deselect_all')}")
        if hasattr(self, "btn_render"):
            self.btn_render.setText(get_translation(lang_name, "btn_render"))
        if hasattr(self, "lbl_log_title"):
            self.lbl_log_title.setText(get_translation(lang_name, "logs_title"))

        if hasattr(self, "lbl_gal_title"):
            self.lbl_gal_title.setText(get_translation(lang_name, "gallery_title"))
        if hasattr(self, "lbl_gal_sub"):
            self.lbl_gal_sub.setText(get_translation(lang_name, "gallery_desc"))
        if hasattr(self, "btn_gal_scan"):
            self.btn_gal_scan.setText(get_translation(lang_name, "scan_chars"))
        if hasattr(self, "btn_gal_cancel"):
            self.btn_gal_cancel.setText(get_translation(lang_name, "btn_cancel_gallery"))

        if hasattr(self, "btn_play_orig"):
            self.btn_play_orig.setText(get_translation(lang_name, "play_orig"))
        if hasattr(self, "btn_play_res"):
            self.btn_play_res.setText(get_translation(lang_name, "play_result"))
        if hasattr(self, "table_review"):
            self.table_review.setHorizontalHeaderLabels([
                get_translation(lang_name, "th_include"),
                get_translation(lang_name, "th_thumb"),
                get_translation(lang_name, "th_start"),
                get_translation(lang_name, "th_end"),
                get_translation(lang_name, "th_duration")
            ])

        if hasattr(self, "combo_aspect"):
            self.combo_aspect.blockSignals(True)
            cur_aspect_idx = self.combo_aspect.currentIndex()
            self.combo_aspect.clear()
            self.combo_aspect.addItems([
                get_translation(lang_name, "aspect_16_9"),
                get_translation(lang_name, "aspect_9_16_vert"),
                get_translation(lang_name, "aspect_9_16_blur")
            ])
            if 0 <= cur_aspect_idx < self.combo_aspect.count():
                self.combo_aspect.setCurrentIndex(cur_aspect_idx)
            self.combo_aspect.blockSignals(False)

        self.save_current_settings()

    def change_theme_event(self, new_theme: str):
        self._apply_theme(new_theme)

    def change_language_event(self, new_lang: str):
        self._apply_language(new_lang)

    def _on_intro_mode_changed(self, *_):
        if hasattr(self, "combo_intro_mode") and hasattr(self, "lbl_intro_dur") and hasattr(self, "input_intro_duration"):
            text = self.combo_intro_mode.currentText().lower()
            is_custom = "custom" in text or "własny" in text
            self.lbl_intro_dur.setVisible(is_custom)
            self.input_intro_duration.setVisible(is_custom)
            self.save_current_settings()

    def _on_mode_switched(self, selected_mode: str):
        self.current_mode = selected_mode
        if selected_mode == "Anime":
            self.btn_mode_anime.setChecked(True)
            self.btn_mode_real.setChecked(False)
        else:
            self.btn_mode_real.setChecked(True)
            self.btn_mode_anime.setChecked(False)
        self.save_current_settings()
        self.apply_auto_tune()

    def _switch_main_view(self, index: int):
        self.stacked_view.setCurrentIndex(index)
        if hasattr(self, 'btn_sidebar_gen'):
            self.btn_sidebar_gen.setChecked(index == 0)
        if hasattr(self, 'btn_sidebar_gal'):
            self.btn_sidebar_gal.setChecked(index == 1)

    def open_tutorial(self):
        try:
            dlg = QDialog(self)
            dlg.setWindowTitle(get_translation(self.current_lang, "tutorial_title"))
            dlg.setModal(True)
            dlg.resize(680, 520)
            layout = QVBoxLayout(dlg)
            layout.setContentsMargins(20, 20, 20, 20)
            layout.setSpacing(14)

            title_lbl = QLabel(get_translation(self.current_lang, "tutorial_title"))
            title_lbl.setFont(get_system_font(16, QFont.Weight.Bold))
            layout.addWidget(title_lbl)

            txt = QTextEdit()
            txt.setReadOnly(True)
            txt.setFont(get_system_font(11))
            txt.setPlainText(get_translation(self.current_lang, "tutorial_body"))
            layout.addWidget(txt)

            btn_close = QPushButton("OK")
            btn_close.setObjectName("PrimaryActionBtn")
            btn_close.setMinimumWidth(100)
            btn_close.clicked.connect(dlg.accept)
            layout.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignCenter)

            dlg.exec()
        except Exception as e:
            logging.error(f"Failed to open Tutorial dialog: {e}")
            QMessageBox.information(self, get_translation(self.current_lang, "tutorial_title"), get_translation(self.current_lang, "tutorial_body"))

    def open_changelog(self):
        try:
            dlg = QDialog(self)
            dlg.setWindowTitle(f"{get_translation(self.current_lang, 'changelog_title')} ({APP_VERSION})")
            dlg.setModal(True)
            dlg.resize(750, 550)
            layout = QVBoxLayout(dlg)
            layout.setContentsMargins(20, 20, 20, 20)
            layout.setSpacing(14)

            title_lbl = QLabel(f"Focus - Changelog ({get_translation(self.current_lang, 'changelog_title')})")
            title_lbl.setFont(get_system_font(16, QFont.Weight.Bold))
            layout.addWidget(title_lbl)

            txt = QTextEdit()
            txt.setReadOnly(True)
            txt.setFont(get_system_font(10))
            msg = get_changelog_text(self.current_lang)
            txt.setPlainText(msg)
            layout.addWidget(txt)

            close_label = get_translation(self.current_lang, "changelog_close")
            btn_close = QPushButton(close_label if close_label else "Close")
            btn_close.setObjectName("PrimaryActionBtn")
            btn_close.setMinimumWidth(100)
            btn_close.clicked.connect(dlg.accept)
            layout.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignCenter)

            dlg.exec()
        except Exception as e:
            logging.error(f"Failed to open Changelog dialog: {e}")
            QMessageBox.information(self, "Changelog", get_changelog_text(self.current_lang))


    def get_input_video_paths(self) -> List[Path]:
        return parse_video_paths(self.video_path_str)

    def has_valid_video_input(self) -> bool:
        paths = self.get_input_video_paths()
        return len(paths) > 0 and any(p.is_file() for p in paths)

    def set_selected_video_files(self, paths: List[str]):
        if not paths:
            return
        
        valid_paths = [p for p in paths if p and os.path.isfile(p)]
        if not valid_paths:
            QMessageBox.warning(self, "No Valid Videos", "None of the selected video files exist on disk.")
            return

        valid_paths = sorted(list(dict.fromkeys(valid_paths)), key=natural_sort_key)

        self.batch_queue_files.clear()
        if hasattr(self, 'list_batch_queue'):
            self.list_batch_queue.clear()
        for p in valid_paths:
            self.batch_queue_files.append(p)
            if hasattr(self, 'list_batch_queue'):
                self.list_batch_queue.addItem(Path(p).name)

        if len(valid_paths) == 1:
            self.video_path_str = valid_paths[0]
            self.lbl_video_path.setText(f"🎬 {Path(valid_paths[0]).name}")
            if hasattr(self, 'lbl_batch_status'):
                self.lbl_batch_status.setText("Batch Processing Queue (1 file ready)")
        else:
            self.video_path_str = ";".join(valid_paths)
            names = [Path(p).name for p in valid_paths]
            if len(names) <= 2:
                display_txt = f"🎬 {len(valid_paths)} Videos Selected ({', '.join(names)})"
            else:
                display_txt = f"🎬 {len(valid_paths)} Videos Selected ({names[0]}, {names[1]}... +{len(names)-2} more)"
            self.lbl_video_path.setText(display_txt)
            if hasattr(self, 'lbl_batch_status'):
                self.lbl_batch_status.setText(f"Batch Processing Queue ({len(valid_paths)} file(s) ready in order S01->S02)")

        self.apply_auto_tune()
        
        self.audio_worker = AudioTrackWorker(ScenePackGenerator, valid_paths[0], self.current_mode, self.queue_proxy)
        self.audio_worker.start()

    def select_video(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Select Input Video(s)", "", "Video Files (*.mp4 *.mkv *.mov *.avi *.webm *.flv *.m4v *.ts);;All Files (*.*)")
        if paths:
            self.set_selected_video_files(paths)

    def add_folder_videos(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder Containing Video Files")
        if folder:
            video_exts = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v", ".ts"}
            folder_path = Path(folder)
            found_files = []
            for file_path in folder_path.rglob("*"):
                if file_path.is_file() and file_path.suffix.lower() in video_exts:
                    found_files.append(str(file_path.resolve()))
            
            if found_files:
                found_files = sorted(list(dict.fromkeys(found_files)), key=natural_sort_key)
                self.set_selected_video_files(found_files)
                self.toast.show_toast(f"Added {len(found_files)} video(s) from folder to queue (sorted S01->S02)!", "📁", 4000)
            else:
                QMessageBox.information(self, "No Videos Found", f"No supported video files were found in:\n{folder}")

    def select_image(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            get_translation(self.current_lang, "sel_ref"),
            "",
            "Image Files (*.png *.jpg *.jpeg *.webp *.bmp);;All Files (*.*)"
        )
        if files:
            self.set_reference_images(files)

    def add_more_images(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            get_translation(self.current_lang, "add_ref"),
            "",
            "Image Files (*.png *.jpg *.jpeg *.webp *.bmp);;All Files (*.*)"
        )
        if files:
            existing = [p.strip() for p in self.image_path_str.split(";") if p.strip()] if self.image_path_str else []
            combined = list(dict.fromkeys(existing + files))
            self.set_reference_images(combined)

    def clear_reference_images(self):
        self.image_path_str = ""
        self.selected_ref_data = None
        self.lbl_image_path.setText(get_translation(self.current_lang, "no_image"))
        self.lbl_image_path.setToolTip("")
        self.toast.show_toast("Reference face images cleared.", "🗑️", 2500)

    def set_reference_images(self, paths: List[Union[str, Path]], show_toast: bool = True):
        if not paths:
            self.clear_reference_images()
            return

        cleaned_paths = [str(Path(p).resolve()) for p in paths if p]
        unique_paths = list(dict.fromkeys(cleaned_paths))
        if not unique_paths:
            self.clear_reference_images()
            return

        self.image_path_str = ";".join(unique_paths)
        self.selected_ref_data = None

        if len(unique_paths) == 1:
            p_obj = Path(unique_paths[0])
            self.lbl_image_path.setText(f"👤 {p_obj.name}")
            self.lbl_image_path.setToolTip(str(p_obj))
            if show_toast:
                self.toast.show_toast(f"Reference face: {p_obj.name}", "👤", 3000)
        else:
            count = len(unique_paths)
            tmpl = get_translation(self.current_lang, "ref_faces_selected")
            msg = tmpl.format(count=count) if "{count}" in tmpl else f"{count} Reference Faces Selected"
            self.lbl_image_path.setText(f"👥 {msg}")
            tooltip_lines = [f"{count} Reference Faces:"] + [f"• {Path(p).name} ({p})" for p in unique_paths]
            self.lbl_image_path.setToolTip("\n".join(tooltip_lines))
            if show_toast:
                self.toast.show_toast(f"Loaded {count} reference face photos!", "👥", 3500)

    def _get_selected_video_codec_cli(self) -> str:
        text = self.combo_video_codec.currentText().lower() if hasattr(self, 'combo_video_codec') else "auto"
        if "auto" in text:
            return "auto"
        elif "prores" in text:
            return "prores"
        elif "hevc" in text or "265" in text:
            return "hevc"
        elif "av1" in text:
            return "av1"
        elif "264" in text or "avc" in text:
            return "h264"
        return "auto"

    def _get_selected_container_format_cli(self) -> str:
        text = self.combo_container.currentText().lower() if hasattr(self, 'combo_container') else "mp4"
        if "mkv" in text:
            return "mkv"
        elif "mov" in text:
            return "mov"
        return "mp4"

    def _on_video_codec_changed(self, text: str):
        codec_cli = self._get_selected_video_codec_cli()
        if codec_cli == "prores":
            idx = self.combo_container.findText("MOV (.mov)")
            if idx >= 0 and self.combo_container.currentIndex() != idx:
                self.combo_container.blockSignals(True)
                self.combo_container.setCurrentIndex(idx)
                self.combo_container.blockSignals(False)
                self._update_output_path_extension("mov")
        self.save_current_settings()

    def _on_container_format_changed(self, text: str):
        target_ext = self._get_selected_container_format_cli()
        codec_cli = self._get_selected_video_codec_cli()
        if codec_cli == "prores" and target_ext == "mp4":
            idx = self.combo_container.findText("MOV (.mov)")
            if idx >= 0:
                self.combo_container.blockSignals(True)
                self.combo_container.setCurrentIndex(idx)
                self.combo_container.blockSignals(False)
                target_ext = "mov"
        self._update_output_path_extension(target_ext)
        self.save_current_settings()

    def _update_output_path_extension(self, target_ext: str):
        if self.output_path_str:
            p = Path(self.output_path_str)
            if p.suffix.lower() != f".{target_ext}":
                new_path = str(p.with_suffix(f".{target_ext}"))
                self.output_path_str = new_path
                self.lbl_output_path.setText(Path(new_path).name)

    def select_output(self):
        valid_paths = self.get_input_video_paths()
        v_stem = valid_paths[0].stem if valid_paths else "scenepack"
        first_img = self.image_path_str.split(";")[0].strip() if self.image_path_str else ""
        char_name = Path(first_img).stem if first_img else ""
        suggested_name = generate_scene_standard_filename(v_stem, character_name=char_name)
        target_ext = self._get_selected_container_format_cli()
        suggested_name = str(Path(suggested_name).with_suffix(f".{target_ext}"))
        default_dir = Path(self.output_path_str).parent if self.output_path_str else (valid_paths[0].parent if valid_paths else Path.home() / "Desktop")
        suggested_path = str(default_dir / suggested_name)
        filter_str = f"Video Files (*.{target_ext});;MP4 Video (*.mp4);;QuickTime MOV (*.mov);;Matroska Video (*.mkv);;All Files (*.*)"
        path, _ = QFileDialog.getSaveFileName(self, "Save Output As", suggested_path, filter_str)
        if path:
            if not any(path.lower().endswith(ext) for ext in [".mp4", ".mov", ".mkv"]):
                path += f".{target_ext}"
            self.output_path_str = path
            self.lbl_output_path.setText(Path(path).name)

    def load_scan_from_file(self):
        """Loads a previously saved scan checkpoint JSON file and populates the review table."""
        try:
            start_dir = str(Path.home() / "Library" / "Application Support" / "Focus")
            if not os.path.exists(start_dir):
                start_dir = str(Path.home())
            file_path, _ = QFileDialog.getOpenFileName(
                self,
                "Select Saved Scan JSON / Checkpoint",
                start_dir,
                "JSON Files (*.json);;All Files (*.*)"
            )
            if not file_path:
                return

            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            raw_list = []
            if isinstance(data, list):
                raw_list = data
            elif isinstance(data, dict):
                raw_list = data.get("intervals", [])
                if not self.video_path_str and data.get("video_path"):
                    self.video_path_str = str(data["video_path"])
                    self.lbl_video_path.setText(Path(self.video_path_str).name)

            if not raw_list:
                QMessageBox.warning(self, "Invalid Scan File", "No scene intervals found in the selected JSON file.")
                return

            normalized_intervals = []
            source_videos = set()
            for item in raw_list:
                if isinstance(item, dict):
                    src = item.get("source", self.video_path_str or "")
                    s = float(item.get("start", 0.0))
                    e = float(item.get("end", 0.0))
                    avg = float(item.get("avg_x", 0.5))
                    normalized_intervals.append((src, s, e, avg))
                    if src:
                        source_videos.add(src)
                elif isinstance(item, (list, tuple)):
                    if len(item) >= 4 and isinstance(item[0], str):
                        normalized_intervals.append((str(item[0]), float(item[1]), float(item[2]), float(item[3])))
                        source_videos.add(str(item[0]))
                    elif len(item) >= 3:
                        src = self.video_path_str or ""
                        normalized_intervals.append((src, float(item[0]), float(item[1]), float(item[2])))
                        if src:
                            source_videos.add(src)
                    elif len(item) == 2:
                        src = self.video_path_str or ""
                        normalized_intervals.append((src, float(item[0]), float(item[1]), 0.5))
                        if src:
                            source_videos.add(src)

            if not self.video_path_str and source_videos:
                self.video_path_str = ";".join(sorted(source_videos))
                self.lbl_video_path.setText(f"{len(source_videos)} video(s) linked from scan")

            caps = {}
            thumbnails = []
            try:
                for it in normalized_intervals:
                    v_src = it[0] if it[0] else self.video_path_str
                    if v_src and os.path.exists(v_src):
                        if v_src not in caps:
                            caps[v_src] = cv2.VideoCapture(v_src)
                        cap = caps[v_src]
                        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
                        mid = (it[1] + it[2]) / 2.0
                        cap.set(cv2.CAP_PROP_POS_FRAMES, int(mid * fps))
                        ret, frame = cap.read()
                        if ret and frame is not None:
                            h, w = frame.shape[:2]
                            th_w = 120
                            th_h = max(1, int(h * (th_w / max(1, w))))
                            resized = cv2.resize(frame, (th_w, th_h))
                            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
                            thumbnails.append(Image.fromarray(rgb))
                        else:
                            thumbnails.append(None)
                    else:
                        thumbnails.append(None)
            except Exception as e:
                logging.debug(f"Thumbnail generation for loaded scan: {e}")
                thumbnails = [None] * len(normalized_intervals)
            finally:
                for c in caps.values():
                    c.release()

            self._on_show_review_checklist(normalized_intervals, thumbnails)
            self.toast.show_toast(f"Loaded {len(normalized_intervals)} scene(s) from scan file!", "📁", 3500)
            logging.info(f"Loaded {len(normalized_intervals)} intervals from {file_path}")
        except Exception as e:
            logging.error(f"Failed to load scan file: {e}")
            QMessageBox.critical(self, "Load Scan Error", f"Could not load scan checkpoint:\n{str(e)}")

    def apply_auto_tune(self):
        mode = canonicalize_mode(self.current_mode)
        video_fps = 24.0
        valid_paths = self.get_input_video_paths()
        if valid_paths and valid_paths[0].is_file():
            try:
                cap = cv2.VideoCapture(str(valid_paths[0]))
                try:
                    if cap.isOpened():
                        fps_val = cap.get(cv2.CAP_PROP_FPS)
                        if fps_val > 0:
                            video_fps = fps_val
                finally:
                    cap.release()
            except Exception:
                pass

        if mode == "Anime":
            frame_skip, max_gap, pad_before, pad_after, min_scene = max(6, int(video_fps / 3.0)), 1.8, 0.8, 0.8, 0.8
        else:
            frame_skip, max_gap, pad_before, pad_after, min_scene = max(12, int(video_fps / 2.0)), 1.5, 1.5, 1.5, 1.2

        self.input_pad_before.setText(str(pad_before))
        self.input_pad_after.setText(str(pad_after))
        self.input_max_gap.setText(str(max_gap))
        self.input_min_scene.setText(str(min_scene))
        self.input_frame_skip.setText(str(frame_skip))
        self.save_current_settings()

        msg = f"✨ Auto-Tune applied for '{mode}' mode ({video_fps:.1f} FPS)!"
        logging.info(msg)
        self.lbl_eta.setText(msg)

    def _on_preset_selected(self, preset: str):
        idx = self.combo_presets.currentIndex()
        preset_str = preset.lower()
        if idx == 0 or "auto" in preset_str or "zalecan" in preset_str:
            self.apply_auto_tune()
            return
        elif idx == 1 or "fast" in preset_str or "tiktok" in preset_str or "szybk" in preset_str:
            pad_before, pad_after, max_gap, min_scene, frame_skip = 0.4, 0.4, 0.8, 0.5, 8
        elif idx == 2 or "cinematic" in preset_str or "kinow" in preset_str:
            pad_before, pad_after, max_gap, min_scene, frame_skip = 2.0, 2.0, 2.5, 2.0, 15
        elif idx == 3 or "draft" in preset_str or "szkic" in preset_str or "skan" in preset_str:
            pad_before, pad_after, max_gap, min_scene, frame_skip = 1.0, 1.0, 1.5, 1.0, 24
        else:
            self.apply_auto_tune()
            return

        self.input_pad_before.setText(str(pad_before))
        self.input_pad_after.setText(str(pad_after))
        self.input_max_gap.setText(str(max_gap))
        self.input_min_scene.setText(str(min_scene))
        self.input_frame_skip.setText(str(frame_skip))
        self.save_current_settings()
        self.lbl_eta.setText(f"Applied Preset: {preset}")

    def start_scan(self):
        valid_paths = self.get_input_video_paths()
        if not valid_paths:
            QMessageBox.warning(self, "Missing Files", "Please select valid Input Video(s).")
            return

        if (self.is_batch_running or len(valid_paths) > 1) and not self.output_path_str:
            v_name = valid_paths[0].stem if len(valid_paths) == 1 else "Master_MultiVideo"
            out_dir = Path.home() / "Desktop"
            first_img = self.image_path_str.split(";")[0].strip() if self.image_path_str else ""
            char_name = Path(first_img).stem if first_img else ""
            clean_name = generate_scene_standard_filename(v_name, character_name=char_name)
            self.output_path_str = str(out_dir / clean_name)
            self.lbl_output_path.setText(Path(self.output_path_str).name)

        if not self.has_valid_video_input() or not self.output_path_str:
            QMessageBox.warning(self, "Missing Files", "Please select both valid Input Video(s) and Save Location.")
            return
        if not self.image_path_str and self.selected_ref_data is None:
            QMessageBox.warning(self, "Missing Reference", "Please select a Reference Face Image or choose a character from the Beta Gallery.")
            return

        try:
            pad_before = max(0.0, float(self.input_pad_before.text() or 2.0))
            pad_after = max(0.0, float(self.input_pad_after.text() or 2.0))
            max_gap = max(0.0, float(self.input_max_gap.text() or 1.5))
            min_scene = max(0.0, float(self.input_min_scene.text() or 1.0))
            skip = max(1, int(self.input_frame_skip.text() or 15))
            vad_enabled = self.chk_vad.isChecked()
            vad_buffer = max(50, int(self.input_vad_buffer.text() or 300))
            vad_speaker_enabled = self.chk_speaker.isChecked()
            vad_speaker_threshold = float(self.slider_speaker.value()) / 100.0
            skip_intro = getattr(self, 'chk_skip_intro', None) and self.chk_skip_intro.isChecked()
            skip_outro = getattr(self, 'chk_skip_outro', None) and self.chk_skip_outro.isChecked()
            intro_mode = getattr(self, 'combo_intro_mode', None) and self.combo_intro_mode.currentText()
            intro_duration = float(getattr(self, 'input_intro_duration', None) and self.input_intro_duration.text() or 90.0)
            snap_cuts = getattr(self, 'chk_snap_cuts', None) and self.chk_snap_cuts.isChecked()
            if snap_cuts is None:
                snap_cuts = True
        except ValueError:
            QMessageBox.critical(self, "Invalid Input", "Numeric parameters must be valid numbers.")
            return

        self.btn_generate.setEnabled(False)
        self.btn_generate.setText(self._tr("scanning_analyzing", "Scanning and Analyzing... (Please Wait)"))
        self.progress_bar.setValue(0)
        self.lbl_eta.setText("Initializing scan...")
        self.review_card.setVisible(False)
        self.table_review.setRowCount(0)

        self._acquire_sleep_lock("Scanning and Analyzing Video")

        ref_image_to_pass = self.image_path_str if self.image_path_str else self.selected_ref_data

        self.scan_worker = ScanWorker(
            ScenePackGenerator, self.video_path_str, ref_image_to_pass,
            pad_before, pad_after, max_gap, min_scene, skip,
            vad_enabled, vad_buffer, vad_speaker_enabled, vad_speaker_threshold,
            self.current_mode, self.queue_proxy,
            skip_intro, skip_outro, intro_mode, intro_duration,
            snap_to_shots=snap_cuts,
            tolerance=float(self.settings.get("tolerance", 0.6))
        )
        self.queue_proxy.put(("log", f"[HARDWARE] {ThreadOptimizer.get_hardware_summary()}"))
        self.scan_worker.start()

    def start_render(self):
        if not self.has_valid_video_input():
            QMessageBox.warning(self, "No Input Video", "Please select valid input video file(s) before rendering!")
            return

        selected_intervals = []
        for (interval, chk) in self.review_checkboxes:
            if chk.isChecked():
                selected_intervals.append(interval)

        if not selected_intervals:
            if self.is_batch_running:
                logging.warning(f"Batch item {self.current_batch_index + 1}: No clips selected for render.")
                self.current_batch_index += 1
                QTimer.singleShot(500, self._process_next_batch_item)
                return
            else:
                QMessageBox.warning(self, "No Clips Selected", "Please select at least one clip in the table to render.")
                return

        if not self.output_path_str:
            valid_paths = self.get_input_video_paths()
            v_stem = valid_paths[0].stem if valid_paths else "scenepack"
            first_img = self.image_path_str.split(";")[0].strip() if self.image_path_str else ""
            char_name = Path(first_img).stem if first_img else ""
            default_name = generate_scene_standard_filename(v_stem, character_name=char_name)
            target_ext = self._get_selected_container_format_cli()
            default_name = str(Path(default_name).with_suffix(f".{target_ext}"))
            default_dir = valid_paths[0].parent if valid_paths else Path.home() / "Desktop"
            filter_str = f"Video Files (*.{target_ext});;MP4 Video (*.mp4);;QuickTime MOV (*.mov);;Matroska Video (*.mkv);;All Files (*.*)"
            path, _ = QFileDialog.getSaveFileName(self, "Select Save Location", str(default_dir / default_name), filter_str)
            if path:
                if not any(path.lower().endswith(ext) for ext in [".mp4", ".mov", ".mkv"]):
                    path += f".{target_ext}"
                self.output_path_str = path
                self.lbl_output_path.setText(Path(path).name)
            else:
                QMessageBox.warning(self, "No Save Location", "Please select an output save file location before rendering.")
                return

        self.btn_render.setEnabled(False)
        self.btn_render.setText("Rendering Clips...")
        self.progress_bar.setValue(0)
        self.lbl_eta.setText("Extracting and concatenating clips...")

        idx_aspect = self.combo_aspect.currentIndex()
        if idx_aspect == 1:
            aspect_canonical = "9:16 Vertical (Auto-Track)"
        elif idx_aspect == 2:
            aspect_canonical = "9:16 Blurred Background"
        else:
            aspect_canonical = "16:9 Original"
        
        audio_track_idx = self.combo_audio_track.currentData()
        if audio_track_idx is None:
            audio_track_idx = 0

        self._acquire_sleep_lock("Rendering Video Clips")
        generator_inst = getattr(self.scan_worker, "generator_instance", None) if self.scan_worker else ScenePackGenerator(log_queue=self.queue_proxy, mode=self.current_mode)
        export_quality = self.combo_export_quality.currentText()
        video_codec = self._get_selected_video_codec_cli()
        container_format = self._get_selected_container_format_cli()
        export_clips_folder = self.chk_export_clips_folder.isChecked() if hasattr(self, 'chk_export_clips_folder') else False
        auto_crop_black_bars = self.chk_auto_crop.isChecked() if hasattr(self, 'chk_auto_crop') else True
        export_timeline_xml = self.chk_export_xml.isChecked() if hasattr(self, 'chk_export_xml') else True
        audio_normalize = self.chk_audio_normalize.isChecked() if hasattr(self, 'chk_audio_normalize') else False
        deinterlace = self.chk_deinterlace.isChecked() if hasattr(self, 'chk_deinterlace') else False
        self.render_worker = RenderWorker(
            generator_inst, self.video_path_str, selected_intervals,
            self.output_path_str, aspect_canonical, self.queue_proxy,
            audio_track_index=audio_track_idx,
            export_quality=export_quality,
            video_codec=video_codec,
            container_format=container_format,
            export_clips_folder=export_clips_folder,
            auto_crop_black_bars=auto_crop_black_bars,
            export_timeline_xml=export_timeline_xml,
            audio_normalize=audio_normalize,
            deinterlace=deinterlace
        )
        self.queue_proxy.put(("log", f"[HARDWARE] {ThreadOptimizer.get_hardware_summary()}"))
        self.render_worker.start()

    def start_gallery_scan(self):
        valid_paths = self.get_input_video_paths()
        if not valid_paths or not valid_paths[0].is_file():
            QMessageBox.warning(self, "No Input Video", "Please select a valid input video file in the Generator tab first!")
            return

        self.btn_gal_scan.setEnabled(False)
        self.btn_gal_cancel.setEnabled(True)
        self.gal_progress_bar.setValue(0)
        self.lbl_gal_status.setText("Initializing background character pre-scan...")

        self._acquire_sleep_lock("Scanning Video Characters")
        self.gallery_worker = GalleryScanWorker(sg_engine, self.video_path_str, self.current_mode, self.queue_proxy)
        self.queue_proxy.put(("log", f"[HARDWARE] {ThreadOptimizer.get_hardware_summary()}"))
        self.gallery_worker.start()

    def cancel_gallery_scan(self):
        if self.gallery_worker:
            self.gallery_worker.cancel()
        self._release_sleep_lock()
        self.lbl_gal_status.setText("Cancelling scan...")
        self.btn_gal_cancel.setEnabled(False)

    def play_original(self):
        valid_paths = self.get_input_video_paths()
        if valid_paths and valid_paths[0].is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(valid_paths[0])))

    # --- SIGNAL SLOTS ---
    @Slot(str)
    def _on_log_msg(self, msg: str):
        self.txt_log.append(msg)
        # Auto scroll to bottom
        scrollbar = self.txt_log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    @Slot(float, str)
    def _on_progress_update(self, val: float, status: str):
        target = int(val * 1000)
        self._animate_progress(self.progress_bar, target)
        self.lbl_eta.setText(status)

    @Slot(int, int, str, float, float)
    def _on_episode_progress(self, cur_ep: int, tot_eps: int, ep_name: str, ep_prog: float, tot_prog: float):
        if hasattr(self, 'lbl_episode_badge'):
            self.lbl_episode_badge.setVisible(True)
            self.lbl_episode_badge.setText(f"🎬 Episode [{cur_ep}/{tot_eps}]: {ep_name} ({int(ep_prog*100)}%)")
        if hasattr(self, 'episode_progress_bar'):
            self.episode_progress_bar.setVisible(True)
            self._animate_progress(self.episode_progress_bar, int(ep_prog * 1000))
        target_tot = int(tot_prog * 1000)
        self._animate_progress(self.progress_bar, target_tot)

    @Slot(float, str)
    def _on_gallery_progress(self, val: float, status: str):
        target = int(val * 1000)
        self._animate_progress(self.gal_progress_bar, target)
        self.lbl_gal_status.setText(status)

    def _animate_progress(self, bar: QProgressBar, target_val: int):
        cur = bar.value()
        if abs(cur - target_val) < 3:
            bar.setValue(target_val)
            return
        anim = QPropertyAnimation(bar, b"value", self)
        anim.setDuration(220)
        anim.setStartValue(cur)
        anim.setEndValue(target_val)
        anim.setEasingCurve(QEasingCurve.OutQuad)
        anim.start()

    def _refresh_custom_presets_combo(self):
        if not hasattr(self, 'combo_custom_presets'):
            return
        self.combo_custom_presets.blockSignals(True)
        self.combo_custom_presets.clear()
        self.combo_custom_presets.addItem(f"⚡ {self._tr('preset_label', 'Presets...')}", None)
        self.combo_custom_presets.addItem("📱 TikTok / Shorts (9:16)", "builtin:tiktok")
        self.combo_custom_presets.addItem("🎬 YouTube (16:9)", "builtin:youtube")
        self.combo_custom_presets.addItem("⚡ Draft / Fast (30 fps skip)", "builtin:draft")

        custom_presets = PresetManager.load_presets()
        for name in sorted(custom_presets.keys()):
            self.combo_custom_presets.addItem(f"👤 {name}", f"custom:{name}")
        self.combo_custom_presets.setCurrentIndex(0)
        self.combo_custom_presets.blockSignals(False)

    def _on_custom_preset_selected(self, index: int):
        if not hasattr(self, 'combo_custom_presets') or index <= 0:
            return
        data = self.combo_custom_presets.currentData()
        if not data:
            return
        if str(data).startswith("builtin:"):
            ptype = str(data).split(":", 1)[1]
            self._apply_smart_preset(ptype)
        elif str(data).startswith("custom:"):
            pname = str(data).split(":", 1)[1]
            presets = PresetManager.load_presets()
            pdata = presets.get(pname)
            if pdata:
                if "pad_before" in pdata: self.input_pad_before.setText(str(pdata["pad_before"]))
                if "pad_after" in pdata: self.input_pad_after.setText(str(pdata["pad_after"]))
                if "max_gap" in pdata: self.input_max_gap.setText(str(pdata["max_gap"]))
                if "min_scene" in pdata: self.input_min_scene.setText(str(pdata["min_scene"]))
                if "frame_skip" in pdata: self.input_frame_skip.setText(str(pdata["frame_skip"]))
                if "aspect" in pdata and hasattr(self, 'combo_aspect'):
                    idx = self.combo_aspect.findText(pdata["aspect"])
                    if idx >= 0: self.combo_aspect.setCurrentIndex(idx)
                if "quality" in pdata and hasattr(self, 'combo_export_quality'):
                    idx = self.combo_export_quality.findText(pdata["quality"])
                    if idx >= 0: self.combo_export_quality.setCurrentIndex(idx)
                if "vad_enabled" in pdata and hasattr(self, 'chk_vad'):
                    self.chk_vad.setChecked(bool(pdata["vad_enabled"]))
                if "vad_buffer" in pdata and hasattr(self, 'input_vad_buffer'):
                    self.input_vad_buffer.setText(str(pdata["vad_buffer"]))
                if "vad_speaker" in pdata and hasattr(self, 'chk_speaker'):
                    self.chk_speaker.setChecked(bool(pdata["vad_speaker"]))
                if "vad_threshold" in pdata and hasattr(self, 'slider_speaker'):
                    self.slider_speaker.setValue(int(pdata["vad_threshold"]))
                if "skip_intro" in pdata and hasattr(self, 'chk_skip_intro'):
                    self.chk_skip_intro.setChecked(bool(pdata["skip_intro"]))
                if "skip_outro" in pdata and hasattr(self, 'chk_skip_outro'):
                    self.chk_skip_outro.setChecked(bool(pdata["skip_outro"]))
                if "intro_mode" in pdata and hasattr(self, 'combo_intro_mode'):
                    idx = self.combo_intro_mode.findText(pdata["intro_mode"])
                    if idx >= 0: self.combo_intro_mode.setCurrentIndex(idx)
                if "intro_dur" in pdata and hasattr(self, 'input_intro_duration'):
                    self.input_intro_duration.setText(str(pdata["intro_dur"]))
                if "video_codec" in pdata and hasattr(self, 'combo_video_codec'):
                    idx = self.combo_video_codec.findText(pdata["video_codec"])
                    if idx >= 0: self.combo_video_codec.setCurrentIndex(idx)
                if "container_format" in pdata and hasattr(self, 'combo_container'):
                    idx = self.combo_container.findText(pdata["container_format"])
                    if idx >= 0: self.combo_container.setCurrentIndex(idx)
                if "auto_render" in pdata and hasattr(self, 'chk_auto_render'):
                    self.chk_auto_render.setChecked(bool(pdata["auto_render"]))
                self.save_current_settings()
                self.toast.show_toast(f"Applied Preset: 👤 {pname}", "👤")

    def _save_custom_preset_dialog(self):
        name, ok = QInputDialog.getText(
            self,
            self._tr("preset_save_btn", "Save Preset..."),
            self._tr("preset_name_prompt", "Enter a name for this custom preset:")
        )
        if ok and name and name.strip():
            clean_name = name.strip()
            preset_data = {
                "pad_before": self.input_pad_before.text(),
                "pad_after": self.input_pad_after.text(),
                "max_gap": self.input_max_gap.text(),
                "min_scene": self.input_min_scene.text(),
                "frame_skip": self.input_frame_skip.text(),
                "aspect": self.combo_aspect.currentText(),
                "quality": self.combo_export_quality.currentText(),
                "video_codec": self.combo_video_codec.currentText() if hasattr(self, 'combo_video_codec') else "Auto (Fastest Hardware H.264)",
                "container_format": self.combo_container.currentText() if hasattr(self, 'combo_container') else "MP4 (.mp4)",
                "vad_enabled": self.chk_vad.isChecked(),
                "vad_buffer": self.input_vad_buffer.text(),
                "vad_speaker": self.chk_speaker.isChecked(),
                "vad_threshold": self.slider_speaker.value(),
                "skip_intro": self.chk_skip_intro.isChecked(),
                "skip_outro": self.chk_skip_outro.isChecked(),
                "intro_mode": self.combo_intro_mode.currentText(),
                "intro_dur": self.input_intro_duration.text(),
                "auto_render": self.chk_auto_render.isChecked() if hasattr(self, 'chk_auto_render') else False,
            }
            if PresetManager.save_preset(clean_name, preset_data):
                self._refresh_custom_presets_combo()
                idx = self.combo_custom_presets.findData(f"custom:{clean_name}")
                if idx >= 0:
                    self.combo_custom_presets.setCurrentIndex(idx)
                self.toast.show_toast(f"Preset '{clean_name}' saved!", "💾")

    def _delete_custom_preset_dialog(self):
        data = self.combo_custom_presets.currentData()
        if not data or not str(data).startswith("custom:"):
            QMessageBox.information(self, "Preset", "Please select a custom user preset to delete.")
            return
        pname = str(data).split(":", 1)[1]
        confirm = QMessageBox.question(
            self, "Delete Preset",
            f"Are you sure you want to delete preset '{pname}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if confirm == QMessageBox.StandardButton.Yes:
            PresetManager.delete_preset(pname)
            self._refresh_custom_presets_combo()
            self.toast.show_toast(f"Preset '{pname}' deleted.", "🗑️")

    def _set_all_review_clips(self, checked: bool):
        for _, chk in self.review_checkboxes:
            chk.setChecked(checked)

    def _apply_smart_preset(self, preset_type: str):
        if preset_type == "tiktok":
            self.combo_aspect.setCurrentText("9:16 Vertical")
            self.input_pad_before.setText("1.5")
            self.input_pad_after.setText("1.5")
            self.input_min_scene.setText("1.0")
            self.input_frame_skip.setText("12")
            self.toast.show_toast("Applied Preset: 📱 TikTok / Shorts (9:16 Vertical)", "📱")
        elif preset_type == "youtube":
            self.combo_aspect.setCurrentText("16:9 Original")
            self.input_pad_before.setText("2.0")
            self.input_pad_after.setText("2.0")
            self.input_min_scene.setText("1.5")
            self.input_frame_skip.setText("15")
            self.toast.show_toast("Applied Preset: 🎬 YouTube Scenepack (16:9)", "🎬")
        elif preset_type == "draft":
            self.combo_aspect.setCurrentText("16:9 Original")
            self.input_pad_before.setText("1.0")
            self.input_pad_after.setText("1.0")
            self.input_min_scene.setText("0.8")
            self.input_frame_skip.setText("30")
            self.toast.show_toast("Applied Preset: ⚡ Ultra-Fast Draft Scan", "⚡")
        self.save_current_settings()

    def add_batch_videos(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select Multiple Video Files for Batch Queue", "",
            "Video Files (*.mp4 *.mkv *.mov *.avi *.webm *.flv *.m4v *.ts);;All Files (*.*)"
        )
        if paths:
            self.set_selected_video_files(paths)

    def clear_batch_queue(self):
        self.batch_queue_files.clear()
        if hasattr(self, 'list_batch_queue'):
            self.list_batch_queue.clear()
        self.video_path_str = ""
        self.lbl_video_path.setText("No video selected")
        if hasattr(self, 'lbl_batch_status'):
            self.lbl_batch_status.setText("Batch Queue: Empty")
        if hasattr(self, 'lbl_episode_badge'):
            self.lbl_episode_badge.setVisible(False)
        if hasattr(self, 'episode_progress_bar'):
            self.episode_progress_bar.setVisible(False)
        self.combo_audio_track.clear()
        self.combo_audio_track.addItem("Default Audio Stream (Track 1)", 0)
        self.toast.show_toast("Video selection cleared", "🗑️")

    def start_batch_processing(self):
        if not self.batch_queue_files:
            QMessageBox.information(self, "Batch Queue Empty", "Please add video files to the batch queue first.")
            return
        if not hasattr(self, 'image_path_str') or (not self.image_path_str and self.selected_ref_data is None):
            QMessageBox.warning(self, "Missing Reference Face", "Please select a reference face image before processing the batch queue.")
            return
        
        if self.radio_batch_single.isChecked():
            self.video_path_str = ";".join(self.batch_queue_files)
            self.start_scan()
            return

        self.btn_generate.setEnabled(False)
        self.is_batch_running = True
        self.batch_rendered_outputs = []
        self.current_batch_index = 0
        self._process_next_batch_item()

    def _process_next_batch_item(self):
        if not self.is_batch_running:
            self.btn_generate.setEnabled(True)
            return

        if self.current_batch_index < len(self.batch_queue_files):
            v_path = self.batch_queue_files[self.current_batch_index]
            self.video_path_str = v_path
            self.lbl_video_path.setText(Path(v_path).name)
            self.lbl_batch_status.setText(f"Processing Batch Item {self.current_batch_index + 1} of {len(self.batch_queue_files)}: {Path(v_path).name}")
            self.toast.show_toast(f"Batch [{self.current_batch_index + 1}/{len(self.batch_queue_files)}]: Scanning {Path(v_path).name}")
            
            # Reset audio tracks for current batch file
            self.combo_audio_track.clear()
            self.combo_audio_track.addItem("Default Audio Stream (Track 1)", 0)

            self.start_scan()
        else:
            self.is_batch_running = False
            self.btn_generate.setEnabled(True)

            valid_rendered = [p for p in self.batch_rendered_outputs if os.path.exists(p)]
            
            if self.radio_batch_single.isChecked():
                if len(valid_rendered) > 1:
                    self._concatenate_master_scenepack()
                elif len(valid_rendered) == 1:
                    out_dir = Path(self.output_path_str).parent if self.output_path_str else Path.home() / "Desktop"
                    master_out = out_dir / "Master_Consolidated_Scenepack.mp4"
                    try:
                        shutil.copy2(valid_rendered[0], master_out)
                        self.lbl_batch_status.setText(f"Master Scenepack Created: {master_out.name}")
                        self.toast.show_toast("Batch Processing Complete!", "Success", 4000)
                    except Exception as e:
                        logging.error(f"Copying single master scenepack failed: {e}")
                        self.lbl_batch_status.setText("Batch Processing Complete!")
                else:
                    self.lbl_batch_status.setText("Batch Processing Complete (No clips rendered).")
                    self.toast.show_toast("Batch ended with 0 clips rendered.", "Warning", 4000)
            else:
                self.lbl_batch_status.setText("Batch Processing Complete!")
                self.toast.show_toast(f"Batch complete: Rendered {len(valid_rendered)} file(s).", "Success", 4000)

    def _concatenate_master_scenepack(self):
        try:
            out_dir = Path(self.output_path_str).parent if self.output_path_str else Path.home() / "Desktop"
            master_out = out_dir / "Master_Consolidated_Scenepack.mp4"
            valid_paths = [Path(p) for p in self.batch_rendered_outputs if os.path.exists(p)]
            if valid_paths:
                self.lbl_batch_status.setText("Creating Master Scenepack in background...")
                self.master_concat_worker = MasterConcatWorker(sg_engine, valid_paths, master_out, self.queue_proxy)
                self.master_concat_worker.start()
            else:
                self.btn_generate.setEnabled(True)
                QMessageBox.warning(self, "Master Scenepack Error", "No valid rendered outputs found to concatenate. Make sure you have successfully rendered clips first.")
        except Exception as e:
            self.btn_generate.setEnabled(True)
            logging.error(f"Master concatenation failed: {e}")

    @Slot(str)
    def _on_master_concat_complete(self, master_out: str):
        self.btn_generate.setEnabled(True)
        if master_out:
            master_out_path = Path(master_out)
            self.lbl_batch_status.setText(f"Master Scenepack Created: {master_out_path.name}")
            self.toast.show_toast(f"Master Scenepack Created: {master_out_path.name}", duration_ms=4000)
            QMessageBox.information(self, "Master Scenepack Complete", f"Consolidated Master Scenepack saved to:\n{master_out_path}")
        else:
            self.lbl_batch_status.setText("Master Scenepack Creation Failed.")

    @Slot(str)
    def _on_gallery_status(self, status: str):
        self.lbl_gal_status.setText(status)

    @Slot(str)
    def _on_gallery_error(self, err: str):
        self._release_sleep_lock()
        self.lbl_gal_status.setText(f"Error: {err}")
        self.btn_gal_scan.setEnabled(True)
        self.btn_gal_cancel.setEnabled(False)
        QMessageBox.critical(self, "Gallery Error", err)

    @Slot(list)
    def _on_gallery_results(self, clusters: list):
        self._release_sleep_lock()
        self._populate_gallery_grid(clusters)
        self.btn_gal_scan.setEnabled(True)
        self.btn_gal_cancel.setEnabled(False)
        self.lbl_gal_status.setText(f"Scan complete! Found {len(clusters)} unique character profile(s).")

    @Slot(list)
    def _on_gallery_cancelled(self, clusters: list):
        self._release_sleep_lock()
        self._populate_gallery_grid(clusters)
        self.btn_gal_scan.setEnabled(True)
        self.btn_gal_cancel.setEnabled(False)
        self.lbl_gal_status.setText(f"Scan cancelled. Found {len(clusters)} character profile(s).")

    def _populate_gallery_grid(self, clusters: list):
        # Clear grid
        while self.gal_grid_layout.count():
            item = self.gal_grid_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not clusters:
            lbl = QLabel("No characters found in video.")
            self.gal_grid_layout.addWidget(lbl, 0, 0)
            return

        cols = 4
        for idx, cluster in enumerate(clusters):
            r = idx // cols
            c = idx % cols

            card = ModernCard()
            c_layout = QVBoxLayout(card)
            c_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c_layout.setSpacing(8)

            img_label = QLabel()
            img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            crop_path = cluster.get("crop_path")
            if crop_path and os.path.exists(crop_path):
                pixmap = QPixmap(crop_path).scaled(110, 110, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                img_label.setPixmap(pixmap)
            else:
                img_label.setText("No Image")
            c_layout.addWidget(img_label)

            name_str = f"Character #{cluster['id']}"
            cnt_str = f"{cluster['count']} detection(s)"
            lbl_name = QLabel(f"<b>{name_str}</b> ({cnt_str})")
            lbl_name.setFont(get_system_font(11, QFont.Weight.Bold))
            lbl_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c_layout.addWidget(lbl_name)

            lbl_count = QLabel(f"{cluster['count']} detection(s)")
            lbl_count.setObjectName("SubText")
            lbl_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c_layout.addWidget(lbl_count)

            btn_sel = QPushButton("Select as Reference")
            btn_sel.setObjectName("AccentBtn")
            btn_sel.clicked.connect(lambda chk=False, cl=cluster: self._select_gallery_character(cl))
            c_layout.addWidget(btn_sel)

            self.gal_grid_layout.addWidget(card, r, c)

    def _select_gallery_character(self, cluster: dict):
        self.selected_ref_data = cluster
        self.image_path_str = ""
        self.lbl_image_path.setText(f"[Beta Gallery] Character #{cluster['id']} ({cluster['count']} detections)")
        self._switch_main_view(0)
        msg = f"Selected Character #{cluster['id']} as Reference Face! Ready to scan in Generator tab."
        logging.info(msg)
        self.lbl_eta.setText(msg)
        QMessageBox.information(self, "Character Selected", msg)

    @Slot(list, list)
    def _on_show_review_checklist(self, intervals: list, thumbnails: list):
        if hasattr(self, 'lbl_episode_badge'):
            self.lbl_episode_badge.setVisible(False)
        if hasattr(self, 'episode_progress_bar'):
            self.episode_progress_bar.setVisible(False)

        self.scanned_intervals = intervals
        self.review_checkboxes = []
        self.table_review.setRowCount(len(intervals))
        self.table_review.setRowHeight(0, 95)

        for idx, item in enumerate(intervals):
            if len(item) >= 4 and isinstance(item[0], (str, Path)):
                v_src = str(item[0])
                start, end = float(item[1]), float(item[2])
                avg_x = float(item[3])
            else:
                v_src = self.video_path_str
                start, end = float(item[0]), float(item[1])
                avg_x = float(item[2]) if len(item) > 2 else 0.5

            self.table_review.setRowHeight(idx, 95)

            # Col 0: Checkbox
            chk_widget = QWidget()
            chk_layout = QHBoxLayout(chk_widget)
            chk_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk_layout.setContentsMargins(0, 0, 0, 0)
            chk = QCheckBox()
            chk.setChecked(True)
            chk_layout.addWidget(chk)
            self.table_review.setCellWidget(idx, 0, chk_widget)
            self.review_checkboxes.append((item, chk))

            # Col 1: Thumbnail
            thumb_label = QLabel()
            thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if idx < len(thumbnails) and thumbnails[idx] is not None:
                pil_img = thumbnails[idx]
                data = pil_img.convert("RGBA").tobytes("raw", "RGBA")
                qimg = QImage(data, pil_img.width, pil_img.height, QImage.Format.Format_RGBA8888).copy()
                pixmap = QPixmap.fromImage(qimg)
                thumb_label.setPixmap(pixmap)
            else:
                thumb_label.setText("No Thumb")
            self.table_review.setCellWidget(idx, 1, thumb_label)

            # Col 2, 3, 4: Times
            item_start = QTableWidgetItem(f"{start:.2f}s")
            item_start.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if len(item) >= 4:
                item_start.setToolTip(f"Source File: {Path(v_src).name}")
            self.table_review.setItem(idx, 2, item_start)

            item_end = QTableWidgetItem(f"{end:.2f}s")
            item_end.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_review.setItem(idx, 3, item_end)

            item_dur = QTableWidgetItem(f"{end - start:.2f}s")
            item_dur.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_review.setItem(idx, 4, item_dur)

            # Col 5: Mini-Preview Button
            btn_prev = QPushButton("▶️ Preview")
            btn_prev.setFixedWidth(85)
            btn_prev.clicked.connect(lambda chk=False, src=v_src, s=start, e=end: self._open_mini_preview(s, e, src_video=src))
            self.table_review.setCellWidget(idx, 5, btn_prev)

        self.review_card.setVisible(True)
        self.btn_generate.setEnabled(True)
        self.btn_generate.setText(get_translation(self.current_lang, "generate"))
        self.lbl_eta.setText(f"Scan complete! Review {len(intervals)} clip(s) below and click Render.")

        if self.is_batch_running:
            if not intervals:
                self._release_sleep_lock()
                logging.info(f"Batch item {self.current_batch_index + 1} yielded 0 clips. Skipping to next batch item...")
                self.lbl_batch_status.setText(f"Item {self.current_batch_index + 1} yielded 0 clips. Moving to next...")
                self.toast.show_toast(f"No clips found in item {self.current_batch_index + 1}, skipping...", "Info", 3000)
                self.current_batch_index += 1
                QTimer.singleShot(500, self._process_next_batch_item)
                return

            out_dir = Path(self.output_path_str).parent if self.output_path_str else Path.home() / "Desktop"
            v_name = Path(self.video_path_str).stem
            first_img = self.image_path_str.split(";")[0].strip() if self.image_path_str else ""
            char_name = Path(first_img).stem if first_img else ""
            clean_name = generate_scene_standard_filename(v_name, character_name=char_name)
            auto_out_path = out_dir / clean_name
            self.output_path_str = str(auto_out_path)
            self.lbl_output_path.setText(auto_out_path.name)
            QTimer.singleShot(800, self.start_render)
        elif getattr(self, 'chk_auto_render', None) and self.chk_auto_render.isChecked() and intervals:
            self.toast.show_toast("Auto-render enabled: rendering all detected clips...", "⚡", 2500)
            QTimer.singleShot(600, self.start_render)
        else:
            self._release_sleep_lock()

    def _open_mini_preview(self, start_sec: float, end_sec: float, src_video: Optional[str] = None):
        target_video = src_video if src_video and os.path.exists(src_video) else self.video_path_str
        if not target_video or not os.path.exists(target_video):
            QMessageBox.warning(self, "No Video", "Video file unavailable for preview.")
            return
        dlg = MiniPreviewDialog(self, target_video, start_sec, end_sec)
        dlg.exec()

    def copy_diagnostics(self):
        diag_text = (
            f"=== FOCUS DIAGNOSTIC REPORT ({APP_VERSION}) ===\n"
            f"OS: {sys.platform} ({platform.platform()})\n"
            f"Python: {sys.version}\n"
            f"CPU Cores: {os.cpu_count()}\n"
            f"Log Console Output:\n"
            f"{self.txt_log.toPlainText()}\n"
        )
        clipboard = QApplication.clipboard()
        clipboard.setText(diag_text)
        if hasattr(self, 'toast'):
            self.toast.show_toast("Diagnostics copied to clipboard!", "📋")

    @Slot(str)
    def _on_render_complete(self, out_path: str):
        self._release_sleep_lock()
        self.btn_render.setEnabled(True)
        self.btn_render.setText(get_translation(self.current_lang, "btn_render"))
        self.progress_bar.setValue(1000)
        hw_enc = SystemTelemetry.get_hardware_encoders()
        has_gpu = hw_enc and "None" not in hw_enc
        gpu_badge = (
            f"\n\n⚡ Akceleracja Sprzętowa GPU: Aktywna ({hw_enc})"
            if (self.current_lang == "Polski" and has_gpu)
            else (f"\n\n⚡ GPU Hardware Acceleration: Active ({hw_enc})" if has_gpu else "")
        )
        gpu_eta_suffix = f" (GPU: {hw_enc})" if has_gpu else ""
        self.lbl_eta.setText(f"Rendering complete! Saved to: {Path(out_path).name}{gpu_eta_suffix}")
        if self.settings.get("play_sound", True):
            QApplication.beep()
        if not self.is_batch_running:
            title = "Sukces" if self.current_lang == "Polski" else "Success"
            msg = (
                f"Scenepack został pomyślnie wyrenderowany i zapisany do:\n{out_path}{gpu_badge}"
                if self.current_lang == "Polski"
                else f"Scenepack successfully rendered and saved to:\n{out_path}{gpu_badge}"
            )
            QMessageBox.information(self, title, msg)
        else:
            if hasattr(self, 'batch_rendered_outputs'):
                self.batch_rendered_outputs.append(out_path)
            self.current_batch_index += 1
            QTimer.singleShot(1000, self._process_next_batch_item)

    @Slot(str)
    def _on_error_msg(self, err: str):
        self._release_sleep_lock()
        self.btn_generate.setEnabled(True)
        self.btn_generate.setText(get_translation(self.current_lang, "generate"))
        self.btn_render.setEnabled(True)
        self.btn_render.setText(get_translation(self.current_lang, "btn_render"))

        if self.is_batch_running:
            logging.error(f"Batch processing error on item {self.current_batch_index + 1}: {err}")
            self.lbl_batch_status.setText(f"Error on item {self.current_batch_index + 1}. Continuing batch...")
            self.toast.show_toast(f"Batch item {self.current_batch_index + 1} failed, skipping...", "Error", 4000)
            self.current_batch_index += 1
            QTimer.singleShot(1000, self._process_next_batch_item)
            return

        log_dir = get_app_dir()
        log_path = log_dir / "focus_debug.log"
        
        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Critical)
        msg_box.setWindowTitle("Execution Error")
        msg_box.setText(f"An error occurred during processing:\n{err}\n\nDetailed diagnostic log saved to:\n{log_path}")
        btn_open = msg_box.addButton("Open Log Folder", QMessageBox.ButtonRole.ActionRole)
        msg_box.addButton(QMessageBox.StandardButton.Ok)
        msg_box.exec()
        
        if msg_box.clickedButton() == btn_open:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_dir)))

    @Slot()
    def _on_reset_buttons(self):
        self._release_sleep_lock()
        self.btn_generate.setEnabled(True)
        self.btn_generate.setText(get_translation(self.current_lang, "generate"))
        self.btn_render.setEnabled(True)
        self.btn_render.setText(get_translation(self.current_lang, "btn_render"))

    def closeEvent(self, event):
        logging.info("Shutting down Focus GUI...")
        self._release_sleep_lock()
        self.save_current_settings()
        workers = [
            getattr(self, 'gallery_worker', None),
            getattr(self, 'scan_worker', None),
            getattr(self, 'render_worker', None),
            getattr(self, 'audio_worker', None),
            getattr(self, 'master_concat_worker', None)
        ]
        for w in workers:
            if w and w.isRunning():
                if hasattr(w, 'cancel'):
                    try:
                        w.cancel()
                    except Exception:
                        pass
                w.quit()
                w.wait(1500)

        try:
            gen = ScenePackGenerator()
            gen.terminate_all_subprocesses()
        except Exception:
            pass
        gc.collect()
        event.accept()

class FocusSplashScreen(QSplashScreen):
    """
    Modern Dark Studio Splash Screen.
    Instantly gives visual feedback while heavy AI & PySide6 components load.
    """
    def __init__(self, pixmap_size=(520, 280)):
        pix = QPixmap(pixmap_size[0], pixmap_size[1])
        pix.fill(QColor("#14161B"))

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)

        rect = QRectF(0, 0, pixmap_size[0], pixmap_size[1])
        painter.setPen(QPen(QColor("#2C2F36"), 2))
        painter.setBrush(QColor("#14161B"))
        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 16, 16)

        font_title = get_system_font(32, QFont.Weight.Bold)
        painter.setFont(font_title)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(QRectF(0, 70, pixmap_size[0], 50), Qt.AlignmentFlag.AlignCenter, "FOCUS")

        font_sub = get_system_font(12)
        painter.setFont(font_sub)
        painter.setPen(QColor("#8A8F9E"))
        painter.drawText(QRectF(35, 105, 450, 25), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"AI Scenepack Generator ({APP_VERSION})")

        painter.setBrush(QColor("#8B5CF6"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(35, 145, 160, 5), 3, 3)

        painter.end()

        super().__init__(pix, Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.FramelessWindowHint)


def main():
    if sys.platform == "darwin":
        try:
            exe_path = os.path.abspath(sys.executable)
            if ".app/Contents" in exe_path:
                bundle_root = exe_path.split(".app/Contents")[0] + ".app"
                subprocess.run(["xattr", "-cr", bundle_root], capture_output=True)
                subprocess.run(["xattr", "-dr", "com.apple.quarantine", bundle_root], capture_output=True)
        except Exception:
            pass

    if sys.platform == "win32":
        try:
            import ctypes
            myappid = 'bartosz5500.focus.ai'
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(get_application_icon())
    app.setQuitOnLastWindowClosed(False)

    # 1. Instant Startup Splash Screen
    splash = FocusSplashScreen()
    splash.show()
    splash.showMessage("   🚀 Initializing Focus AI Scenepack Studio...", Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, QColor("#9CA3AF"))
    app.processEvents()

    # 2. Load Main Window
    window = FocusApp()
    splash.showMessage("   ✨ Loading AI Vision Models & Hardware Encoders...", Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, QColor("#9CA3AF"))
    app.processEvents()

    window.show()
    window.raise_()
    window.activateWindow()

    if sys.platform == "darwin":
        def _force_macos_focus():
            window.show()
            window.raise_()
            window.activateWindow()
        QTimer.singleShot(100, _force_macos_focus)
        QTimer.singleShot(500, _force_macos_focus)

    splash.finish(window)
    app.setQuitOnLastWindowClosed(True)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
