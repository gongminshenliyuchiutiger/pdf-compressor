import concurrent.futures
import os
import platform
import subprocess
import sys
import threading
import webbrowser

from PyQt6.QtCore import Qt, QSize, QThread, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from compressor import compress_pdf_smart_target
import fa_icons

FB_PAGE_URL = "https://www.facebook.com/happyliyuchilltiger/"

MODE_DESCRIPTIONS = {
    0: "快速模式：僅壓縮 PDF 內部串流結構，保留原始圖片品質，速度最快。",
    1: "標準模式：自動最佳化中大型圖片並移除重複物件，兼顧畫質與檔案大小。",
    2: "最大模式：深度壓縮所有圖片與文件結構，最大化縮減體積。",
}


def format_size(size_bytes: int) -> str:
    """將位元組數格式化為易讀字串。"""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


def make_fa_icon(name: str, color: str = "#374151", size: int = 14, kind: str = "solid") -> QIcon:
    """使用內嵌 Font Awesome 6 向量字型動態繪製高 DPI 抗鋸齒單色圖示。"""
    glyph_map = fa_icons.BRANDS if kind == "brands" else fa_icons.SOLID
    glyph = glyph_map.get(name, "")
    if not glyph:
        return QIcon()

    # 以 2x 解析度繪製再設定 devicePixelRatio，確保高 DPI 螢幕極致銳利
    scale = 2
    px = size * scale
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setFont(fa_icons.make_icon_font(kind=kind, size_px=int(px * 0.78)))
    painter.setPen(QColor(color))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
    painter.end()

    pixmap.setDevicePixelRatio(scale)
    return QIcon(pixmap)


class WorkerThread(QThread):
    progress_update = pyqtSignal(int, str)  # pct (0-100), status_text
    item_finished = pyqtSignal(int, bool, str, int, int, str)  # idx, ok, msg, orig, new, out_dir
    all_finished = pyqtSignal(bool)  # was_cancelled

    def __init__(self, items, compression_level, downsample=False, target_size_mb=0.0, custom_output_dir=None):
        super().__init__()
        self.items = [dict(x) for x in items]
        self.compression_level = compression_level
        self.downsample = downsample
        self.target_size_mb = target_size_mb
        self.custom_output_dir = custom_output_dir
        self._cancel_event = threading.Event()
        self._path_lock = threading.Lock()
        self._claimed_paths = set()
        self._progress_lock = threading.Lock()
        self._item_pcts = [0] * len(self.items)

    def _allocate_output_path(self, output_dir: str, filename: str) -> str:
        """
        安全分配輸出檔案路徑：
        若多筆不同資料夾的同名檔案同時輸出到同一個自訂資料夾，自動加編號後綴防止覆蓋與競爭。
        """
        base, ext = os.path.splitext(filename)
        with self._path_lock:
            candidate = os.path.join(output_dir, filename)
            norm = os.path.normcase(os.path.abspath(candidate))
            if norm not in self._claimed_paths:
                self._claimed_paths.add(norm)
                return candidate

            counter = 1
            while True:
                candidate = os.path.join(output_dir, f"{base} ({counter}){ext}")
                norm = os.path.normcase(os.path.abspath(candidate))
                if norm not in self._claimed_paths:
                    self._claimed_paths.add(norm)
                    return candidate
                counter += 1

    def _process_item(self, idx: int, item: dict):
        if self._cancel_event.is_set():
            return

        input_path = item["path"]
        filename = os.path.basename(input_path)

        if self.custom_output_dir:
            output_dir = self.custom_output_dir
        else:
            output_dir = os.path.join(os.path.dirname(input_path), "output")

        def _on_sub_progress(pct: int, detail: str):
            if self._cancel_event.is_set():
                return
            with self._progress_lock:
                self._item_pcts[idx] = max(0, min(100, pct))
                total = len(self.items)
                overall = int(sum(self._item_pcts) / total) if total else 0
                if total == 1:
                    text = detail
                else:
                    done_files = sum(1 for p in self._item_pcts if p >= 100)
                    text = f"處理中 ({done_files} / {total}) · {detail}"
            self.progress_update.emit(overall, text)

        try:
            os.makedirs(output_dir, exist_ok=True)
            output_path = self._allocate_output_path(output_dir, filename)

            suc, msg, orig, new = compress_pdf_smart_target(
                input_path=input_path,
                output_path=output_path,
                level=self.compression_level,
                downsample=self.downsample,
                target_size_mb=self.target_size_mb,
                is_cancelled_fn=self._cancel_event.is_set,
                progress_callback=_on_sub_progress,
            )

            if self._cancel_event.is_set():
                return

            with self._progress_lock:
                self._item_pcts[idx] = 100
                overall = int(sum(self._item_pcts) / len(self.items))
            self.progress_update.emit(overall, f"處理中 ({sum(1 for p in self._item_pcts if p >= 100)} / {len(self.items)})")
            self.item_finished.emit(idx, suc, msg, orig, new, output_dir)
        except Exception as e:
            if not self._cancel_event.is_set():
                self.item_finished.emit(idx, False, str(e), 0, 0, output_dir)

    def run(self):
        total = len(self.items)
        if total == 0:
            self.all_finished.emit(False)
            return

        # 單檔時圖片壓縮內部已吃滿多核心；多檔時限制外層最多 2 個同時跑避免記憶體與執行緒過載
        max_workers = 1 if total == 1 else min(2, total)

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(self._process_item, i, item) for i, item in enumerate(self.items)]
            for future in concurrent.futures.as_completed(futures):
                if self._cancel_event.is_set():
                    executor.shutdown(wait=False, cancel_futures=True)
                    break
                try:
                    future.result()
                except Exception:
                    pass

        self.all_finished.emit(self._cancel_event.is_set())

    def stop(self):
        self._cancel_event.set()


