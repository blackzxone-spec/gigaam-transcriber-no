#!/usr/bin/env python3
"""GigaAM Transcriber — native GTK4/Libadwaita GUI over audio_pipeline.py."""
import os
import subprocess
import sys
import threading
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

sys.path.insert(0, str(Path(__file__).parent))
import audio_pipeline

STAGE_LABELS = {
    "extracting": "Извлечение MP3…",
    "converting": "Конвертация в WAV 16 кГц…",
    "splitting": "Разбиение на фрагменты…",
    "transcribing": "Распознавание GigaAM-v4…",
    "writing": "Запись файлов…",
}

APP_ID = "ru.gigaam.transcriber"


class TranscriberWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="GigaAM Transcriber", default_width=760, default_height=640)
        self.set_content(self._build_ui())
        self._install_drop_target()
        self._worker = None
        self._result = None

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16,
                       margin_bottom=16, margin_start=16, margin_end=16)

        header = Adw.HeaderBar()
        title = Adw.WindowTitle(title="GigaAM Transcriber", subtitle="Расшифровка через GigaAM-v4")
        header.set_title_widget(title)

        # --- input file row ---
        self.file_label = Gtk.Label(xalign=0, label="Файл не выбран", wrap=True)
        self.file_label.add_css_class("dim-label")
        pick_btn = Gtk.Button(label="Выбрать файл…", halign=Gtk.Align.END)
        pick_btn.connect("clicked", self.on_pick_file)
        file_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        file_row.append(self.file_label)
        file_row.append(pick_btn)
        self.file_row = file_row

        # --- output folder row ---
        self.folder_label = Gtk.Label(xalign=0, label="Папка: папка исходного файла", wrap=True)
        self.folder_label.add_css_class("dim-label")
        folder_btn = Gtk.Button(label="Выбрать папку…", halign=Gtk.Align.END)
        folder_btn.connect("clicked", self.on_pick_folder)
        folder_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        folder_row.append(self.folder_label)
        folder_row.append(folder_btn)

        # --- format checkboxes ---
        self.chk_txt = Gtk.CheckButton(label="TXT (чистый текст)")
        self.chk_txt.set_active(True)
        self.chk_md = Gtk.CheckButton(label="Markdown (с метаданными)")
        self.chk_md.set_active(True)
        self.chk_mp3 = Gtk.CheckButton(label="MP3 (извлечённое аудио)")
        self.chk_mp3.set_active(True)
        fmt_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        fmt_box.append(self.chk_txt)
        fmt_box.append(self.chk_md)
        fmt_box.append(self.chk_mp3)

        # --- start button + progress ---
        self.start_btn = Gtk.Button(label="Начать обработку", halign=Gtk.Align.CENTER)
        self.start_btn.add_css_class("suggested-action")
        self.start_btn.add_css_class("pill")
        self.start_btn.connect("clicked", self.on_start)
        self.progress = Gtk.ProgressBar()
        self.progress.set_fraction(0.0)
        self.status_label = Gtk.Label(xalign=0, label="Готов к работе")
        self.status_label.add_css_class("dim-label")

        # --- log area ---
        log_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        log_title = Gtk.Label(xalign=0, label="Журнал:")
        log_title.add_css_class("heading")
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_monospace(True)
        self.log_view.add_css_class("card")
        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_min_content_height(120)
        log_scroll.set_max_content_height(160)
        log_scroll.set_child(self.log_view)
        log_box.append(log_title)
        log_box.append(log_scroll)

        # --- result area ---
        res_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        res_title = Gtk.Label(xalign=0, label="Распознанный текст:")
        res_title.add_css_class("heading")
        self.result_view = Gtk.TextView()
        self.result_view.set_editable(False)
        self.result_view.set_cursor_visible(False)
        self.result_view.add_css_class("card")
        result_scroll = Gtk.ScrolledWindow()
        result_scroll.set_min_content_height(120)
        result_scroll.set_max_content_height(200)
        result_scroll.set_child(self.result_view)
        res_box.append(res_title)
        res_box.append(result_scroll)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.copy_btn = Gtk.Button(label="Копировать в буфер")
        self.copy_btn.connect("clicked", self.on_copy)
        self.open_btn = Gtk.Button(label="Открыть папку результата")
        self.open_btn.connect("clicked", self.on_open_folder)
        btn_row.append(self.copy_btn)
        btn_row.append(self.open_btn)
        btn_row.set_halign(Gtk.Align.END)

        root.append(header)
        root.append(file_row)
        root.append(folder_row)
        root.append(fmt_box)
        root.append(self.start_btn)
        root.append(self.progress)
        root.append(self.status_label)
        root.append(log_box)
        root.append(res_box)
        root.append(btn_row)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(root)
        return scrolled

    # ---------- drag & drop ----------
    def _install_drop_target(self):
        from gi.repository import Gdk
        target = Gtk.DropTarget.new(str, Gdk.DragAction.COPY)
        target.connect("drop", self.on_drop)
        self.add_controller(target)

    def on_drop(self, target, value, x, y):
        uri_list = value if isinstance(value, str) else ""
        for line in uri_list.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            path = self._uri_to_path(line)
            if path and Path(path).is_file():
                ext = Path(path).suffix.lower()
                if ext in (".mp4", ".mp3"):
                    self.set_input_file(path)
                    return True
                self.log(f"Неподдерживаемый формат: {ext} — нужен .mp4 или .mp3")
        return False

    @staticmethod
    def _uri_to_path(uri):
        try:
            if uri.startswith("file://"):
                from urllib.parse import unquote, urlparse
                return unquote(urlparse(uri).path)
            if os.path.exists(uri):
                return uri
        except Exception:
            pass
        return None

    # ---------- file/folder pickers ----------
    def on_pick_file(self, btn):
        dlg = Gtk.FileDialog()
        filt = Gtk.FileFilter()
        filt.set_name("Audio/Video (*.mp4, *.mp3)")
        filt.add_pattern("*.mp4")
        filt.add_pattern("*.mp3")
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(filt)
        dlg.set_filters(store)
        dlg.open(self, None, self.on_file_chosen)

    def on_file_chosen(self, dialog, result):
        try:
            f = dialog.open_finish(result)
        except Exception:
            return
        if f is None:
            return
        path = f.get_path()
        if path:
            self.set_input_file(path)

    def on_pick_folder(self, btn):
        dlg = Gtk.FileDialog()
        dlg.select_folder(self, None, self.on_folder_chosen)

    def on_folder_chosen(self, dialog, result):
        try:
            f = dialog.select_folder_finish(result)
        except Exception:
            return
        if f is None:
            return
        path = f.get_path()
        if path:
            self.out_dir = path
            self.folder_label.set_text(f"Папка: {path}")

    def set_input_file(self, path):
        p = Path(path)
        self.input_path = str(p)
        self.out_dir = None
        self.file_label.set_text(f"Файл: {p}")
        self.folder_label.set_text("Папка: папка исходного файла")
        self.result_view.get_buffer().set_text("")
        self.status_label.set_text("Готов к работе")
        self.log(f"Выбран файл: {p}")

    # ---------- processing ----------
    def on_start(self, btn):
        if not getattr(self, "input_path", None):
            self.log("Сначала выберите исходный файл (.mp4 или .mp3).")
            return
        if not (self.chk_txt.get_active() or self.chk_md.get_active() or self.chk_mp3.get_active()):
            self.log("Выберите хотя бы один выходной формат.")
            return
        if self._worker and self._worker.is_alive():
            return
        self.start_btn.set_sensitive(False)
        self.copy_btn.set_sensitive(False)
        self.open_btn.set_sensitive(False)
        self.progress.set_fraction(0.0)
        self.status_label.set_text("Подготовка…")
        self.log("— Начало обработки —")
        self.result_view.get_buffer().set_text("")
        src = self.input_path
        out_dir = getattr(self, "out_dir", None)
        write_txt = self.chk_txt.get_active()
        write_md = self.chk_md.get_active()
        keep_mp3 = self.chk_mp3.get_active()

        def worker():
            try:
                result = audio_pipeline.process(
                    src, out_dir=out_dir, progress=self._progress_cb,
                    write_txt=write_txt, write_md=write_md, keep_mp3=keep_mp3,
                )
                GLib.idle_add(self._on_done, result)
            except Exception as e:
                GLib.idle_add(self._on_error, str(e))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _progress_cb(self, stage, frac):
        GLib.idle_add(self._on_progress, stage, frac)

    def _on_progress(self, stage, frac):
        self.progress.set_fraction(frac)
        label = STAGE_LABELS.get(stage, stage)
        self.status_label.set_text(f"{label} {frac*100:.0f}%")
        return False

    def _on_done(self, result):
        self._result = result
        self.progress.set_fraction(1.0)
        self.status_label.set_text("Готово")
        self.start_btn.set_sensitive(True)
        self.copy_btn.set_sensitive(bool(result["text"]))
        self.open_btn.set_sensitive(True)
        self.result_view.get_buffer().set_text(result["text"] or "(пустой текст)")
        files = [k for k in ("txt", "md", "mp3") if result.get(k)]
        self.log(f"Готово: {result['duration']:.1f}с, фрагментов: {result['fragments']}")
        for k in files:
            self.log(f"  → {result[k]}")
        return False

    def _on_error(self, msg):
        self.status_label.set_text("Ошибка")
        self.start_btn.set_sensitive(True)
        self.log(f"ОШИБКА: {msg}")
        return False

    # ---------- actions ----------
    def on_copy(self, btn):
        text = self.result_view.get_buffer().get_text(
            self.result_view.get_buffer().get_start_iter(),
            self.result_view.get_buffer().get_end_iter(),
            False)
        if not text.strip():
            self.log("Нет текста для копирования.")
            return
        try:
            subprocess.run(["wl-copy"], input=text.encode(), check=True)
            self.log(f"Скопировано в буфер обмена ({len(text)} символов)")
        except Exception as e:
            self.log(f"wl-copy не сработал: {e} — попробуйте Ctrl+C")

    def on_open_folder(self, btn):
        if not self._result:
            return
        out = Path(self._result["txt"] or self._result["md"] or self._result["mp3"]).parent
        subprocess.Popen(["xdg-open", str(out)])
        self.log(f"Открыта папка: {out}")

    # ---------- helpers ----------
    def log(self, msg):
        GLib.idle_add(self._append_log, msg)

    def _append_log(self, msg):
        buf = self.log_view.get_buffer()
        end = buf.get_end_iter()
        buf.insert(end, f"{msg}\n")
        adj = self.log_view.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False


class TranscriberApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        win = getattr(self, "_win", None)
        if not isinstance(win, TranscriberWindow) or not win.get_visible():
            win = TranscriberWindow(self)
            self._win = win
        win.present()


def main():
    app = TranscriberApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
