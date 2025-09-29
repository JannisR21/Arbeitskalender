import sys
import os
import json
import sqlite3
import datetime
import re
from functools import partial

from PySide6.QtGui import QIcon, QColor, QRegularExpressionValidator, QIntValidator, QPageSize, QPageLayout, QPainter
from PySide6.QtCore import (
    Qt, QRegularExpression, Signal, QPoint, QMarginsF, QRectF, QTimer, QCoreApplication
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTableWidget, QTableWidgetItem, QComboBox, QInputDialog,
    QLabel, QMessageBox, QDialog, QSpinBox, QTabWidget, QLineEdit, QListView,
    QHeaderView, QSizePolicy, QMenuBar, QTextEdit, QDialogButtonBox, QScrollArea,
    QAbstractScrollArea, QFileDialog
)

from PySide6.QtPrintSupport import QPrinter, QPrintDialog


# ---------------- Konfiguration / Pfade ----------------
def base_dir() -> str:
    if getattr(sys, 'frozen', False):
        return os.path.abspath(os.path.dirname(sys.executable))
    return os.path.abspath(os.path.dirname(__file__))

def load_config() -> dict:
    cfg_path = os.path.join(base_dir(), "config.json")
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

CFG = load_config()
DB_PATH = CFG.get("db_path") or os.path.join(base_dir(), "kalender.db")

# ---------------- Konstanten ----------------
STATUS = ["Arbeit", "Urlaub", "Krank", "Rückfeier"]
STATUS_COLOR = {
    "Arbeit": "#90EE90",
    "Urlaub": "#87CEEB",
    "Krank": "#FF6B6B",
    "Rückfeier": "#FFD700",
    "Bereitschaft Ja": "#d9d9d9",
    "Bereitschaft Nein": "#d9d9d9"
}
WEEKEND_STATUS = ["Bereitschaft Ja", "Bereitschaft Nein"]
TAGE_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
TAGE_LANG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]

DEFAULT_RUECKFEIER_HHMM = "08:15"   # 495 Minuten
DEFAULT_PAUSE_MIN = 30

# --- Arbeitszeit-Policy ---
# Wenn True, wird die Pause NICHT von der Arbeitszeit abgezogen (zählt als Arbeitszeit)
PAUSE_ZAEHLT_ALS_ARBEITSZEIT = True

# Spaltenindizes
# 0..6 Tage; 7=Arbeitszeiten; 8=Monat; 9=Urlaub(Rest); 10..13 Kennzahlen
COL_URLAUB_REST = 9


# ---------------- Kalender-/Datumshelfer ----------------
def last_iso_week(year: int) -> int:
    return datetime.date(year, 12, 28).isocalendar()[1]

def get_kw_daten(jahr, kw):
    kw_max = last_iso_week(jahr)
    kw = max(1, min(kw, kw_max))
    start = datetime.date.fromisocalendar(jahr, kw, 1)
    tage = []
    for i in range(7):
        tag = start + datetime.timedelta(days=i)
        tage.append(f"{TAGE_DE[i]} ({tag.day:02d}.{tag.month:02d}.)")
    return tage, start

def iso_date(jahr: int, kw: int, tag: int) -> datetime.date:
    return datetime.date.fromisocalendar(jahr, kw, tag)


# ---------------- Zeit-/Dauer-Konvertierungen ----------------
def parse_hhmm_to_minutes(hhmm: str) -> int:
    if not hhmm:
        return 0
    s = hhmm.strip()
    if not s or s == "00:00":
        return 0
    if ":" not in s:
        return 0
    h, m = s.split(":", 1)
    try:
        h = int(h)
        m = int(m)
    except Exception:
        return 0
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return 0
    return h * 60 + m

def minutes_to_hhmm(total_min: int) -> str:
    sign = "-" if total_min < 0 else ""
    total_min = abs(total_min)
    h, m = divmod(total_min, 60)
    return f"{sign}{h:02d}:{m:02d}"

def parse_decimal_hours(text: str) -> int:
    if not text:
        return 0
    s = text.strip().replace(" ", "")
    s = s.replace(",", ".")
    try:
        hours = float(s)
    except ValueError:
        return 0
    neg = hours < 0
    hours = abs(hours)
    total_min = int(round(hours * 60))
    return -total_min if neg else total_min

def minutes_to_decimal_str(mins: int, places: int = 2) -> str:
    sign = "-" if mins < 0 else ""
    h = abs(mins) / 60.0
    s = f"{h:.{places}f}".replace(".", ",")
    return f"{sign}{s}"

def _parse_mixed_hours_to_float(text: str):
    if text is None:
        return None
    s = text.strip().lower()
    if not s:
        return 0.0
    s = s.replace("h", " ")
    s = s.replace(",", ".")
    neg = False
    if s.startswith("-"):
        neg = True
        s = s[1:].strip()
    parts = [p for p in s.split() if p]
    total = 0.0
    for part in parts:
        if "/" in part:
            try:
                n, d = part.split("/", 1)
                total += float(n) / float(d)
            except Exception:
                return None
        else:
            try:
                total += float(part)
            except Exception:
                return None
    return -total if neg else total

def parse_duration_input(text: str) -> int:
    if not text or text.strip() == "":
        return 0
    t = text.strip()
    if ":" in t:
        try:
            return parse_hhmm_to_minutes(t)
        except Exception:
            return 0
    h_float = _parse_mixed_hours_to_float(t)
    if h_float is not None:
        return int(round(h_float * 60))
    try:
        return max(0, int(t))
    except ValueError:
        return 0


# ---------------- Eingabefelder ----------------
class TimeLineEdit(QLineEdit):
    LAX_RE = QRegularExpression(r"^$|^([01]?\d|2[0-3])(?::[0-5]?\d?)?$")
    FULL_RE = QRegularExpression(r"^([01]?\d|2[0-3]):[0-5]\d$")

    def __init__(self, placeholder="HH:MM", parent=None):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setValidator(QRegularExpressionValidator(self.LAX_RE, self))
        self.setMaxLength(5)
        self.editingFinished.connect(self._normalize_to_full)

    def _normalize_to_full(self):
        txt = self.text().strip()
        if not txt:
            return
        if ":" in txt:
            h, m = txt.split(":", 1)
        else:
            h, m = txt, None
        if h.isdigit():
            h = f"{int(h):02d}"
        else:
            return
        if m is None or m == "":
            m = "00"
        elif m.isdigit():
            m = f"{int(m):02d}"
        else:
            return
        new_txt = f"{h}:{m}"
        if new_txt != self.text():
            self.blockSignals(True)
            self.setText(new_txt)
            self.blockSignals(False)

    def get_hhmm(self):
        txt = self.text().strip()
        if self.FULL_RE.match(txt).hasMatch():
            h, m = txt.split(":")
            return f"{int(h):02d}:{int(m):02d}"
        return None

    def set_hhmm(self, value):
        self.setText(value or "")

    def get_minutes(self):
        txt = self.get_hhmm()
        return parse_hhmm_to_minutes(txt) if txt else 0

    def set_minutes(self, minutes: int):
        self.setText(minutes_to_hhmm(minutes) if minutes and minutes > 0 else "")

class DurationLineEdit(QLineEdit):
    def __init__(self, placeholder="h dezimal/Bruch oder HH:MM", parent=None):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setMaxLength(20)

    def get_minutes(self) -> int:
        return parse_duration_input(self.text())

    def set_minutes(self, minutes: int):
        if minutes and minutes != 0:
            self.setText(minutes_to_decimal_str(minutes))
        else:
            self.setText("")

class MinutesLineEdit(QLineEdit):
    def __init__(self, placeholder="Minuten", parent=None):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setValidator(QIntValidator(0, 10000, self))
        self.setMaxLength(5)

    def get_minutes(self) -> int:
        txt = self.text().strip()
        if txt == "":
            return 0
        try:
            return max(0, int(txt))
        except ValueError:
            return 0

    def set_minutes(self, minutes: int):
        if minutes and minutes > 0:
            self.setText(str(int(minutes)))
        else:
            self.setText("")

class ResponsiveComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        view = QListView(self)
        view.setTextElideMode(Qt.ElideNone)
        view.setUniformItemSizes(True)
        self.setView(view)
        self.setStyleSheet("QComboBox { combobox-popup: 1; }")

    def showPopup(self):
        fm = self.view().fontMetrics()
        max_text_w = 0
        for i in range(self.count()):
            max_text_w = max(max_text_w, fm.horizontalAdvance(self.itemText(i)))
        extra = 64
        min_w = max(self.width(), max_text_w + extra)
        self.view().setMinimumWidth(min_w)
        super().showPopup()