class DropZoneWidget(QFrame):
    """空白時的極簡拖放引導卡片，點擊亦可直接開啟選檔對話框。"""

    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("drop_zone")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(8)

        self.icon_label = QLabel(fa_icons.SOLID["arrow-up-from-bracket"])
        self.icon_label.setFont(fa_icons.make_icon_font("solid", 24))
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setObjectName("drop_icon")
        layout.addWidget(self.icon_label)

        title = QLabel("將 PDF 檔案或資料夾拖放至此")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setObjectName("drop_title")
        layout.addWidget(title)

        sub = QLabel("或點擊此處瀏覽本機檔案，支援批次多檔處理")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setObjectName("drop_sub")
        layout.addWidget(sub)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        fa_icons.ensure_fonts_loaded()

        self.setWindowTitle("PDF壓縮工具")
        self.resize(740, 690)
        self.setMinimumSize(640, 610)
        self.setAcceptDrops(True)

        # 資料狀態
        self.files_data = []  # [{"path": str, "size": int}]
        self.last_output_dir = None
        self.custom_output_dir = None
        self.worker = None
        self._run_orig_total = 0
        self._run_new_total = 0
        self._run_ok_count = 0
        self._run_fail_count = 0

        self._build_ui()
        self._apply_styles()

        # 支援 Delete 鍵快速移除選取檔案
        delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.file_list)
        delete_shortcut.activated.connect(self.remove_selected)

    def _build_ui(self):
        central = QWidget()
        central.setObjectName("canvas")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(24, 20, 24, 14)
        root.setSpacing(14)

        # --- 頂部極簡標頭 ---
        header = QHBoxLayout()
        header.setSpacing(8)

        title_lbl = QLabel("PDF壓縮工具")
        title_lbl.setObjectName("app_title")
        header.addWidget(title_lbl)

        header.addStretch()

        self.summary_lbl = QLabel("尚未加入檔案")
        self.summary_lbl.setObjectName("summary_badge")
        header.addWidget(self.summary_lbl)

        root.addLayout(header)

        # --- 檔案清單卡片 ---
        self.files_card = QFrame()
        self.files_card.setObjectName("card")
        files_layout = QVBoxLayout(self.files_card)
        files_layout.setContentsMargins(16, 14, 16, 14)
        files_layout.setSpacing(10)

        # 卡片頂部工具列
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)

        list_title = QLabel("待處理檔案")
        list_title.setObjectName("section_title")
        toolbar.addWidget(list_title)

        toolbar.addStretch()

        self.btn_add_files = QPushButton(" 加入檔案")
        self.btn_add_files.setObjectName("btn_subtle")
        self.btn_add_files.setIcon(make_fa_icon("plus", "#374151", 12))
        self.btn_add_files.setIconSize(QSize(12, 12))
        self.btn_add_files.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_files.clicked.connect(self.add_files)
        toolbar.addWidget(self.btn_add_files)

        self.btn_add_folder = QPushButton(" 加入資料夾")
        self.btn_add_folder.setObjectName("btn_subtle")
        self.btn_add_folder.setIcon(make_fa_icon("folder-plus", "#374151", 12))
        self.btn_add_folder.setIconSize(QSize(12, 12))
        self.btn_add_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_folder.clicked.connect(self.add_folder)
        toolbar.addWidget(self.btn_add_folder)

        self.btn_remove = QPushButton(" 移除")
        self.btn_remove.setObjectName("btn_ghost")
        self.btn_remove.setIcon(make_fa_icon("xmark", "#6B7280", 12))
        self.btn_remove.setIconSize(QSize(12, 12))
        self.btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_remove.clicked.connect(self.remove_selected)
        toolbar.addWidget(self.btn_remove)

        self.btn_clear = QPushButton(" 清空")
        self.btn_clear.setObjectName("btn_ghost")
        self.btn_clear.setIcon(make_fa_icon("trash-can", "#6B7280", 12))
        self.btn_clear.setIconSize(QSize(12, 12))
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self.clear_all)
        toolbar.addWidget(self.btn_clear)

        files_layout.addLayout(toolbar)

        # 堆疊視圖：空白時顯示拖放引導，有檔案時顯示清單
        self.list_stack = QStackedWidget()

        self.drop_zone = DropZoneWidget()
        self.drop_zone.clicked.connect(self.add_files)
        self.list_stack.addWidget(self.drop_zone)

        self.file_list = QListWidget()
        self.file_list.setObjectName("file_list")
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_list.setAlternatingRowColors(False)
        self.list_stack.addWidget(self.file_list)

        files_layout.addWidget(self.list_stack, stretch=1)
        root.addWidget(self.files_card, stretch=1)

        # --- 壓縮設定卡片 ---
        settings_card = QFrame()
        settings_card.setObjectName("card")
        settings_layout = QVBoxLayout(settings_card)
        settings_layout.setContentsMargins(16, 14, 16, 14)
        settings_layout.setSpacing(12)

        # 第一列：壓縮模式分段控制
        mode_row = QHBoxLayout()
        mode_row.setSpacing(12)

        mode_lbl = QLabel("壓縮強度")
        mode_lbl.setObjectName("field_label")
        mode_lbl.setFixedWidth(68)
        mode_row.addWidget(mode_lbl)

        seg_container = QFrame()
        seg_container.setObjectName("segmented_bg")
        seg_layout = QHBoxLayout(seg_container)
        seg_layout.setContentsMargins(3, 3, 3, 3)
        seg_layout.setSpacing(3)

        self.mode_group = QButtonGroup(self)
        self.mode_buttons = []
        for idx, text in enumerate(["快速壓縮", "標準壓縮", "最大壓縮"]):
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setObjectName("seg_btn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.mode_group.addButton(btn, idx)
            seg_layout.addWidget(btn)
            self.mode_buttons.append(btn)

        self.mode_buttons[1].setChecked(True)  # 預設標準壓縮
        self.mode_group.idClicked.connect(self._on_mode_changed)
        mode_row.addWidget(seg_container)
        mode_row.addStretch()
        settings_layout.addLayout(mode_row)

        # 模式說明文字
        self.mode_desc_lbl = QLabel(MODE_DESCRIPTIONS[1])
        self.mode_desc_lbl.setObjectName("hint_text")
        self.mode_desc_lbl.setContentsMargins(80, 0, 0, 0)
        settings_layout.addWidget(self.mode_desc_lbl)

        # 第二列：進階選項（降低圖片解析度 & 指定目標大小）
        opts_row = QHBoxLayout()
        opts_row.setSpacing(16)

        opts_lbl = QLabel("進階選項")
        opts_lbl.setObjectName("field_label")
        opts_lbl.setFixedWidth(68)
        opts_row.addWidget(opts_lbl)

        self.chk_downsample = QCheckBox("降低圖片解析度（適合螢幕瀏覽）")
        self.chk_downsample.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_downsample.setToolTip("將圖片最長邊縮放至 1000px 並加強壓縮，大幅縮減檔案大小")
        opts_row.addWidget(self.chk_downsample)

        self.chk_target = QCheckBox("限制目標大小")
        self.chk_target.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_target.setToolTip("自動從高畫質逐步加強壓縮，盡力將檔案控制在目標大小以內")
        self.chk_target.toggled.connect(self.toggle_target_spin)
        opts_row.addWidget(self.chk_target)

        self.stepper_box = QFrame()
        self.stepper_box.setObjectName("stepper_box")
        self.stepper_box.setEnabled(False)
        stepper_layout = QHBoxLayout(self.stepper_box)
        stepper_layout.setContentsMargins(2, 2, 2, 2)
        stepper_layout.setSpacing(0)

        self.btn_target_dec = QPushButton("−")
        self.btn_target_dec.setObjectName("stepper_btn")
        self.btn_target_dec.setFixedSize(24, 24)
        self.btn_target_dec.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_target_dec.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.spin_target = QDoubleSpinBox()
        self.spin_target.setObjectName("stepper_spin")
        self.spin_target.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin_target.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin_target.setRange(0.1, 200.0)
        self.spin_target.setSingleStep(0.5)
        self.spin_target.setDecimals(1)
        self.spin_target.setValue(5.0)
        self.spin_target.setSuffix(" MB")
        self.spin_target.setFixedWidth(68)

        self.btn_target_inc = QPushButton("+")
        self.btn_target_inc.setObjectName("stepper_btn")
        self.btn_target_inc.setFixedSize(24, 24)
        self.btn_target_inc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_target_inc.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.btn_target_dec.clicked.connect(self.spin_target.stepDown)
        self.btn_target_inc.clicked.connect(self.spin_target.stepUp)

        stepper_layout.addWidget(self.btn_target_dec)
        stepper_layout.addWidget(self.spin_target)
        stepper_layout.addWidget(self.btn_target_inc)
        opts_row.addWidget(self.stepper_box)

        opts_row.addStretch()
        settings_layout.addLayout(opts_row)

        # 第三列：輸出路徑
        out_row = QHBoxLayout()
        out_row.setSpacing(8)

        out_lbl = QLabel("輸出位置")
        out_lbl.setObjectName("field_label")
        out_lbl.setFixedWidth(68)
        out_row.addWidget(out_lbl)

        self.line_output = QLineEdit()
        self.line_output.setPlaceholderText("預設：儲存於各原始資料夾下的 output 子資料夾")
        self.line_output.setReadOnly(True)
        out_row.addWidget(self.line_output, stretch=1)

        self.btn_browse_output = QPushButton(" 選擇")
        self.btn_browse_output.setObjectName("btn_subtle")
        self.btn_browse_output.setIcon(make_fa_icon("folder-open", "#374151", 12))
        self.btn_browse_output.setIconSize(QSize(12, 12))
        self.btn_browse_output.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse_output.clicked.connect(self.browse_output)
        out_row.addWidget(self.btn_browse_output)

        self.btn_reset_output = QPushButton(" 重置")
        self.btn_reset_output.setObjectName("btn_ghost")
        self.btn_reset_output.setIcon(make_fa_icon("arrow-rotate-left", "#6B7280", 12))
        self.btn_reset_output.setIconSize(QSize(12, 12))
        self.btn_reset_output.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_output.clicked.connect(self.reset_output)
        out_row.addWidget(self.btn_reset_output)

        settings_layout.addLayout(out_row)
        root.addWidget(settings_card)

        # --- 執行與進度區 ---
        action_box = QVBoxLayout()
        action_box.setSpacing(10)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_compress = QPushButton(" 開始壓縮")
        self.btn_compress.setObjectName("btn_primary")
        self.btn_compress.setIcon(make_fa_icon("play", "#FFFFFF", 13))
        self.btn_compress.setIconSize(QSize(13, 13))
        self.btn_compress.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compress.clicked.connect(self.start_compression)
        btn_row.addWidget(self.btn_compress, stretch=1)

        self.btn_cancel = QPushButton(" 取消")
        self.btn_cancel.setObjectName("btn_danger")
        self.btn_cancel.setIcon(make_fa_icon("stop", "#DC2626", 13))
        self.btn_cancel.setIconSize(QSize(13, 13))
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self.cancel_compression)
        btn_row.addWidget(self.btn_cancel)

        action_box.addLayout(btn_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        action_box.addWidget(self.progress_bar)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)

        self.status_label = QLabel("就緒")
        self.status_label.setObjectName("status_text")
        status_row.addWidget(self.status_label)

        status_row.addStretch()

        self.btn_open_output = QPushButton(" 開啟輸出資料夾")
        self.btn_open_output.setObjectName("btn_subtle")
        self.btn_open_output.setIcon(make_fa_icon("folder-open", "#374151", 12))
        self.btn_open_output.setIconSize(QSize(12, 12))
        self.btn_open_output.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_output.setEnabled(False)
        self.btn_open_output.clicked.connect(self.open_last_output_folder)
        status_row.addWidget(self.btn_open_output)

        action_box.addLayout(status_row)
        root.addLayout(action_box)

        # --- 底部置中區：低調 FB 粉絲專頁連結 + 版權文字 ---
        footer_box = QVBoxLayout()
        footer_box.setContentsMargins(0, 4, 0, 0)
        footer_box.setSpacing(3)
        footer_box.setAlignment(Qt.AlignmentFlag.AlignCenter)

        fb_row = QHBoxLayout()
        fb_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        fb_row.setContentsMargins(0, 0, 0, 0)

        self.btn_fb = QPushButton(" 快樂鯉魚秋老虎")
        self.btn_fb.setObjectName("fb_link")
        self.btn_fb.setIcon(make_fa_icon("facebook", "#9CA3AF", 12, kind="brands"))
        self.btn_fb.setIconSize(QSize(12, 12))
        self.btn_fb.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fb.setToolTip(FB_PAGE_URL)
        self.btn_fb.setFlat(True)
        self.btn_fb.clicked.connect(self.open_fb_page)
        self.btn_fb.installEventFilter(self)
        fb_row.addWidget(self.btn_fb)

        footer_box.addLayout(fb_row)

        self.copyright_label = QLabel("Copyright © Liyuchiutiger Gongminshen")
        self.copyright_label.setObjectName("copyright_text")
        self.copyright_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        footer_box.addWidget(self.copyright_label)

        root.addLayout(footer_box)

    def eventFilter(self, obj, event):
        # 低調的 FB 連結懸停微變化
        if obj is self.btn_fb:
            if event.type() == event.Type.Enter:
                self.btn_fb.setIcon(make_fa_icon("facebook", "#4B5563", 12, kind="brands"))
            elif event.type() == event.Type.Leave:
                self.btn_fb.setIcon(make_fa_icon("facebook", "#9CA3AF", 12, kind="brands"))
        return super().eventFilter(obj, event)

    def _apply_styles(self):
        self.setStyleSheet("""
            QWidget {
                font-family: 'Microsoft JhengHei UI', 'Segoe UI', sans-serif;
                font-size: 13px;
                color: #1F2937;
            }
            QWidget#canvas {
                background-color: #F6F7F9;
            }
            QLabel#app_title {
                font-size: 19px;
                font-weight: 700;
                color: #111827;
                letter-spacing: 0.5px;
            }
            QLabel#summary_badge {
                font-size: 12px;
                color: #6B7280;
                background-color: #ECEEF2;
                padding: 4px 10px;
                border-radius: 10px;
            }
            QFrame#card {
                background-color: #FFFFFF;
                border: 1px solid #E5E7EB;
                border-radius: 10px;
            }
            QLabel#section_title {
                font-size: 13px;
                font-weight: 600;
                color: #374151;
            }
            QLabel#field_label {
                font-size: 13px;
                font-weight: 600;
                color: #4B5563;
            }
            QLabel#hint_text {
                font-size: 12px;
                color: #6B7280;
            }
            QFrame#drop_zone {
                background-color: #FAFAFB;
                border: 1.5px dashed #D1D5DB;
                border-radius: 8px;
                min-height: 160px;
            }
            QFrame#drop_zone:hover, QFrame#drop_zone[dragActive="true"] {
                background-color: #F3F6FB;
                border-color: #64748B;
            }
            QLabel#drop_icon {
                color: #9CA3AF;
            }
            QLabel#drop_title {
                font-size: 14px;
                font-weight: 600;
                color: #374151;
            }
            QLabel#drop_sub {
                font-size: 12px;
                color: #9CA3AF;
            }
            QListWidget#file_list {
                background-color: #FFFFFF;
                border: 1px solid #F0F1F4;
                border-radius: 6px;
                outline: none;
                padding: 2px;
            }
            QListWidget#file_list::item {
                padding: 8px 10px;
                border-bottom: 1px solid #F3F4F6;
                border-radius: 4px;
            }
            QListWidget#file_list::item:selected {
                background-color: #EEF2F7;
                color: #111827;
            }
            QListWidget#file_list::item:hover:!selected {
                background-color: #F9FAFB;
            }
            QFrame#segmented_bg {
                background-color: #F1F3F5;
                border-radius: 7px;
            }
            QPushButton#seg_btn {
                border: none;
                border-radius: 5px;
                padding: 5px 16px;
                background-color: transparent;
                color: #4B5563;
                font-weight: 500;
            }
            QPushButton#seg_btn:hover:!checked {
                color: #111827;
            }
            QPushButton#seg_btn:checked {
                background-color: #FFFFFF;
                color: #111827;
                font-weight: 600;
            }
            QPushButton#btn_subtle {
                background-color: #F3F4F6;
                color: #374151;
                border: 1px solid #E5E7EB;
                border-radius: 6px;
                padding: 5px 11px;
                font-size: 12px;
                font-weight: 500;
            }
            QPushButton#btn_subtle:hover {
                background-color: #E5E7EB;
            }
            QPushButton#btn_subtle:disabled {
                color: #9CA3AF;
                background-color: #F9FAFB;
            }
            QPushButton#btn_ghost {
                background-color: transparent;
                color: #6B7280;
                border: 1px solid transparent;
                border-radius: 6px;
                padding: 5px 9px;
                font-size: 12px;
            }
            QPushButton#btn_ghost:hover {
                background-color: #F3F4F6;
                color: #374151;
            }
            QPushButton#btn_ghost:disabled {
                color: #D1D5DB;
            }
            QPushButton#btn_primary {
                background-color: #18181B;
                color: #FFFFFF;
                border: none;
                border-radius: 8px;
                padding: 11px 18px;
                font-size: 14px;
                font-weight: 600;
                letter-spacing: 0.5px;
            }
            QPushButton#btn_primary:hover {
                background-color: #27272A;
            }
            QPushButton#btn_primary:pressed {
                background-color: #09090B;
            }
            QPushButton#btn_primary:disabled {
                background-color: #D1D5DB;
                color: #F9FAFB;
            }
            QPushButton#btn_danger {
                background-color: #FEF2F2;
                color: #DC2626;
                border: 1px solid #FECACA;
                border-radius: 8px;
                padding: 11px 18px;
                font-size: 14px;
                font-weight: 600;
            }
            QPushButton#btn_danger:hover {
                background-color: #FEE2E2;
            }
            QPushButton#btn_danger:disabled {
                background-color: #F9FAFB;
                color: #D1D5DB;
                border-color: #E5E7EB;
            }
            QLineEdit {
                background-color: #F9FAFB;
                border: 1px solid #E5E7EB;
                border-radius: 6px;
                padding: 5px 8px;
                color: #374151;
            }
            QLineEdit:focus {
                border-color: #9CA3AF;
                background-color: #FFFFFF;
            }
            QFrame#stepper_box {
                background-color: #FFFFFF;
                border: 1px solid #D1D5DB;
                border-radius: 6px;
            }
            QFrame#stepper_box:disabled {
                background-color: #F3F4F6;
                border-color: #E5E7EB;
            }
            QDoubleSpinBox#stepper_spin {
                background-color: transparent;
                border: none;
                padding: 2px 2px;
                color: #1F2937;
                font-weight: 500;
            }
            QDoubleSpinBox#stepper_spin:disabled {
                color: #9CA3AF;
            }
            QPushButton#stepper_btn {
                background-color: transparent;
                border: none;
                border-radius: 4px;
                color: #4B5563;
                font-size: 14px;
                font-weight: 600;
                padding: 0px;
            }
            QPushButton#stepper_btn:hover {
                background-color: #F3F4F6;
                color: #111827;
            }
            QPushButton#stepper_btn:pressed {
                background-color: #E5E7EB;
            }
            QPushButton#stepper_btn:disabled {
                color: #C4C9D2;
                background-color: transparent;
            }
            QCheckBox {
                spacing: 6px;
                color: #374151;
            }
            QProgressBar {
                background-color: #E5E7EB;
                border: none;
                border-radius: 3px;
            }
            QProgressBar::chunk {
                background-color: #18181B;
                border-radius: 3px;
            }
            QLabel#status_text {
                font-size: 12px;
                color: #6B7280;
            }
            QPushButton#fb_link {
                background: transparent;
                border: none;
                color: #9CA3AF;
                font-size: 11px;
                padding: 1px 6px;
            }
            QPushButton#fb_link:hover {
                color: #4B5563;
            }
            QLabel#copyright_text {
                color: #A1A1AA;
                font-size: 11px;
            }
        """)

    # --- 拖放處理 ---
    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.drop_zone.setProperty("dragActive", True)
            self.drop_zone.style().unpolish(self.drop_zone)
            self.drop_zone.style().polish(self.drop_zone)
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.drop_zone.setProperty("dragActive", False)
        self.drop_zone.style().unpolish(self.drop_zone)
        self.drop_zone.style().polish(self.drop_zone)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent):
        self.drop_zone.setProperty("dragActive", False)
        self.drop_zone.style().unpolish(self.drop_zone)
        self.drop_zone.style().polish(self.drop_zone)

        if self.worker and self.worker.isRunning():
            return

        urls = event.mimeData().urls()
        added = 0
        for u in urls:
            path = u.toLocalFile()
            if os.path.isfile(path) and path.lower().endswith(".pdf"):
                if self._add_single_file(path):
                    added += 1
            elif os.path.isdir(path):
                added += self._add_folder_recursive(path)

        if added > 0:
            self._refresh_summary()

    # --- 檔案清單操作 ---
    def _add_single_file(self, path: str) -> bool:
        norm = os.path.normcase(os.path.abspath(path))
        if any(os.path.normcase(os.path.abspath(x["path"])) == norm for x in self.files_data):
            return False

        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0

        self.files_data.append({"path": path, "size": size})
        item = QListWidgetItem(self._format_pending_row(path, size))
        item.setToolTip(path)
        self.file_list.addItem(item)
        self.list_stack.setCurrentIndex(1)
        return True

    def _format_pending_row(self, path: str, size: int) -> str:
        name = os.path.basename(path)
        parent = os.path.basename(os.path.dirname(path))
        return f"{name}   ·   {format_size(size)}   ({parent})"

    def _add_folder_recursive(self, folder_path: str) -> int:
        count = 0
        for root_dir, dirs, files in os.walk(folder_path):
            # 略過 output 子資料夾避免重複壓縮輸出檔
            dirs[:] = [d for d in dirs if d.lower() != "output"]
            for f in files:
                if f.lower().endswith(".pdf"):
                    if self._add_single_file(os.path.join(root_dir, f)):
                        count += 1
        return count

    def _refresh_summary(self):
        count = len(self.files_data)
        if count == 0:
            self.summary_lbl.setText("尚未加入檔案")
            self.list_stack.setCurrentIndex(0)
        else:
            total_size = sum(x["size"] for x in self.files_data)
            self.summary_lbl.setText(f"已選 {count} 份檔案 · 共 {format_size(total_size)}")
            self.list_stack.setCurrentIndex(1)

    def add_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "選擇 PDF 檔案", "", "PDF 檔案 (*.pdf)")
        if files:
            for f in files:
                self._add_single_file(f)
            self._refresh_summary()

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "選擇資料夾")
        if folder:
            self._add_folder_recursive(folder)
            self._refresh_summary()

    def remove_selected(self):
        selected_items = self.file_list.selectedItems()
        if not selected_items:
            return
        rows = sorted((self.file_list.row(it) for it in selected_items), reverse=True)
        for row in rows:
            self.file_list.takeItem(row)
            self.files_data.pop(row)
        self._refresh_summary()

    def clear_all(self):
        self.file_list.clear()
        self.files_data.clear()
        self.progress_bar.setValue(0)
        self.status_label.setText("就緒")
        self._refresh_summary()

    # --- 設定控制 ---
    def _on_mode_changed(self, mode_id: int):
        self.mode_desc_lbl.setText(MODE_DESCRIPTIONS.get(mode_id, ""))

    def toggle_target_spin(self, checked: bool):
        self.stepper_box.setEnabled(checked)

    def browse_output(self):
        folder = QFileDialog.getExistingDirectory(self, "選擇輸出資料夾")
        if folder:
            self.custom_output_dir = folder
            self.line_output.setText(folder)

    def reset_output(self):
        self.custom_output_dir = None
        self.line_output.clear()

    # --- 壓縮流程 ---
    def start_compression(self):
        if not self.files_data:
            QMessageBox.information(self, "提示", "請先加入至少一個 PDF 檔案。")
            return

        # 重置清單顯示狀態（支援同一批檔案更換設定再次壓縮）
        for i, info in enumerate(self.files_data):
            item = self.file_list.item(i)
            item.setText(self._format_pending_row(info["path"], info["size"]))
            item.setForeground(QColor("#1F2937"))

        self._run_orig_total = 0
        self._run_new_total = 0
        self._run_ok_count = 0
        self._run_fail_count = 0
        self.last_output_dir = self.custom_output_dir

        self._toggle_interface(False)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"壓縮中… (0 / {len(self.files_data)})")
        self.btn_open_output.setEnabled(False)

        level = self.mode_group.checkedId()
        downsample = self.chk_downsample.isChecked()
        target_mb = self.spin_target.value() if self.chk_target.isChecked() else 0.0

        self.worker = WorkerThread(
            self.files_data,
            compression_level=level,
            downsample=downsample,
            target_size_mb=target_mb,
            custom_output_dir=self.custom_output_dir,
        )
        self.worker.progress_update.connect(self._on_progress)
        self.worker.item_finished.connect(self._on_item_finished)
        self.worker.all_finished.connect(self._on_all_finished)
        self.worker.start()

    def cancel_compression(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.status_label.setText("正在取消…")
            self.btn_cancel.setEnabled(False)

    def _toggle_interface(self, enabled: bool):
        for w in (
            self.btn_add_files,
            self.btn_add_folder,
            self.btn_remove,
            self.btn_clear,
            self.btn_compress,
            self.chk_downsample,
            self.chk_target,
            self.file_list,
            self.btn_browse_output,
            self.btn_reset_output,
        ):
            w.setEnabled(enabled)
        for btn in self.mode_buttons:
            btn.setEnabled(enabled)
        self.stepper_box.setEnabled(enabled and self.chk_target.isChecked())
        self.btn_cancel.setVisible(not enabled)
        self.btn_cancel.setEnabled(not enabled)

    def _on_progress(self, pct: int, status_text: str):
        self.progress_bar.setValue(pct)
        self.status_label.setText(status_text)

    def _on_item_finished(self, idx: int, success: bool, message: str, orig_size: int, new_size: int, out_dir: str):
        item = self.file_list.item(idx)
        if item is None:
            return
        name = os.path.basename(self.files_data[idx]["path"])

        if success:
            self._run_ok_count += 1
            self._run_orig_total += orig_size
            self._run_new_total += new_size
            self.last_output_dir = out_dir

            if orig_size > 0:
                saved_pct = max(0.0, (1.0 - new_size / orig_size) * 100.0)
                ratio_str = f"-{saved_pct:.1f}%"
            else:
                ratio_str = "0%"

            extra = f"  ({message})" if message else ""
            item.setText(f"✓  {name}   ·   {format_size(orig_size)} → {format_size(new_size)}  ({ratio_str}){extra}")
            item.setForeground(QColor("#15803D"))
        else:
            self._run_fail_count += 1
            item.setText(f"✕  {name}   ·   失敗：{message}")
            item.setForeground(QColor("#DC2626"))

    def _on_all_finished(self, was_cancelled: bool):
        self._toggle_interface(True)

        if self.last_output_dir and os.path.exists(self.last_output_dir):
            self.btn_open_output.setEnabled(True)

        if was_cancelled:
            self.status_label.setText(f"已取消（已完成 {self._run_ok_count} 份）")
            return

        if self._run_ok_count > 0 and self._run_orig_total > 0:
            saved_bytes = max(0, self._run_orig_total - self._run_new_total)
            saved_pct = (saved_bytes / self._run_orig_total) * 100.0
            summary = (
                f"完成 {self._run_ok_count} 份"
                + (f"，失敗 {self._run_fail_count} 份" if self._run_fail_count else "")
                + f" · 共節省 {format_size(saved_bytes)} ({saved_pct:.1f}%)"
            )
            self.status_label.setText(summary)
            self.summary_lbl.setText(
                f"{format_size(self._run_orig_total)} → {format_size(self._run_new_total)} (-{saved_pct:.1f}%)"
            )
        else:
            self.status_label.setText(f"處理結束（成功 {self._run_ok_count} 份，失敗 {self._run_fail_count} 份）")

    def open_last_output_folder(self):
        target_dir = self.last_output_dir or self.custom_output_dir
        if target_dir and os.path.exists(target_dir):
            if platform.system() == "Windows":
                os.startfile(target_dir)
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", target_dir])
            else:
                subprocess.Popen(["xdg-open", target_dir])
        else:
            QMessageBox.warning(self, "提示", "找不到輸出資料夾。")

    def open_fb_page(self):
        webbrowser.open(FB_PAGE_URL)

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(2000)
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
