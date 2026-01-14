import sys
import os
import platform
import subprocess

from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QListWidget, QFileDialog, QLabel, QProgressBar, QMessageBox,
                             QComboBox, QGroupBox, QMenu, QCheckBox, QLineEdit, QDoubleSpinBox)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QIcon, QDragEnterEvent, QDropEvent

from compressor import compress_pdf

import concurrent.futures

class WorkerThread(QThread):
    progress_update = pyqtSignal(int)
    item_finished = pyqtSignal(int, bool, str, int, int)  # index, success, message, orig_size, new_size
    all_finished = pyqtSignal()

    def __init__(self, items, compression_level, downsample=False, target_size_mb=0, custom_output_dir=None):
        super().__init__()
        self.items = items
        self.compression_level = compression_level
        self.downsample = downsample
        self.target_size_mb = target_size_mb
        self.custom_output_dir = custom_output_dir
        self.is_running = True
        self.executor = None

    def process_item(self, i, item):
        if not self.is_running:
            return

        input_path = item['path']
        filename = os.path.basename(input_path)
        
        # Determine output path
        if self.custom_output_dir:
             output_dir = self.custom_output_dir
        else:
            directory = os.path.dirname(input_path)
            output_dir = os.path.join(directory, "output")
        
        try:
            os.makedirs(output_dir, exist_ok=True)
            output_path = os.path.join(output_dir, filename)
            
            # Logic:
            # If target_size_mb > 0, we try iterative strategies.
            strategies = []
            
            # Always start with user's selected settings
            strategies.append({
                "level": self.compression_level, 
                "downsample": self.downsample, 
                "extreme": False
            })
            
            if self.target_size_mb > 0:
                target_bytes = self.target_size_mb * 1024 * 1024
                
                if self.compression_level != 2:
                    strategies.append({"level": 2, "downsample": False, "extreme": False})
                    
                if not self.downsample:
                    strategies.append({"level": 2, "downsample": True, "extreme": False})
                    
                strategies.append({"level": 2, "downsample": True, "extreme": True})
            else:
                target_bytes = 0

            final_success = False
            final_msg = ""
            final_orig = 0
            final_new = 0

            for strategy in strategies:
                if not self.is_running: break
                
                s_level = strategy["level"]
                s_down = strategy["downsample"]
                s_extr = strategy["extreme"]
                
                # We always overwrite output_path for the next attempt
                suc, msg, orig, new = compress_pdf(input_path, output_path, level=s_level, downsample=s_down, extreme=s_extr)
                
                if suc:
                    final_success = True
                    final_msg = msg
                    final_orig = orig
                    final_new = new
                    
                    if target_bytes == 0:
                        break # One pass only
                    
                    if new <= target_bytes:
                        break # Met target!
                else:
                    final_success = False
                    final_msg = msg
                    final_orig = orig
                    break

            self.item_finished.emit(i, final_success, final_msg, final_orig, final_new)
        except Exception as e:
            self.item_finished.emit(i, False, str(e), 0, 0)

    def run(self):
        total = len(self.items)
        # Use ThreadPoolExecutor for parallel processing
        # Adjust max_workers as needed, 4 is usually a safe default for I/O + CPU mix
        max_workers = min(os.cpu_count() or 4, 4) 
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            self.executor = executor
            futures = {executor.submit(self.process_item, i, item): i for i, item in enumerate(self.items)}
            
            completed_count = 0
            for future in concurrent.futures.as_completed(futures):
                if not self.is_running:
                    executor.shutdown(wait=False, cancel_futures=True)
                    break
                
                completed_count += 1
                self.progress_update.emit(int(completed_count / total * 100))
        
        self.all_finished.emit()

    def stop(self):
        self.is_running = False
        if self.executor:
            self.executor.shutdown(wait=False, cancel_futures=True)

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("PDF壓縮工具")
        self.resize(700, 650) # Taller for new options
        self.setAcceptDrops(True) # Enable Drag and Drop
        
        # Central Widget
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setSpacing(15)

        # --- File Selection Area ---
        list_group = QGroupBox("檔案列表 (直接拖放檔案至此)") # File List (Drag & Drop here)
        list_layout = QVBoxLayout(list_group)

        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        list_layout.addWidget(self.file_list)

        # List Control Buttons
        list_btn_layout = QHBoxLayout()
        
        self.btn_add_files = QPushButton("加入檔案") 
        self.btn_add_files.clicked.connect(self.add_files)
        list_btn_layout.addWidget(self.btn_add_files)
        
        self.btn_add_folder = QPushButton("加入資料夾") 
        self.btn_add_folder.clicked.connect(self.add_folder)
        list_btn_layout.addWidget(self.btn_add_folder)
        
        self.btn_remove = QPushButton("移除選取") 
        self.btn_remove.clicked.connect(self.remove_selected)
        list_btn_layout.addWidget(self.btn_remove)
        
        self.btn_clear = QPushButton("清空列表") 
        self.btn_clear.clicked.connect(self.clear_all)
        list_btn_layout.addWidget(self.btn_clear)
        
        list_layout.addLayout(list_btn_layout)
        main_layout.addWidget(list_group)

        # --- Settings Area ---
        settings_group = QGroupBox("設定 (Settings)")
        settings_layout = QVBoxLayout(settings_group) # Changed to Vertical for more controls

        # Mode Selection
        mode_layout = QHBoxLayout()
        mode_layout.addWidget(QLabel("壓縮模式 (Mode):"))
        self.combo_level = QComboBox()
        self.combo_level.addItems(["快速壓縮 (Fast)", "標準壓縮 (Standard)", "最大壓縮 (Max)"])
        self.combo_level.setCurrentIndex(1) # Default to Standard
        self.combo_level.setToolTip("快速: 速度快但壓縮率較低\n標準: 平衡速度與體積\n最大: 盡可能縮小體積 (耗時較久)")
        mode_layout.addWidget(self.combo_level)
        
        self.chk_downsample = QCheckBox("降低圖片品質 (Downsample Images)")
        self.chk_downsample.setToolTip("若勾選，將降低圖片解析度以大幅減少檔案大小 (適合螢幕瀏覽)。\nCheck this to reduce image resolution for smaller file size (good for screen viewing).")
        mode_layout.addWidget(self.chk_downsample)
        mode_layout.addStretch()
        settings_layout.addLayout(mode_layout)

        # Target Size Selection
        target_layout = QHBoxLayout()
        self.chk_target = QCheckBox("指定目標大小 (Target Size MB):")
        self.chk_target.setToolTip("若啟用，將自動嘗試不同強度以達到目標大小。\nAutomatically tries harder compression to meet target.")
        self.chk_target.toggled.connect(self.toggle_target_spin)
        target_layout.addWidget(self.chk_target)

        self.spin_target = QDoubleSpinBox()
        self.spin_target.setRange(0.1, 100.0)
        self.spin_target.setSingleStep(0.5)
        self.spin_target.setValue(5.0)
        self.spin_target.setEnabled(False) # Disabled by default
        self.spin_target.setSuffix(" MB")
        target_layout.addWidget(self.spin_target)
        
        target_layout.addStretch()
        settings_layout.addLayout(target_layout)
        
        # Output Directory Selection
        output_layout = QHBoxLayout()
        output_layout.addWidget(QLabel("輸出路徑 (Output):"))
        self.line_output = QLineEdit()
        self.line_output.setPlaceholderText("預設：原始資料夾下的 output (Default: Source/output)")
        self.line_output.setReadOnly(True)
        output_layout.addWidget(self.line_output)
        
        self.btn_browse_output = QPushButton("選擇 (Browse)")
        self.btn_browse_output.clicked.connect(self.browse_output)
        output_layout.addWidget(self.btn_browse_output)
        
        self.btn_reset_output = QPushButton("重置 (Reset)")
        self.btn_reset_output.clicked.connect(self.reset_output)
        output_layout.addWidget(self.btn_reset_output)
        
        settings_layout.addLayout(output_layout)

        main_layout.addWidget(settings_group)

        # --- Action Area ---
        action_layout = QVBoxLayout()
        
        btn_layout = QHBoxLayout()
        self.btn_compress = QPushButton("開始壓縮 (Start Compression)")
        self.btn_compress.setObjectName("btn_action") # For styling
        self.btn_compress.clicked.connect(self.start_compression)
        btn_layout.addWidget(self.btn_compress)
        
        self.btn_cancel = QPushButton("取消 (Cancel)")
        self.btn_cancel.setObjectName("btn_cancel")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_compression)
        btn_layout.addWidget(self.btn_cancel)
        
        action_layout.addLayout(btn_layout)

        # Apply Modern Styles
        self.setStyleSheet("""
            QWidget {
                font-family: 'Segoe UI', sans-serif;
                font-size: 14px;
            }
            QGroupBox {
                font-weight: bold;
                border: 1px solid #ccc;
                border-radius: 6px;
                margin-top: 6px;
                padding-top: 10px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 3px;
            }
            QPushButton {
                padding: 6px 12px;
                border: 1px solid #bbb;
                border-radius: 4px;
                background-color: #f0f0f0;
            }
            QPushButton:hover {
                background-color: #e0e0e0;
            }
            QPushButton#btn_action {
                background-color: #0078d7;
                color: white;
                font-weight: bold;
                padding: 10px;
                font-size: 16px;
                border: none;
            }
            QPushButton#btn_action:hover {
                background-color: #0063b1;
            }
            QPushButton#btn_action:disabled {
                background-color: #cccccc;
            }
            QPushButton#btn_cancel {
                background-color: #d9534f;
                color: white;
                font-weight: bold;
                padding: 10px;
                font-size: 16px;
                border: none;
            }
            QPushButton#btn_cancel:hover {
                background-color: #c9302c;
            }
            QPushButton#btn_cancel:disabled {
                background-color: #e0e0e0;
                color: #aaa;
            }
            QProgressBar {
                border: 1px solid #bbb;
                border-radius: 4px;
                text-align: center;
            }
            QProgressBar::chunk {
                background-color: #0078d7;
            }
            QListWidget {
                border: 1px solid #ccc;
                border-radius: 4px;
            }
            QLineEdit {
                padding: 4px;
                border: 1px solid #ccc;
                border-radius: 4px;
            }
        """)

        # Progress
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        action_layout.addWidget(self.progress_bar)
        
        status_layout = QHBoxLayout()
        self.status_label = QLabel("就緒 (Ready)")
        status_layout.addWidget(self.status_label)
        
        status_layout.addStretch()
        
        self.btn_open_output = QPushButton("開啟輸出資料夾")
        self.btn_open_output.setEnabled(False) # Default disabled
        self.btn_open_output.clicked.connect(self.open_last_output_folder)
        status_layout.addWidget(self.btn_open_output)

        action_layout.addLayout(status_layout)
        main_layout.addLayout(action_layout)

        # Copyright Label
        self.copyright_label = QLabel("Copyright © Liyuchiutiger Gongminshen")
        self.copyright_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.copyright_label.setStyleSheet("color: gray; font-size: 10px; margin-top: 5px;")
        main_layout.addWidget(self.copyright_label)

        # Data
        self.files_data = [] 
        self.last_output_dir = None
        self.custom_output_dir = None

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        files = [u.toLocalFile() for u in event.mimeData().urls()]
        for f in files:
            if os.path.isfile(f) and f.lower().endswith('.pdf'):
                self._add_single_file(f)
            elif os.path.isdir(f):
                self._add_folder_recursive(f)

    def _add_single_file(self, path):
        if path not in [x['path'] for x in self.files_data]:
            self.files_data.append({'path': path})
            self.file_list.addItem(path)

    def _add_folder_recursive(self, folder_path):
        for root, dirs, files in os.walk(folder_path):
            # Skip output folders
            if os.path.basename(root) == "output":
                continue
            for file in files:
                if file.lower().endswith('.pdf'):
                    self._add_single_file(os.path.join(root, file))

    def add_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "選擇 PDF 檔案", "", "PDF Files (*.pdf)")
        if files:
            for f in files:
                self._add_single_file(f)

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "選擇資料夾")
        if folder:
            self._add_folder_recursive(folder)

    def remove_selected(self):
        # Need to remove items from back to front to avoid index shifting issues
        selected_items = self.file_list.selectedItems()
        if not selected_items:
            return
            
        # Map items to rows
        rows_to_remove = sorted([self.file_list.row(item) for item in selected_items], reverse=True)
        
        for row in rows_to_remove:
            self.file_list.takeItem(row)
            self.files_data.pop(row)

    def clear_all(self):
        self.file_list.clear()
        self.files_data = []

    def browse_output(self):
        folder = QFileDialog.getExistingDirectory(self, "選擇輸出資料夾 (Select Output Folder)")
        if folder:
            self.custom_output_dir = folder
            self.line_output.setText(folder)

    def reset_output(self):
        self.custom_output_dir = None
        self.line_output.clear()

    def cancel_compression(self):
        if hasattr(self, 'thread') and self.thread.isRunning():
            self.thread.stop()
            self.status_label.setText("正在取消... (Cancelling...)")
            self.btn_cancel.setEnabled(False)

    def toggle_target_spin(self, checked):
        self.spin_target.setEnabled(checked)

    def start_compression(self):
        if not self.files_data:
            QMessageBox.warning(self, "提示", "請先加入檔案！ (Please add files first!)") 
            return

        self.toggle_interface(False)
        self.progress_bar.setValue(0)
        self.status_label.setText("正在壓縮... (Compressing...)")
        self.btn_open_output.setEnabled(False)
        self.btn_cancel.setEnabled(True) # Enable Cancel
        self.last_output_dir = None # Reset

        # Get Compression Level
        # 0: Fast, 1: Standard, 2: Max
        level = self.combo_level.currentIndex()
        downsample = self.chk_downsample.isChecked()
        
        target_size = 0
        if self.chk_target.isChecked():
            target_size = self.spin_target.value()

        self.thread = WorkerThread(self.files_data, level, downsample, target_size, self.custom_output_dir)
        self.thread.progress_update.connect(self.progress_bar.setValue)
        self.thread.item_finished.connect(self.on_item_finished)
        self.thread.all_finished.connect(self.on_all_finished)
        self.thread.start()

    def toggle_interface(self, enabled):
        self.btn_add_files.setEnabled(enabled)
        self.btn_add_folder.setEnabled(enabled)
        self.btn_remove.setEnabled(enabled)
        self.btn_clear.setEnabled(enabled)
        self.btn_compress.setEnabled(enabled)
        self.combo_level.setEnabled(enabled)
        self.chk_downsample.setEnabled(enabled)
        self.chk_target.setEnabled(enabled)
        self.spin_target.setEnabled(enabled and self.chk_target.isChecked())
        self.file_list.setEnabled(enabled)
        self.btn_browse_output.setEnabled(enabled)
        self.btn_reset_output.setEnabled(enabled)
        
        # Cancel button is inverse
        self.btn_cancel.setEnabled(not enabled)

    def format_size(self, size_bytes):
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} KB"
        else:
            return f"{size_bytes / (1024 * 1024):.1f} MB"

    def on_item_finished(self, index, success, message, orig_size, new_size):
        item = self.file_list.item(index)
        original_path = self.files_data[index]['path']
        
        if success:
            str_orig = self.format_size(orig_size)
            str_new = self.format_size(new_size)
            item.setText(f"[完成 Done] {original_path} ({str_orig} -> {str_new})") 
            item.setForeground(Qt.GlobalColor.darkGreen)
            
            # Store output dir for "Open Folder" button logic
            # We assume the last successful compression's output dir is relevant
            directory = os.path.dirname(original_path)
            self.last_output_dir = os.path.join(directory, "output")
        else:
            item.setText(f"[失敗 Failed] {original_path} - {message}") 
            item.setForeground(Qt.GlobalColor.red)

    def on_all_finished(self):
        self.status_label.setText("壓縮完成！ (Completed!)")
        self.toggle_interface(True)
        
        if self.last_output_dir and os.path.exists(self.last_output_dir):
            self.btn_open_output.setEnabled(True)
        
        QMessageBox.information(self, "完成", "所有任務已完成。\nAll tasks completed.")

    def open_last_output_folder(self):
        if self.last_output_dir and os.path.exists(self.last_output_dir):
            if platform.system() == "Windows":
                os.startfile(self.last_output_dir)
            elif platform.system() == "Darwin":  # macOS
                subprocess.call(["open", self.last_output_dir])
            else:  # Linux
                subprocess.call(["xdg-open", self.last_output_dir])
        else:
            QMessageBox.warning(self, "錯誤", "找不到輸出資料夾。\nOutput folder not found.")

if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