# ---------------- Datenbank-Hilfen ----------------
def ensure_urlaub_kontingent_table(cursor):
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS urlaub_kontingent (
            mitarbeiter TEXT NOT NULL,
            jahr INTEGER NOT NULL,
            tage INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (mitarbeiter, jahr)
        )
    ''')


# ---------------- About/Lizenzen ----------------
class AboutLicensesDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Über / Lizenzen")
        self.resize(760, 520)

        # Scrollbarer Inhalt
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)

        info = QLabel(
            "<b>Arbeitskalender</b><br>"
            "Dieses Programm verwendet <b>PySide6</b> (Qt for Python) und <b>Qt</b> unter der <b>LGPLv3</b>.<br>"
            "Die Bibliotheken werden <b>dynamisch</b> eingebunden. Keine Änderungen an den Qt/ PySide6-Bibliotheken.<br>"
            "Lizenztexte finden Sie im Ordner <code>licenses/</code> neben dem Programm."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText(
            "Rechtliche Hinweise (Kurzfassung):\n"
            "- PySide6/Qt werden unter der LGPLv3 bereitgestellt.\n"
            "- Dieses Programm nutzt die Bibliotheken unverändert und bindet sie dynamisch ein.\n"
            "- Die LGPLv3 erlaubt kommerzielle und unentgeltliche Weitergabe, sofern die Bedingungen erfüllt sind.\n"
            "- Quelle der LGPLv3: https://www.gnu.org/licenses/lgpl-3.0.html\n\n"
            "Dieses Programm selbst ist proprietär. Der Quellcode dieses Programms muss nicht offengelegt werden.\n"
            "Weitere Lizenzhinweise siehe Ordner licenses/."
        )
        layout.addWidget(text)

        btn = QPushButton("Schließen")
        btn.clicked.connect(self.close)
        layout.addWidget(btn)

        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.addWidget(scroll)


class TageszeitenDialog(QDialog):
    """
    - Arbeit: Beginn/Ende/Pause + Rückfeier genutzt (Auto, falls leer)
    - Rückfeier: Rückfeier (Dezimal/Bruch oder HH:MM) (Volltag)
    - Bereitschaft Ja: Bereitschaft (Guthaben, Sa/So, Minuten)
    - Urlaub/Krank/Bereitschaft Nein: keine Eingabe
    """
    def __init__(self, mitarbeiter, jahr, kw, tag, cursor, parent=None):
        super().__init__(parent)
        self.mitarbeiter = mitarbeiter
        self.jahr = jahr
        self.kw = kw
        self.tag = tag  # 1..7
        self.cursor = cursor
        datum = iso_date(jahr, kw, tag)
        self.setWindowTitle(f"{mitarbeiter} - {TAGE_LANG[tag-1]} {datum.strftime('(%d.%m.%Y)')}")

        # Scrollbarer Body
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)

        self.lbl_start = QLabel("Arbeitsbeginn (HH:MM)")
        self.start_time = TimeLineEdit()

        self.lbl_end = QLabel("Arbeitsende (HH:MM)")
        self.end_time = TimeLineEdit()

        self.lbl_pause = QLabel("Pause (Minuten)")
        self.pause_edit = MinutesLineEdit("Minuten")

        self.lbl_rueck = QLabel("Rückfeier (h dezimal/Bruch oder HH:MM)")
        self.rueckfeier_time = DurationLineEdit()

        self.lbl_bereitschaft = QLabel("Bereitschaft (Guthaben, Sa/So, Minuten)")
        self.bereitschaft_edit = MinutesLineEdit("Minuten")

        self.lbl_rueck_nutz = QLabel("Rückfeier genutzt (h dezimal/Bruch oder HH:MM) – nur bei Arbeit")
        self.rueckfeier_nutz_edit = DurationLineEdit()

        for w in (self.lbl_start, self.start_time,
                  self.lbl_end, self.end_time,
                  self.lbl_pause, self.pause_edit,
                  self.lbl_rueck, self.rueckfeier_time,
                  self.lbl_bereitschaft, self.bereitschaft_edit,
                  self.lbl_rueck_nutz, self.rueckfeier_nutz_edit):
            layout.addWidget(w)

        btn_layout = QHBoxLayout()
        save_btn = QPushButton("Speichern")
        save_btn.clicked.connect(self.speichern)
        back_btn = QPushButton("Zurück")
        back_btn.clicked.connect(self.close)
        btn_layout.addWidget(save_btn)
        btn_layout.addWidget(back_btn)
        layout.addLayout(btn_layout)

        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.addWidget(scroll)

        self.resize(520, 520)
        self.setSizeGripEnabled(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.laden()

    def _apply_mode(self, status: str):
        def show(widgets, visible: bool):
            for w in widgets:
                w.setVisible(visible)
                w.setEnabled(visible)

        show([self.lbl_start, self.start_time,
              self.lbl_end, self.end_time,
              self.lbl_pause, self.pause_edit,
              self.lbl_rueck, self.rueckfeier_time,
              self.lbl_bereitschaft, self.bereitschaft_edit,
              self.lbl_rueck_nutz, self.rueckfeier_nutz_edit], False)

        if status == "Arbeit":
            show([self.lbl_start, self.start_time,
                  self.lbl_end, self.end_time,
                  self.lbl_pause, self.pause_edit,
                  self.lbl_rueck_nutz, self.rueckfeier_nutz_edit], True)
        elif status == "Rückfeier":
            show([self.lbl_rueck, self.rueckfeier_time], True)
        elif status == "Bereitschaft Ja":
            show([self.lbl_bereitschaft, self.bereitschaft_edit], True)

    def laden(self):
        self.cursor.execute('''
            SELECT status, arbeitsbeginn, arbeitsende, pause_min, rueckfeier, bereitschaft_min, rueckfeier_nutz_min
            FROM kalender
            WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
        ''', (self.mitarbeiter, self.jahr, self.kw, self.tag))
        result = self.cursor.fetchone()

        if result:
            status, arbeitsbeginn, arbeitsende, pause_min, rueckfeier, bereitschaft_min, rueckfeier_nutz_min = result
        else:
            status, arbeitsbeginn, arbeitsende, pause_min, rueckfeier, bereitschaft_min, rueckfeier_nutz_min = \
                ("Arbeit", None, None, 0, None, 0, 0)

        if (status or "") == "Arbeit" and not (pause_min or 0):
            pause_min = DEFAULT_PAUSE_MIN

        if (status or "") == "Rückfeier":
            mins = parse_hhmm_to_minutes((rueckfeier or DEFAULT_RUECKFEIER_HHMM))
            self.rueckfeier_time.set_minutes(mins)
        else:
            self.rueckfeier_time.setText("")

        self.start_time.set_hhmm(arbeitsbeginn)
        self.end_time.set_hhmm(arbeitsende)
        self.pause_edit.set_minutes(pause_min if pause_min is not None else 0)
        self.bereitschaft_edit.set_minutes(bereitschaft_min if bereitschaft_min is not None else 0)
        self.rueckfeier_nutz_edit.set_minutes(int(rueckfeier_nutz_min or 0))
        self._apply_mode(status or "")

    def speichern(self):
        self.cursor.execute('''
            SELECT status FROM kalender
            WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
        ''', (self.mitarbeiter, self.jahr, self.kw, self.tag))
        row = self.cursor.fetchone()
        status = (row[0] if row else "") or ""

        self.cursor.execute('''
            SELECT arbeitsbeginn, arbeitsende, pause_min, rueckfeier, bereitschaft_min, rueckfeier_nutz_min
            FROM kalender
            WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
        ''', (self.mitarbeiter, self.jahr, self.kw, self.tag))
        old = self.cursor.fetchone() or (None, None, 0, None, 0, 0)
        old_ab, old_ae, old_pause, old_rueck, old_bmin, old_rueck_nutz = old

        ab, ae, pause, rueck, bmin, rueck_nutz = old_ab, old_ae, old_pause, old_rueck, old_bmin, old_rueck_nutz

        if status == "Arbeit":
            ab = self.start_time.get_hhmm()
            ae = self.end_time.get_hhmm()
            pause = self.pause_edit.get_minutes()
            if pause == 0:
                pause = DEFAULT_PAUSE_MIN

            # manuelle Eingabe hat Vorrang
            rueck_nutz = self.rueckfeier_nutz_edit.get_minutes()

            # Auto nur, wenn leer/0 und Zeiten vorhanden
            if (rueck_nutz == 0) and ab and ae:
                try:
                    d = iso_date(self.jahr, self.kw, self.tag)
                    wday = d.isoweekday()  # 1..7
                    schwelle = {1: 495, 2: 495, 3: 495, 4: 495, 5: 360}.get(wday, 0)
                    if schwelle > 0:
                        start_dt = datetime.datetime.strptime(ab, "%H:%M")
                        end_dt = datetime.datetime.strptime(ae, "%H:%M")
                        arbeits_min = max(0, int((end_dt - start_dt).total_seconds() / 60))
                        if not PAUSE_ZAEHLT_ALS_ARBEITSZEIT:
                            arbeits_min -= (pause or 0)
                        auto_min = max(0, schwelle - arbeits_min)
                        if auto_min > 0:
                            rueck_nutz = auto_min
                            self.rueckfeier_nutz_edit.set_minutes(auto_min)  # im Feld sichtbar (dezimal)
                except Exception:
                    pass

        elif status == "Rückfeier":
            mins = self.rueckfeier_time.get_minutes()
            if mins <= 0:
                mins = parse_hhmm_to_minutes(DEFAULT_RUECKFEIER_HHMM)
            rueck = minutes_to_hhmm(mins)
            rueck_nutz = 0
            ab, ae, pause = None, None, 0
            bmin = 0

        elif status == "Bereitschaft Ja":
            bmin = self.bereitschaft_edit.get_minutes()

        self.cursor.execute('''
            UPDATE kalender
            SET arbeitsbeginn=?, arbeitsende=?, pause_min=?, rueckfeier=?, bereitschaft_min=?, rueckfeier_nutz_min=?
            WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
        ''', (ab, ae, pause, rueck, bmin, rueck_nutz, self.mitarbeiter, self.jahr, self.kw, self.tag))
        self.cursor.connection.commit()
        self.close()


# ---------------- Urlaub-Dialog ----------------
class UrlaubDialog(QDialog):
    def __init__(self, mitarbeiter: str, jahr: int, cursor: sqlite3.Cursor, parent=None):
        super().__init__(parent)
        self.mitarbeiter = mitarbeiter
        self.jahr = jahr
        self.cursor = cursor
        self.setWindowTitle(f"Urlaub – {mitarbeiter} – {jahr}")

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)

        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)

        self.spin = QSpinBox()
        self.spin.setRange(0, 365)
        self.spin.setSingleStep(1)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Kontingent (Tage):"))
        row1.addWidget(self.spin, 1)

        self.lbl_verbraucht = QLabel("Verbraucht: 0")
        self.lbl_rest = QLabel("Rest: 0")

        row2 = QHBoxLayout()
        row2.addWidget(self.lbl_verbraucht, 1)
        row2.addWidget(self.lbl_rest, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        layout.addWidget(self.lbl_info)
        layout.addLayout(row1)
        layout.addLayout(row2)
        layout.addWidget(buttons)

        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.addWidget(scroll)

        self.resize(420, 240)
        self.setSizeGripEnabled(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._load_values()

    def _get_kontingent(self) -> int:
        self.cursor.execute('SELECT tage FROM urlaub_kontingent WHERE mitarbeiter=? AND jahr=?',
                            (self.mitarbeiter, self.jahr))
        row = self.cursor.fetchone()
        return int(row[0]) if row else 0

    def _count_urlaub_werktage(self) -> int:
        self.cursor.execute('''
            SELECT jahr, kw, tag
            FROM kalender
            WHERE mitarbeiter=? AND jahr=? AND status='Urlaub'
        ''', (self.mitarbeiter, self.jahr))
        cnt = 0
        for (j, kw, tag) in self.cursor.fetchall():
            d = datetime.date.fromisocalendar(j, kw, tag)
            if d.isoweekday() in (1, 2, 3, 4, 5):
                cnt += 1
        return cnt

    def _update_or_insert_kontingent(self, tage: int):
        self.cursor.execute(
            'UPDATE urlaub_kontingent SET tage=? WHERE mitarbeiter=? AND jahr=?',
            (int(max(0, tage)), self.mitarbeiter, self.jahr)
        )
        if self.cursor.rowcount == 0:
            self.cursor.execute(
                'INSERT INTO urlaub_kontingent (mitarbeiter, jahr, tage) VALUES (?, ?, ?)',
                (self.mitarbeiter, self.jahr, int(max(0, tage)))
            )
        self.cursor.connection.commit()

    def _load_values(self):
        soll = self._get_kontingent()
        verbraucht = self._count_urlaub_werktage()
        rest = soll - verbraucht
        self.spin.setValue(soll)
        self.lbl_info.setText(f"<b>{self.mitarbeiter}</b> – Jahr <b>{self.jahr}</b>")
        self.lbl_verbraucht.setText(f"Verbraucht (Werktage): {verbraucht}")
        self.lbl_rest.setText(f"Rest: {rest}")

    def _save(self):
        try:
            self._update_or_insert_kontingent(self.spin.value())
        except Exception as e:
            QMessageBox.critical(self, "Fehler beim Speichern", str(e))
            return
        self.accept()


# ---------------- Wochenübersicht Drucken ----------------
class ArbeitszeitenGesamtDialog(QDialog):
    def __init__(self, mitarbeiter, jahr, kw, cursor, parent=None):
        super().__init__(parent)
        self.mitarbeiter = mitarbeiter
        self.jahr = jahr
        self.kw = kw
        self.cursor = cursor
        self.setWindowTitle(f"{mitarbeiter} - Arbeitszeiten Übersicht KW {kw}")

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)

        self.table = QTableWidget()
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(["Datum", "Tag", "Status", "Arbeitsbeginn", "Arbeitsende", "Pause (Min)", "Rückfeier (h)"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Stretch)
        hh.setMinimumSectionSize(50)  # kleiner
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.table.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)
        layout.addWidget(self.table)

        footer = QHBoxLayout()
        self.gesamt_label = QLabel("Gesamtarbeitszeit: 0,00 h")
        footer.addWidget(self.gesamt_label)
        footer.addStretch(1)

        self.btn_print = QPushButton("Drucken (A4)")
        self.btn_print.clicked.connect(self.drucken_a4)
        footer.addWidget(self.btn_print)

        close_btn = QPushButton("Schließen")
        close_btn.clicked.connect(self.close)
        footer.addWidget(close_btn)

        layout.addLayout(footer)

        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.addWidget(scroll)

        self.resize(860, 560)
        self.setSizeGripEnabled(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.laden()

    def laden(self):
        self.table.setRowCount(0)
        total_minutes = 0

        for tag in range(1, 8):
            self.cursor.execute('''
                SELECT status, arbeitsbeginn, arbeitsende, pause_min, rueckfeier, rueckfeier_nutz_min
                FROM kalender
                WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
            ''', (self.mitarbeiter, self.jahr, self.kw, tag))
            result = self.cursor.fetchone()

            if result:
                status, ab_str, ae_str, pause_min, rueck_str, rueck_nutz_min = result
            else:
                status, ab_str, ae_str, pause_min, rueck_str, rueck_nutz_min = "Arbeit", None, None, 0, None, 0

            row = self.table.rowCount()
            self.table.insertRow(row)

            d = iso_date(self.jahr, self.kw, tag)
            item_datum = QTableWidgetItem(d.strftime("%d.%m.%Y"))
            item_datum.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 0, item_datum)

            item_tag = QTableWidgetItem(TAGE_LANG[d.isoweekday()-1])
            item_tag.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 1, item_tag)

            item_status = QTableWidgetItem(status)
            item_status.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 2, item_status)

            def put(col, val):
                it = QTableWidgetItem(val if val else "")
                it.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, it)

            put(3, ab_str or "")
            put(4, ae_str or "")
            put(5, str(pause_min) if (pause_min or 0) > 0 else "")

            r_full = parse_hhmm_to_minutes(rueck_str or "")
            r_used = int(rueck_nutz_min or 0)
            r_total = r_full + r_used
            put(6, minutes_to_decimal_str(r_total) if r_total > 0 else "")

            if status == "Arbeit" and ab_str and ae_str:
                try:
                    start_dt = datetime.datetime.strptime(ab_str, "%H:%M")
                    end_dt = datetime.datetime.strptime(ae_str, "%H:%M")
                    mins = int((end_dt - start_dt).total_seconds() / 60)
                    if not PAUSE_ZAEHLT_ALS_ARBEITSZEIT:
                        mins -= (pause_min or 0)
                    total_minutes += max(0, mins)
                except ValueError:
                    pass

        self.gesamt_label.setText(f"Gesamtarbeitszeit: {minutes_to_decimal_str(total_minutes)} h")

    def drucken_a4(self):
        printer = QPrinter(QPrinter.HighResolution)
        try:
            layout = QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape,
                                 QMarginsF(10.0, 10.0, 10.0, 10.0))
            printer.setPageLayout(layout)
        except Exception:
            pass

        try:
            printer.setResolution(300)
        except Exception:
            pass

        dlg = QPrintDialog(printer, self)
        dlg.setWindowTitle("Drucken – Arbeitszeiten Übersicht (A4)")
        if dlg.exec() != QDialog.Accepted:
            return

        self.table.resizeColumnsToContents()
        self.table.resizeRowsToContents()

        hh = self.table.horizontalHeader()
        vh = self.table.verticalHeader()
        frame = self.table.frameWidth() * 2
        total_col_w = sum(self.table.columnWidth(c) for c in range(self.table.columnCount()))
        total_row_h = sum(self.table.rowHeight(r) for r in range(self.table.rowCount()))
        content_w = total_col_w + vh.width() + frame
        content_h = total_row_h + hh.height() + frame

        painter = QPainter()
        if not painter.begin(printer):
            QMessageBox.warning(self, "Drucken", "Druck konnte nicht gestartet werden.")
            return

        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setRenderHint(QPainter.Antialiasing, True)

        page_rect = printer.pageRect()

        title = f"Arbeitszeiten Übersicht – {self.mitarbeiter} – KW {self.kw} / {self.jahr}"
        painter.save()
        title_rect = QRectF(page_rect)
        font = painter.font()
        try:
            font.setPointSizeF(max(12.0, min(18.0, page_rect.width() / 30.0)))
        except Exception:
            font.setPointSize(14)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(title_rect, Qt.AlignTop | Qt.AlignHCenter, title)
        painter.restore()

        top_gap = int(page_rect.height() * 0.07)
        bottom_gap = int(page_rect.height() * 0.05)
        available = page_rect.adjusted(0, top_gap, 0, -bottom_gap)

        if content_w <= 0 or content_h <= 0:
            scale = 1.0
        else:
            scale_x = available.width() / float(content_w)
            scale_y = available.height() / float(content_h)
            scale = min(scale_x, scale_y)

        painter.save()
        painter.translate(available.left(), available.top())
        painter.scale(scale, scale)

        old_size = self.table.size()
        try:
            self.table.resize(int(content_w), int(content_h))
            self.table.render(painter, QPoint(0, 0))
        finally:
            self.table.resize(old_size)
        painter.restore()

        painter.save()
        sum_font = painter.font()
        try:
            sum_font.setPointSizeF(max(10.0, min(14.0, page_rect.width() / 45.0)))
        except Exception:
            sum_font.setPointSize(11)
        painter.setFont(sum_font)
        painter.drawText(page_rect.adjusted(0, 0, -10, -10),
                         Qt.AlignBottom | Qt.AlignRight,
                         self.gesamt_label.text())
        painter.restore()

        painter.end()


# ---------------- Monatsübersicht ----------------
class MonatsRueckfeierDialog(QDialog):
    updated = Signal()
    OVERTIME_THRESHOLDS = {1: 495, 2: 495, 3: 495, 4: 495, 5: 360}

    def __init__(self, mitarbeiter, cursor, parent=None):
        super().__init__(parent)
        self.mitarbeiter = mitarbeiter
        self.cursor = cursor
        heute = datetime.date.today()
        self.jahr = heute.year
        self.monat = heute.month

        self.setWindowTitle(f"{mitarbeiter} – Monatsübersicht")

        # Scroll-Container und Root-Layout zuerst anlegen
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        root = QVBoxLayout(content)

        # Steuerleiste (Jahr/Monat)
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Jahr:"))
        self.year_spin = QSpinBox()
        self.year_spin.setRange(2019, 2035)
        self.year_spin.setValue(self.jahr)
        self.year_spin.valueChanged.connect(self.on_change)
        ctrl.addWidget(self.year_spin)

        ctrl.addWidget(QLabel("Monat:"))
        self.month_spin = QSpinBox()
        self.month_spin.setRange(1, 12)
        self.month_spin.setValue(self.monat)
        self.month_spin.valueChanged.connect(self.on_change)
        ctrl.addWidget(self.month_spin)
        root.addLayout(ctrl)

        # Tabs
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)

        # Tab "Monat"
        self.tab_monat = QWidget()
        v1 = QVBoxLayout(self.tab_monat)
        self.table_monat = QTableWidget()
        self.table_monat.setColumnCount(8)
        self.table_monat.setHorizontalHeaderLabels(
            ["Datum", "Tag", "Status", "Beginn", "Ende", "Pause (Min)", "Rückfeier (h)", "Arbeitszeit (h)"]
        )
        self.table_monat.verticalHeader().setVisible(False)
        self.table_monat.setAlternatingRowColors(True)
        self.table_monat.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_monat.setSelectionMode(QTableWidget.NoSelection)
        hh = self.table_monat.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Stretch)
        hh.setMinimumSectionSize(50)
        self.table_monat.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        v1.addWidget(self.table_monat)
        self.sum_rueckfeier = QLabel("Gesamt Rückfeier: 0,00 h")
        self.sum_arbeitszeit = QLabel("Gesamt Arbeitszeit: 0,00 h")
        v1.addWidget(self.sum_rueckfeier)
        v1.addWidget(self.sum_arbeitszeit)
        self.tabs.addTab(self.tab_monat, "Monat")

        # Tab "Überstunden"
        self.tab_ueberstunden = QWidget()
        v2 = QVBoxLayout(self.tab_ueberstunden)
        self.table_ue = QTableWidget()
        self.table_ue.setColumnCount(6)
        self.table_ue.setHorizontalHeaderLabels(
            ["Datum", "Tag", "Grundlage", "Schwelle (h)", "Überstunden (h)", "Disposition"]
        )
        self.table_ue.verticalHeader().setVisible(False)
        self.table_ue.setAlternatingRowColors(True)
        self.table_ue.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_ue.setSelectionMode(QTableWidget.NoSelection)
        hh2 = self.table_ue.horizontalHeader()
        hh2.setSectionResizeMode(QHeaderView.Stretch)
        hh2.setMinimumSectionSize(50)
        self.table_ue.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        v2.addWidget(self.table_ue)
        self.sum_ueberstunden = QLabel("Gesamt Überstunden: 0,00 h (Auszahlung: 0,00 h | Rückfeier: 0,00 h)")
        v2.addWidget(self.sum_ueberstunden)
        self.tabs.addTab(self.tab_ueberstunden, "Überstunden")

        # Footer (Export + Schließen)
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_export_pdf = QPushButton("Als PDF exportieren")
        self.btn_export_pdf.clicked.connect(self.export_pdf)
        footer.addWidget(self.btn_export_pdf)
        close_btn = QPushButton("Schließen")
        close_btn.clicked.connect(self.close)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        # Scroll/Outer
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.addWidget(scroll)

        self.resize(1100, 720)
        self.setSizeGripEnabled(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.laden()

    def on_change(self, *_):
        self.jahr = self.year_spin.value()
        self.monat = self.month_spin.value()
        self.laden()
        self.updated.emit()

    @staticmethod
    def _arbeitsminuten(status: str, ab: str, ae: str, pause_min: int) -> int:
        if status != "Arbeit" or not ab or not ae:
            return 0
        try:
            start = datetime.datetime.strptime(ab, "%H:%M")
            ende = datetime.datetime.strptime(ae, "%H:%M")
            mins = max(0, int((ende - start).total_seconds() / 60))
            if not PAUSE_ZAEHLT_ALS_ARBEITSZEIT:
                mins -= (pause_min or 0)
            return max(0, mins)
        except ValueError:
            return 0

    def _schwelle_fuer_wochentag(self, wday: int) -> int:
        return {1: 495, 2: 495, 3: 495, 4: 495, 5: 360}.get(wday, 0)

    def _update_dispo_weekday(self, jahr, kw, tag, new_dispo):
        val = None
        if new_dispo == "Auszahlen":
            val = "auszahlen"
        elif new_dispo == "Rückfeier":
            val = "rueckfeier"
        self.cursor.execute('''
            UPDATE kalender SET ueber_dispo=?
            WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
        ''', (val, self.mitarbeiter, jahr, kw, tag))
        self.cursor.connection.commit()
        self.laden()
        self.updated.emit()

    def _update_dispo_bereitschaft(self, jahr, kw, tag, new_dispo):
        val = None
        if new_dispo == "Auszahlen":
            val = "auszahlen"
        elif new_dispo == "Rückfeier":
            val = "rueckfeier"
        self.cursor.execute('''
            UPDATE kalender SET bereitschaft_dispo=?
            WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
        ''', (val, self.mitarbeiter, jahr, kw, tag))
        self.cursor.connection.commit()
        self.laden()
        self.updated.emit()

    def _make_expanding_combo_cell(self, combo: QComboBox):
        combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        container = QWidget()
        lay = QHBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(combo, 1)
        return container

    def laden(self):
        self.cursor.execute('''
            SELECT jahr, kw, tag, status, arbeitsbeginn, arbeitsende, pause_min, rueckfeier,
                   bereitschaft_min, bereitschaft_dispo, ueber_dispo, rueckfeier_nutz_min
            FROM kalender
            WHERE mitarbeiter=? AND jahr IN (?, ?, ?)
            ORDER BY jahr, kw, tag
        ''', (self.mitarbeiter, self.jahr - 1, self.jahr, self.jahr + 1))
        rows = self.cursor.fetchall()

        eintraege = []
        for (jahr, kw, tag, status, ab, ae, pause_min, rueck,
             bmin, bdispo, wdispo, rueckfeier_nutz_min) in rows:
            d = datetime.date.fromisocalendar(jahr, kw, tag)
            if d.year != self.jahr or d.month != self.monat:
                continue

            wday = d.isoweekday()
            ab = ab or None
            ae = ae or None
            arbeits_min = self._arbeitsminuten(status or "", ab, ae, pause_min if pause_min is not None else 0)
            rueck_min_full = parse_hhmm_to_minutes(rueck or "")
            rueck_min_used = int(rueckfeier_nutz_min or 0) if (status == "Arbeit") else 0
            schwelle = self._schwelle_fuer_wochentag(wday)

            if wday in (6, 7):
                ueber_min_werktag = arbeits_min if (status == "Arbeit") else 0
            else:
                ueber_min_werktag = (arbeits_min - schwelle) if (status == "Arbeit" and schwelle > 0) else 0

            bmin = int(bmin or 0)
            is_bereitschaft = (wday in (6, 7)) and (status == "Bereitschaft Ja")
            ueber_min_bereitschaft = bmin if is_bereitschaft else 0

            eintraege.append({
                "jahr": jahr, "kw": kw, "tag": tag,
                "datum": d, "wday": wday, "status": status or "",
                "ab": ab, "ae": ae, "pause": (pause_min or 0),
                "arbeits_min": arbeits_min,
                "rueck_min": rueck_min_full + rueck_min_used,
                "schwelle": schwelle,
                "ueber_werktag": ueber_min_werktag,
                "ueber_bereitschaft": ueber_min_bereitschaft,
                "bereitschaft_min": bmin,
                "bereitschaft_dispo": bdispo,
                "ueber_dispo": wdispo
            })

        self.table_monat.setRowCount(0)
        sum_rueck = 0
        sum_arb = 0
        extra_rueck_via_dispo = 0

        for e in eintraege:
            row = self.table_monat.rowCount()
            self.table_monat.insertRow(row)
            cells_vals = [
                e["datum"].strftime("%d.%m.%Y"),
                TAGE_LANG[e["wday"] - 1],
                e["status"] or "",
                (e["ab"] or ""),
                (e["ae"] or ""),
                (str(e["pause"]) if e["pause"] > 0 else ""),
                (minutes_to_decimal_str(e["rueck_min"]) if e["rueck_min"] > 0 else ""),
                (minutes_to_decimal_str(e["arbeits_min"]) if e["arbeits_min"] > 0 else ""),
            ]
            for col, val in enumerate(cells_vals):
                it = QTableWidgetItem(val)
                it.setTextAlignment(Qt.AlignCenter)
                self.table_monat.setItem(row, col, it)

            self.table_monat.item(row, 2).setBackground(QColor(STATUS_COLOR.get(e["status"], "#ffffff")))
            sum_rueck += e["rueck_min"]
            sum_arb += e["arbeits_min"]

            if e["ueber_werktag"] > 0 and (e["ueber_dispo"] or "") == "rueckfeier":
                extra_rueck_via_dispo += e["ueber_werktag"]
            if e["ueber_bereitschaft"] > 0 and (e["bereitschaft_dispo"] or "") == "rueckfeier":
                extra_rueck_via_dispo += e["ueber_bereitschaft"]

        total_rueck = sum_rueck + extra_rueck_via_dispo
        self.sum_rueckfeier.setText(
            f"Gesamt Rückfeier: {minutes_to_decimal_str(total_rueck)} h "
            f"(inkl. Dispo→Rückfeier: {minutes_to_decimal_str(extra_rueck_via_dispo)} h)"
        )
        self.sum_arbeitszeit.setText(f"Gesamt Arbeitszeit: {minutes_to_decimal_str(sum_arb)} h")

        self.table_ue.setRowCount(0)
        sum_ue_total = 0
        sum_ue_ausz = 0
        sum_ue_rueck = 0

        def dispo_to_text(db_val):
            if db_val == "auszahlen":
                return "Auszahlen"
            if db_val == "rueckfeier":
                return "Rückfeier"
            return "—"

        for e in eintraege:
            val = e["ueber_werktag"]
            if val != 0:
                row = self.table_ue.rowCount()
                self.table_ue.insertRow(row)
                cells = [
                    e["datum"].strftime("%d.%m.%Y"),
                    TAGE_LANG[e["wday"] - 1],
                    (f"Arbeitszeit {minutes_to_decimal_str(e['arbeits_min'])} h" if e["arbeits_min"] != 0 else "Arbeitszeit"),
                    (minutes_to_decimal_str(e["schwelle"]) if e["wday"] in (1, 2, 3, 4, 5) else "—"),
                    minutes_to_decimal_str(val),
                ]
                for col, val_txt in enumerate(cells):
                    it = QTableWidgetItem(val_txt)
                    it.setTextAlignment(Qt.AlignCenter)
                    self.table_ue.setItem(row, col, it)
                if e["ueber_werktag"] < 0:
                    self.table_ue.item(row, 4).setForeground(QColor("#cc0000"))

                combo = ResponsiveComboBox()
                combo.addItems(["—", "Auszahlen", "Rückfeier"])
                combo.setCurrentText(dispo_to_text(e["ueber_dispo"]))
                combo.setEnabled(e["ueber_werktag"] > 0)

                def _queued_weekday_dispo(new_txt, j=e["jahr"], k=e["kw"], t=e["tag"]):
                    QTimer.singleShot(0, lambda: self._update_dispo_weekday(j, k, t, new_txt))
                combo.currentTextChanged.connect(_queued_weekday_dispo)

                self.table_ue.setCellWidget(row, 5, self._make_expanding_combo_cell(combo))

                sum_ue_total += e["ueber_werktag"]
                if (e["ueber_dispo"] or "") == "auszahlen":
                    sum_ue_ausz += max(0, e["ueber_werktag"])
                elif (e["ueber_dispo"] or "") == "rueckfeier":
                    sum_ue_rueck += max(0, e["ueber_werktag"])

        for e in eintraege:
            if e["ueber_bereitschaft"] > 0:
                row = self.table_ue.rowCount()
                self.table_ue.insertRow(row)
                cells = [
                    e["datum"].strftime("%d.%m.%Y"),
                    TAGE_LANG[e["wday"] - 1],
                    f"Bereitschaft {minutes_to_decimal_str(e['bereitschaft_min'])} h",
                    "—",
                    minutes_to_decimal_str(e["ueber_bereitschaft"]),
                ]
                for col, val_txt in enumerate(cells):
                    it = QTableWidgetItem(val_txt)
                    it.setTextAlignment(Qt.AlignCenter)
                    self.table_ue.setItem(row, col, it)

                combo = ResponsiveComboBox()
                combo.addItems(["—", "Auszahlen", "Rückfeier"])
                combo.setCurrentText(dispo_to_text(e["bereitschaft_dispo"]))
                combo.currentTextChanged.connect(
                    partial(self._update_dispo_bereitschaft, e["jahr"], e["kw"], e["tag"])
                )
                self.table_ue.setCellWidget(row, 5, self._make_expanding_combo_cell(combo))

                sum_ue_total += e["ueber_bereitschaft"]
                if (e["bereitschaft_dispo"] or "") == "auszahlen":
                    sum_ue_ausz += e["ueber_bereitschaft"]
                elif (e["bereitschaft_dispo"] or "") == "rueckfeier":
                    sum_ue_rueck += e["ueber_bereitschaft"]

        total_text = minutes_to_decimal_str(sum_ue_total)
        ausz_text = minutes_to_decimal_str(sum_ue_ausz)
        rueck_text = minutes_to_decimal_str(sum_ue_rueck)
        self.sum_ueberstunden.setText(
            f"Gesamt Überstunden: {total_text} h (Auszahlung: {ausz_text} h | Rückfeier: {rueck_text} h)"
        )
        if sum_ue_total < 0:
            self.sum_ueberstunden.setStyleSheet("color: #cc0000;")
        else:
            self.sum_ueberstunden.setStyleSheet("")

    @staticmethod
    def _safe_filename(s: str) -> str:
        # Erlaubt Buchstaben, Ziffern, Punkt, Minus, Unterstrich – Rest wird zu "_"
        s = re.sub(r'[^A-Za-z0-9._-]+', '_', s).strip('_')
        return s or "export"

    def export_pdf(self):
        """
        Exportiert die aktuelle Monatsansicht als PDF:
        - Seite 1: Tabelle 'Monat' inkl. Summen
        - Seite 2: Tabelle 'Überstunden' inkl. Summen (falls vorhanden)
        Dateiname: <Mitarbeiter>_YYYY-MM_Monatsübersicht.pdf (vorgeschlagen)
        """
        jahr = self.jahr
        monat = self.monat
        name = self._safe_filename(self.mitarbeiter)
        suggested = f"{name}_{jahr}-{monat:02d}_Monatsübersicht.pdf"
        start_dir = base_dir()

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Monatsübersicht als PDF speichern",
            os.path.join(start_dir, suggested),
            "PDF-Datei (*.pdf)"
        )
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"

        printer = QPrinter(QPrinter.HighResolution)
        # A4 quer mit moderaten Rändern
        try:
            layout = QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape,
                                 QMarginsF(10.0, 10.0, 10.0, 10.0))
            printer.setPageLayout(layout)
        except Exception:
            pass

        printer.setOutputFormat(QPrinter.PdfFormat)
        printer.setOutputFileName(path)
        try:
            printer.setResolution(300)
        except Exception:
            pass

        painter = QPainter()
        if not painter.begin(printer):
            QMessageBox.warning(self, "PDF-Export", "PDF konnte nicht erstellt werden.")
            return

        try:
            # Seite 1: Monat
            title1 = f"Monatsübersicht – {self.mitarbeiter} – {monat:02d}/{jahr}"
            footer1 = f"{self.sum_rueckfeier.text()}    |    {self.sum_arbeitszeit.text()}"
            self._render_table_page(painter, printer, self.table_monat, title1, footer1)

            # Seite 2: Überstunden
            if self.table_ue.rowCount() > 0:
                printer.newPage()
                title2 = f"Überstunden – {self.mitarbeiter} – {monat:02d}/{jahr}"
                footer2 = self.sum_ueberstunden.text()
                self._render_table_page(painter, printer, self.table_ue, title2, footer2)
        finally:
            painter.end()

        QMessageBox.information(self, "PDF-Export", f"PDF gespeichert unter:\n{path}")

    def _render_table_page(self, painter: QPainter, printer: QPrinter,
                           table: QTableWidget, title: str, footer: str):
        """Rendert eine Tabelle skaliert auf eine A4-Seite (quer) mit Titel und Fußzeile."""
        # Tabelleninhalte kompakt vorbereiten
        table.resizeColumnsToContents()
        table.resizeRowsToContents()

        hh = table.horizontalHeader()
        vh = table.verticalHeader()
        frame = table.frameWidth() * 2
        total_col_w = sum(table.columnWidth(c) for c in range(table.columnCount()))
        total_row_h = sum(table.rowHeight(r) for r in range(table.rowCount()))
        content_w = total_col_w + vh.width() + frame
        content_h = total_row_h + hh.height() + frame

        page_rect = printer.pageRect()

        # Titel
        painter.save()
        title_rect = QRectF(page_rect)
        font = painter.font()
        try:
            font.setPointSizeF(max(12.0, min(18.0, page_rect.width() / 30.0)))
        except Exception:
            font.setPointSize(14)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(title_rect, Qt.AlignTop | Qt.AlignHCenter, title)
        painter.restore()

        # Seitenbereiche ober/unterhalb der Tabelle
        top_gap = int(page_rect.height() * 0.07)
        bottom_gap = int(page_rect.height() * 0.06)
        available = page_rect.adjusted(0, top_gap, 0, -bottom_gap)

        # Skalierung berechnen
        if content_w <= 0 or content_h <= 0:
            scale = 1.0
        else:
            scale_x = available.width() / float(content_w)
            scale_y = available.height() / float(content_h)
            scale = min(scale_x, scale_y)

        # Tabelle zeichnen
        painter.save()
        painter.translate(available.left(), available.top())
        painter.scale(scale, scale)

        old_size = table.size()
        try:
            table.resize(int(content_w), int(content_h))
            table.render(painter, QPoint(0, 0))
        finally:
            table.resize(old_size)
        painter.restore()

        # Fußzeile (rechts unten)
        painter.save()
        foot_font = painter.font()
        try:
            foot_font.setPointSizeF(max(9.0, min(12.0, page_rect.width() / 50.0)))
        except Exception:
            foot_font.setPointSize(10)
        painter.setFont(foot_font)
        painter.drawText(page_rect.adjusted(0, 0, -12, -8), Qt.AlignBottom | Qt.AlignRight, footer)
        painter.restore()


# ---------------- Hauptfenster ----------------
class ArbeitskalenderGUI(QMainWindow):
    OVERTIME_THRESHOLDS = {1: 495, 2: 495, 3: 495, 4: 495, 5: 360}

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Arbeitskalender (Wochenansicht, SQLite)")
        self.mitarbeiter = []
        heute = datetime.date.today()
        self.aktuelles_jahr = heute.year
        self.aktuelle_kw = max(1, min(heute.isocalendar()[1], last_iso_week(heute.year)))
        self.ausgewaehlter_mitarbeiter = None
        self.conn = sqlite3.connect(DB_PATH)
        self.cursor = self.conn.cursor()
        self.init_db()
        self.init_ui()
        self.laden()

    # ---- Urlaubskontingent (DB + Logik) ----
    def _urlaub_get_kontingent(self, name: str, jahr: int) -> int:
        self.cursor.execute('SELECT tage FROM urlaub_kontingent WHERE mitarbeiter=? AND jahr=?', (name, jahr))
        row = self.cursor.fetchone()
        return int(row[0]) if row else 0

    def _urlaub_set_kontingent(self, name: str, jahr: int, tage: int):
        self.cursor.execute(
            'UPDATE urlaub_kontingent SET tage=? WHERE mitarbeiter=? AND jahr=?',
            (int(max(0, tage)), name, jahr)
        )
        if self.cursor.rowcount == 0:
            self.cursor.execute(
                'INSERT INTO urlaub_kontingent (mitarbeiter, jahr, tage) VALUES (?, ?, ?)',
                (name, jahr, int(max(0, tage)))
            )
        self.conn.commit()

    def _urlaub_count_verbraucht_werktage(self, name: str, jahr: int) -> int:
        self.cursor.execute('''
            SELECT jahr, kw, tag
            FROM kalender
            WHERE mitarbeiter=? AND jahr=? AND status='Urlaub'
        ''', (name, jahr))
        rows = self.cursor.fetchall()
        cnt = 0
        for (j, kw, tag) in rows:
            d = datetime.date.fromisocalendar(j, kw, tag)
            if d.isoweekday() in (1, 2, 3, 4, 5):
                cnt += 1
        return cnt

    def _urlaub_rest(self, name: str, jahr: int) -> tuple[int, int, int]:
        soll = self._urlaub_get_kontingent(name, jahr)
        verbraucht = self._urlaub_count_verbraucht_werktage(name, jahr)
        return soll, verbraucht, (soll - verbraucht)

    def _urlaub_edit_dialog(self, name: str):
        dlg = UrlaubDialog(name, self.aktuelles_jahr, self.cursor, self)
        if dlg.exec() == QDialog.Accepted:
            self.laden()

    # ---- DB Init ----
    def init_db(self):
        try:
            self.cursor.execute("PRAGMA busy_timeout=5000")
            self.cursor.execute("PRAGMA synchronous=NORMAL")
            self.cursor.execute("PRAGMA foreign_keys=ON")
            self.cursor.execute("PRAGMA temp_store=MEMORY")
            self.cursor.execute("PRAGMA mmap_size=134217728")
            self.cursor.execute("PRAGMA cache_size=-20000")
            try:
                self.cursor.execute("PRAGMA journal_mode=WAL")
                _ = self.cursor.fetchone()
            except Exception:
                pass
        except Exception:
            pass

        self.cursor.execute('''
            CREATE TABLE IF NOT EXISTS kalender (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mitarbeiter TEXT NOT NULL,
                jahr INTEGER NOT NULL,
                kw INTEGER NOT NULL,
                tag INTEGER NOT NULL,
                status TEXT NOT NULL,
                arbeitsbeginn TEXT DEFAULT NULL,
                arbeitsende TEXT DEFAULT NULL,
                pause_min INTEGER DEFAULT 0,
                rueckfeier TEXT DEFAULT NULL,
                bereitschaft_min INTEGER DEFAULT 0,
                bereitschaft_dispo TEXT DEFAULT NULL,
                ueber_dispo TEXT DEFAULT NULL,
                rueckfeier_nutz_min INTEGER DEFAULT 0,
                UNIQUE(mitarbeiter, jahr, kw, tag)
            )
        ''')
        ensure_urlaub_kontingent_table(self.cursor)
        self.cursor.execute('CREATE INDEX IF NOT EXISTS ix_mitarbeiter_jahr ON kalender(mitarbeiter, jahr)')
        self.cursor.execute('CREATE INDEX IF NOT EXISTS ix_mitarbeiter_jahr_kw ON kalender(mitarbeiter, jahr, kw)')
        self.conn.commit()

    def ensure_rows(self, name: str, year: int, kw: int):
        data = []
        for t in range(1, 8):
            default_status = STATUS[0] if t <= 5 else WEEKEND_STATUS[1]
            data.append((name, year, kw, t, default_status))
        self.cursor.executemany('''
            INSERT OR IGNORE INTO kalender (mitarbeiter, jahr, kw, tag, status)
            VALUES (?, ?, ?, ?, ?)
        ''', data)
        self.conn.commit()

    def _load_week_cache(self, year: int, kw: int):
        self.cursor.execute('''
            SELECT mitarbeiter, tag, status, arbeitsbeginn, arbeitsende, pause_min
            FROM kalender
            WHERE jahr=? AND kw=?
            ORDER BY mitarbeiter, tag
        ''', (year, kw))
        cache = {}
        for mitarbeiter, tag, status, ab, ae, pause in self.cursor.fetchall():
            cache[(mitarbeiter, tag)] = (status, ab, ae, (pause or 0))
        return cache

    # ---- UI ----
    def init_ui(self):
        menubar = self.menuBar()
        help_menu = menubar.addMenu("Hilfe")
        help_menu.addAction("Über / Lizenzen", self.show_about_licenses)

        # Zentrales Scroll-Area-Layout
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        main = QVBoxLayout(container)

        # Kopfleiste
        top_layout = QHBoxLayout()
        main.addLayout(top_layout)
        top_layout.addWidget(QLabel("Jahr:"))
        self.year_spin = QSpinBox()
        self.year_spin.setRange(2019, 2035)
        self.year_spin.setValue(self.aktuelles_jahr)
        self.year_spin.valueChanged.connect(lambda val: self.set_jahr(val))
        top_layout.addWidget(self.year_spin)

        top_layout.addWidget(QLabel("Kalenderwoche:"))
        self.kw_spin = QSpinBox()
        self.kw_spin.setRange(1, last_iso_week(self.aktuelles_jahr))
        self.kw_spin.setValue(self.aktuelle_kw)
        self.kw_spin.valueChanged.connect(lambda val: self.set_kw(val))
        top_layout.addWidget(self.kw_spin)
        top_layout.addStretch(1)

        def _on_year_changed(y):
            self.kw_spin.blockSignals(True)
            self.kw_spin.setMaximum(last_iso_week(y))
            if self.kw_spin.value() > self.kw_spin.maximum():
                self.kw_spin.setValue(self.kw_spin.maximum())
            self.kw_spin.blockSignals(False)
            self.laden()
        self.year_spin.valueChanged.connect(_on_year_changed)

        # Wochenmatrix
        self.table = QTableWidget()
        self.table.setColumnCount(14)

        # Header: interaktiv, Breiten steuern wir selbst
        hh = self.table.horizontalHeader()
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setMinimumSectionSize(48)  # kleiner für schmale Bildschirme

        self.table.setWordWrap(True)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.table.setSizeAdjustPolicy(QAbstractScrollArea.AdjustIgnored)
        self.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        # Auswahl
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.cellClicked.connect(self.on_cell_clicked)
        self.table.verticalHeader().sectionClicked.connect(self.on_row_header_clicked)

        main.addWidget(self.table)

        # Buttons
        button_layout = QHBoxLayout()
        main.addLayout(button_layout)
        self.add_button = QPushButton("Mitarbeiter hinzufügen")
        self.add_button.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        button_layout.addWidget(self.add_button)
        self.add_button.clicked.connect(self.add_mitarbeiter)

        self.delete_button = QPushButton("Mitarbeiter löschen")
        self.delete_button.setEnabled(False)
        self.delete_button.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.delete_button.clicked.connect(self.loesche_mitarbeiter)
        button_layout.addWidget(self.delete_button)

        self.save_button = QPushButton("Speichern")
        self.save_button.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.save_button.clicked.connect(self.speichern)
        button_layout.addWidget(self.save_button)
        button_layout.addStretch(1)

        scroll.setWidget(container)
        self.setCentralWidget(scroll)

        # Startgröße relativ zur Bildschirmfläche
        geo = QApplication.primaryScreen().availableGeometry()
        self.resize(int(geo.width() * 0.9), int(geo.height() * 0.9))

        # Erste responsive Anpassung
        QTimer.singleShot(0, self._apply_responsive_layout)

    def show_about_licenses(self):
        dlg = AboutLicensesDialog(self)
        dlg.exec()

    # ---- Auswahl-Handler ----
    def _select_row(self, row: int):
        if 0 <= row < len(self.mitarbeiter):
            self.ausgewaehlter_mitarbeiter = self.mitarbeiter[row]
            self.delete_button.setEnabled(True)
            self.table.selectRow(row)

    def on_cell_clicked(self, row: int, col: int):
        self._select_row(row)

    def on_row_header_clicked(self, row: int):
        self._select_row(row)

    # ---- Helpers ----
    def _current_month_scope(self):
        monday = datetime.date.fromisocalendar(self.aktuelles_jahr, self.aktuelle_kw, 1)
        return monday.year, monday.month

    def _arbeitsminuten_plain(self, ab: str, ae: str, pause_min: int) -> int:
        if not ab or not ae:
            return 0
        try:
            start = datetime.datetime.strptime(ab, "%H:%M")
            ende = datetime.datetime.strptime(ae, "%H:%M")
            mins = max(0, int((ende - start).total_seconds() / 60))
            if not PAUSE_ZAEHLT_ALS_ARBEITSZEIT:
                mins -= (pause_min or 0)
            return max(0, mins)
        except ValueError:
            return 0

    def _month_overtime_for(self, mitarbeiter, year, month) -> int:
        self.cursor.execute('''
            SELECT jahr, kw, tag, status, arbeitsbeginn, arbeitsende, pause_min, bereitschaft_min
            FROM kalender
            WHERE mitarbeiter=? AND jahr IN (?, ?, ?)
            ORDER BY jahr, kw, tag
        ''', (mitarbeiter, year - 1, year, year + 1))
        rows = self.cursor.fetchall()
        total = 0
        for (j, kw, tag, status, ab, ae, pause_min, bmin) in rows:
            d = datetime.date.fromisocalendar(j, kw, tag)
            if d.year != year or d.month != month:
                continue
            wday = d.isoweekday()
            work_min = self._arbeitsminuten_plain(ab or None, ae or None, (pause_min or 0))
            if wday in (6, 7):
                if status == "Arbeit":
                    total += work_min
                if status == "Bereitschaft Ja":
                    total += int(bmin or 0)
            else:
                thr = self.OVERTIME_THRESHOLDS.get(wday, 0)
                if status == "Arbeit" and thr > 0:
                    total += (work_min - thr)
        return total

    def _rueckfeier_saldo(self, mitarbeiter, year=None, month=None) -> tuple[int, int, int]:
        if year and month:
            years = (year - 1, year, year + 1)
            limit_by_month = True
        else:
            years = None
            limit_by_month = False

        if years:
            self.cursor.execute('''
                SELECT jahr, kw, tag, status, arbeitsbeginn, arbeitsende, pause_min,
                       rueckfeier, bereitschaft_min, bereitschaft_dispo, ueber_dispo, rueckfeier_nutz_min
                FROM kalender
                WHERE mitarbeiter=? AND jahr IN (?, ?, ?)
                ORDER BY jahr, kw, tag
            ''', (mitarbeiter, *years))
        else:
            self.cursor.execute('''
                SELECT jahr, kw, tag, status, arbeitsbeginn, arbeitsende, pause_min,
                       rueckfeier, bereitschaft_min, bereitschaft_dispo, ueber_dispo, rueckfeier_nutz_min
                FROM kalender
                WHERE mitarbeiter=?
                ORDER BY jahr, kw, tag
            ''', (mitarbeiter,))
        rows = self.cursor.fetchall()

        gut = 0
        nutz = 0
        for (j, kw, tag, status, ab, ae, pause_min, rueckfeier,
             bmin, bdispo, wdispo, rueckfeier_nutz_min) in rows:
            d = datetime.date.fromisocalendar(j, kw, tag)
            if limit_by_month and (d.year != year or d.month != month):
                continue
            wday = d.isoweekday()
            work_min = self._arbeitsminuten_plain(ab or None, ae or None, (pause_min or 0))

            if wday in (1, 2, 3, 4, 5):
                thr = self.OVERTIME_THRESHOLDS.get(wday, 0)
                if status == "Arbeit" and thr > 0:
                    ue = work_min - thr
                    if ue > 0 and (wdispo or "") == "rueckfeier":
                        gut += ue
            if wday in (6, 7) and status == "Arbeit" and (wdispo or "") == "rueckfeier":
                gut += work_min
            if wday in (6, 7) and status == "Bereitschaft Ja":
                b = int(bmin or 0)
                if b > 0 and (bdispo or "") == "rueckfeier":
                    gut += b

            if (status or "") == "Rückfeier":
                nutz += parse_hhmm_to_minutes(rueckfeier or "")
            if (status or "") == "Arbeit":
                nutz += int(rueckfeier_nutz_min or 0)

        return gut, nutz, (gut - nutz)

    # ---- Responsive Layout ----
    def _apply_compact_mode(self, compact: bool):
        """Schaltet zwischen normalem und kompaktem Modus (Fonts/Heights/Margins)."""
        f = self.table.font()
        if compact:
            f.setPointSize(max(8, f.pointSize() - 2))
            row_h = 32
            margin_css = "QWidget { font-size: 11px; }"
        else:
            f.setPointSize(max(9, f.pointSize()))
            row_h = 38
            margin_css = "QWidget { font-size: 12px; }"

        self.table.setFont(f)
        self.table.verticalHeader().setDefaultSectionSize(row_h)
        self.table.setStyleSheet(margin_css)

    def _compute_column_widths(self):
        """Setzt Spaltenbreiten anhand der Viewport-Breite mit Minimalbreiten + Proportionen."""
        vw = max(0, self.table.viewport().width())
        if vw <= 0:
            return

        # Minimalbreiten
        min_day = 110    # Tage/Status (0..6)
        min_btn = 88     # "Arbeitszeiten" (7) und "Monat" (8)
        min_urlaub = 190 # "Urlaub (Rest)" (9)
        min_metric = 120 # (10..13)

        # Proportionen (als Verteilungsobergrenzen bei zusätzlicher Breite)
        proportions = [1.0]*7 + [0.8, 1.0, 0.9, 0.85, 0.9, 0.9, 0.9]
        assert len(proportions) == self.table.columnCount()

        mins = [min_day]*7 + [min_btn, min_urlaub, min_metric, min_metric, min_metric, min_metric, min_metric]
        total_min = sum(mins)

        # verfügbarer Platz im Viewport (kleine Sicherheitsmarge)
        available = vw - 8

        # Wenn nicht genug Platz: nur Minimalbreiten setzen → horizontale Scrollbar übernimmt
        if available <= total_min:
            for c in range(self.table.columnCount()):
                self.table.setColumnWidth(c, mins[c])
            return

        # Überschuss proportional verteilen
        surplus = available - total_min
        prop_sum = sum(proportions)
        for c in range(self.table.columnCount()):
            add = int(surplus * (proportions[c] / prop_sum))
            self.table.setColumnWidth(c, mins[c] + add)

    def _apply_responsive_layout(self):
        vw = self.table.viewport().width()
        self._apply_compact_mode(compact=(vw < 1200))
        self._compute_column_widths()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_responsive_layout()

    # ---- UI-Helfer für Zellen ----
    def update_combo_color(self, combo, status):
        color = STATUS_COLOR.get(status, "#ffffff")
        combo.setStyleSheet(f"""
            QComboBox {{ background-color: {color}; border: 1px solid #ccc; padding:2px; combobox-popup: 1; }}
            QComboBox::drop-down {{ background-color: {color}; }}
        """)

    def setze_status(self, row, col, val):
        name = self.mitarbeiter[row]
        tag = col + 1
        self.ensure_rows(name, self.aktuelles_jahr, self.aktuelle_kw)

        if val == "Rückfeier":
            self.cursor.execute('''
                UPDATE kalender
                SET status=?,
                    arbeitsbeginn=NULL,
                    arbeitsende=NULL,
                    pause_min=0,
                    rueckfeier=?,
                    bereitschaft_min=0,
                    rueckfeier_nutz_min=0
                WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
            ''', (val, DEFAULT_RUECKFEIER_HHMM, name, self.aktuelles_jahr, self.aktuelle_kw, tag))

        elif val == "Urlaub":
            self.cursor.execute('''
                UPDATE kalender
                SET status=?,
                    rueckfeier=NULL
                WHERE mitarbeiter=? AND jahr=? AND kw=? AND tag=?
            ''', (val, name, self.aktuelles_jahr, self.aktuelle_kw, tag))

        self.conn.commit()
        # *** WICHTIG: Reload entkoppeln, damit der aktive Combo nicht während des Slots zerstört wird ***
        QTimer.singleShot(0, self.laden)

    def _make_status_cell(self, name, col, status, row_index):
        items = (STATUS if col <= 4 else WEEKEND_STATUS)
        if status not in items:
            status = (WEEKEND_STATUS[1] if col > 4 else STATUS[0])

        combo = ResponsiveComboBox()
        combo.addItems(items)
        combo.setCurrentText(status)
        combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        combo.setToolTip("Status wählen – Klick auf die Uhr öffnet den Tagesdialog")
        try:
            combo.view().setTextElideMode(Qt.ElideRight)
        except Exception:
            pass

        # *** Signal-Handler 'queued': verhindert Reentrancy/Crash beim Neuladen ***
        def _on_status_changed(new_val, r=row_index, c=col):
            QTimer.singleShot(0, lambda: self.setze_status(r, c, new_val))
        combo.currentTextChanged.connect(_on_status_changed)

        self.update_combo_color(combo, status)

        btn = QPushButton("🕒")
        btn.setMaximumWidth(30)
        btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        btn.clicked.connect(partial(self.arbeitszeiten_dialog, name, col + 1))

        cell_widget = QWidget()
        h_layout = QHBoxLayout(cell_widget)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(4)
        h_layout.addWidget(combo, 1)
        h_layout.addWidget(btn, 0)
        return cell_widget

    def _make_urlaub_cell_widget(self, name: str) -> QWidget:
        soll, verbraucht, rest = self._urlaub_rest(name, self.aktuelles_jahr)

        label = QLabel(f"Rest: {rest} / {soll}")
        label.setAlignment(Qt.AlignCenter)
        label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        label.setStyleSheet("QLabel { border: 1px solid #ddd; border-radius: 4px; padding: 4px; }")
        if rest < 0:
            label.setStyleSheet(label.styleSheet() + " QLabel { color:#cc0000; }")
        label.setToolTip(f"Urlaub {self.aktuelles_jahr}: Rest {rest} von {soll}, verbraucht {verbraucht}")
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        btn = QPushButton("Urlaub…")
        btn.setMaximumWidth(90)
        btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        btn.clicked.connect(partial(self._urlaub_edit_dialog, name))

        cell_widget = QWidget()
        h_layout = QHBoxLayout(cell_widget)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(6)
        h_layout.addWidget(label, 1)
        h_layout.addWidget(btn, 0)
        return cell_widget

    def laden(self):
        header_labels, _ = get_kw_daten(self.aktuelles_jahr, self.aktuelle_kw)
        self.table.setHorizontalHeaderLabels(
            header_labels + ["Arbeitszeiten", "Monat", "Urlaub (Rest)",
                             "Überstunden\n (Monat, h)", "Überstunden\n (Auszahlung, h)",
                             "Rückfeier\n (Monat, h)", "Rückfeier\n (Gesamt, h)"]
        )

        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            self.mitarbeiter.clear()

            y, m = self._current_month_scope()

            self.cursor.execute('SELECT DISTINCT mitarbeiter FROM kalender WHERE jahr=? ORDER BY mitarbeiter',
                                (self.aktuelles_jahr,))
            mitarbeiter_rows = [r[0] for r in self.cursor.fetchall()]

            week_cache = self._load_week_cache(self.aktuelles_jahr, self.aktuelle_kw)

            for row_index, name in enumerate(mitarbeiter_rows):
                self.mitarbeiter.append(name)
                self.ensure_rows(name, self.aktuelles_jahr, self.aktuelle_kw)

                self.table.insertRow(row_index)
                self.table.setVerticalHeaderItem(row_index, QTableWidgetItem(name))

                for col in range(7):
                    tag = col + 1
                    status, ab, ae, pause = week_cache.get(
                        (name, tag),
                        ((STATUS[0] if col <= 4 else WEEKEND_STATUS[1]), None, None, 0)
                    )
                    cell_widget = self._make_status_cell(name, col, status, row_index)
                    self.table.setCellWidget(row_index, col, cell_widget)

                open_btn_week = QPushButton("Arbeitszeiten")
                open_btn_week.clicked.connect(partial(self.arbeitszeiten_gesamt_dialog, name))
                self.table.setCellWidget(row_index, 7, open_btn_week)

                open_btn_month = QPushButton("Monat")
                open_btn_month.clicked.connect(partial(self.monatsuebersicht_dialog, name))
                self.table.setCellWidget(row_index, 8, open_btn_month)

                self.table.setCellWidget(row_index, COL_URLAUB_REST, self._make_urlaub_cell_widget(name))

                for col in (10, 11, 12, 13):
                    it = QTableWidgetItem("…")
                    it.setTextAlignment(Qt.AlignCenter)
                    self.table.setItem(row_index, col, it)
        finally:
            self.table.setUpdatesEnabled(True)

        QTimer.singleShot(0, self._compute_heavy_columns_chunked)
        self.ausgewaehlter_mitarbeiter = None
        self.delete_button.setEnabled(False)
        # Nach dem Befüllen anpassen
        QTimer.singleShot(0, self._apply_responsive_layout)

    def _compute_heavy_columns_chunked(self, batch_size: int = 5):
        rows_total = self.table.rowCount()
        if rows_total == 0:
            return

        state = {"index": 0}

        def _step():
            start = state["index"]
            end = min(start + batch_size, rows_total)
            y, m = self._current_month_scope()

            for row in range(start, end):
                name = self.table.verticalHeaderItem(row).text()

                ue_monat = self._month_overtime_for(name, y, m)
                it_ue = QTableWidgetItem(minutes_to_decimal_str(ue_monat) if ue_monat != 0 else "")
                it_ue.setTextAlignment(Qt.AlignCenter)
                if ue_monat < 0:
                    it_ue.setForeground(QColor("#cc0000"))
                self.table.setItem(row, 10, it_ue)

                self.cursor.execute('''
                    SELECT jahr, kw, tag, status, arbeitsbeginn, arbeitsende, pause_min,
                           bereitschaft_min, bereitschaft_dispo, ueber_dispo
                    FROM kalender WHERE mitarbeiter=?
                ''', (name,))
                rows2 = self.cursor.fetchall()
                ausz_min = 0
                for (j, kw, tag, status, ab, ae, pause_min, bmin, bdispo, wdispo) in rows2:
                    d = datetime.date.fromisocalendar(j, kw, tag)
                    if d.year == y and d.month == m:
                        def _plain(_ab, _ae, _p):
                            if not _ab or not _ae:
                                return 0
                            try:
                                s = datetime.datetime.strptime(_ab, "%H:%M")
                                e = datetime.datetime.strptime(_ae, "%H:%M")
                                return max(0, int((e - s).total_seconds() / 60) - (_p or 0))
                            except ValueError:
                                return 0
                        wday = d.isoweekday()
                        work_min = self._arbeitsminuten_plain(ab, ae, (pause_min or 0))
                        if wday in (6, 7):
                            if status == "Arbeit" and (wdispo or "") == "auszahlen":
                                ausz_min += work_min
                            if status == "Bereitschaft Ja" and (bdispo or "") == "auszahlen":
                                ausz_min += int(bmin or 0)
                        else:
                            thr = self.OVERTIME_THRESHOLDS.get(wday, 0)
                            if status == "Arbeit" and thr > 0:
                                ue = work_min - thr
                                if ue > 0 and (wdispo or "") == "auszahlen":
                                    ausz_min += ue
                it_az = QTableWidgetItem(minutes_to_decimal_str(ausz_min) if ausz_min > 0 else "")
                it_az.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, 11, it_az)

                gut_m, nutz_m, saldo_m = self._rueckfeier_saldo(name, y, m)
                it_rm = QTableWidgetItem(minutes_to_decimal_str(saldo_m) if saldo_m != 0 else "")
                it_rm.setTextAlignment(Qt.AlignCenter)
                if saldo_m < 0:
                    it_rm.setForeground(QColor("#cc0000"))
                self.table.setItem(row, 12, it_rm)

                gut_t, nutz_t, saldo_t = self._rueckfeier_saldo(name, None, None)
                it_rg = QTableWidgetItem(minutes_to_decimal_str(saldo_t) if saldo_t != 0 else "")
                it_rg.setTextAlignment(Qt.AlignCenter)
                if saldo_t < 0:
                    it_rg.setForeground(QColor("#cc0000"))
                self.table.setItem(row, 13, it_rg)

            state["index"] = end
            if end < rows_total:
                QCoreApplication.processEvents()
                QTimer.singleShot(0, _step)
            else:
                # letzter Batch: Layout frisch anpassen
                QTimer.singleShot(0, self._apply_responsive_layout)

        _step()

    def add_mitarbeiter(self):
        name, ok = QInputDialog.getText(self, "Neuer Mitarbeiter", "Name:")
        if ok and name:
            self.cursor.execute('SELECT 1 FROM kalender WHERE mitarbeiter=? LIMIT 1', (name,))
            if self.cursor.fetchone():
                QMessageBox.warning(self, "Hinweis", f"'{name}' existiert bereits.")
            for kw_num in range(1, last_iso_week(self.aktuelles_jahr) + 1):
                data = []
                for tag_num in range(1, 8):
                    default_status = STATUS[0] if tag_num <= 5 else WEEKEND_STATUS[1]
                    data.append((name, self.aktuelles_jahr, kw_num, tag_num, default_status))
                self.cursor.executemany('''
                    INSERT OR IGNORE INTO kalender (mitarbeiter, jahr, kw, tag, status)
                    VALUES (?, ?, ?, ?, ?)
                ''', data)
            self.conn.commit()
            self.laden()

    def loesche_mitarbeiter(self):
        if self.ausgewaehlter_mitarbeiter:
            name = self.ausgewaehlter_mitarbeiter
            reply = QMessageBox.question(self, "Mitarbeiter löschen",
                                         f"Willst du wirklich den Mitarbeiter '{name}' löschen?",
                                         QMessageBox.Yes | QMessageBox.No,
                                         QMessageBox.No)
            if reply == QMessageBox.Yes:
                self.cursor.execute("DELETE FROM kalender WHERE mitarbeiter=?", (name,))
                self.cursor.execute("DELETE FROM urlaub_kontingent WHERE mitarbeiter=?", (name,))
                self.conn.commit()
                self.laden()
                self.delete_button.setEnabled(False)

    def arbeitszeiten_dialog(self, mitarbeiter, tag):
        self.ensure_rows(mitarbeiter, self.aktuelles_jahr, self.aktuelle_kw)
        dialog = TageszeitenDialog(mitarbeiter, self.aktuelles_jahr, self.aktuelle_kw, tag, self.cursor, self)
        dialog.exec()
        self.laden()

    def arbeitszeiten_gesamt_dialog(self, mitarbeiter):
        self.ensure_rows(mitarbeiter, self.aktuelles_jahr, self.aktuelle_kw)
        dlg = ArbeitszeitenGesamtDialog(mitarbeiter, self.aktuelles_jahr, self.aktuelle_kw, self.cursor, self)
        dlg.exec()
        self.laden()

    def monatsuebersicht_dialog(self, mitarbeiter):
        dlg = MonatsRueckfeierDialog(mitarbeiter, self.cursor, self)
        dlg.updated.connect(self.laden)
        dlg.exec()

    def set_jahr(self, jahr):
        self.aktuelles_jahr = jahr
        max_kw = last_iso_week(self.aktuelles_jahr)
        self.kw_spin.blockSignals(True)
        self.kw_spin.setMaximum(max_kw)
        if self.aktuelle_kw > max_kw:
            self.aktuelle_kw = max_kw
            self.kw_spin.setValue(max_kw)
        self.kw_spin.blockSignals(False)
        self.laden()

    def set_kw(self, kw):
        max_kw = last_iso_week(self.aktuelles_jahr)
        if kw > max_kw:
            kw = max_kw
            self.kw_spin.blockSignals(True)
            self.kw_spin.setValue(kw)
            self.kw_spin.blockSignals(False)
        if kw < 1:
            kw = 1
            self.kw_spin.blockSignals(True)
            self.kw_spin.setValue(kw)
            self.kw_spin.blockSignals(False)
        self.aktuelle_kw = kw
        self.laden()

    def speichern(self):
        QMessageBox.information(self, "Speichern", "Alle Änderungen wurden gespeichert.")

    def closeEvent(self, event):
        self.conn.close()
        event.accept()


# ---------------- Application Entry ----------------
if __name__ == "__main__":
    # High-DPI / Pixmaps und konsistente Rundung aktivieren
    QCoreApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QCoreApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    try:
        from PySide6.QtGui import QGuiApplication
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            QGuiApplication.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(os.path.join(base_dir(), "assets", "appicon.ico")))
    window = ArbeitskalenderGUI()
    window.show()
    sys.exit(app.exec())

               

