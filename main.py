from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import webbrowser
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QDate
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QTableWidget, QTableWidgetItem, QHeaderView,
    QFrame, QComboBox, QDateEdit, QTextEdit, QSpinBox, QDoubleSpinBox,
    QDialog, QDialogButtonBox, QFormLayout, QFileDialog, QMessageBox,
    QStackedWidget, QGridLayout, QCheckBox, QScrollArea, QTabWidget,
    QAbstractItemView,
)

from database import DB_PATH, init_db, connect, next_sequence, audit
import backup_service
from services import (
    authenticate, pediatric_age, normalize_indian_mobile, money, password_hash,
    recommended_vaccine_date, vaccination_due_status, format_vaccine_window,
    format_vaccine_age,
    REPORTED_VACCINATION_STATUS, vaccination_record_status,
)
from secure_auth import (
    RememberedCredentialsError,
    clear_remembered_credentials,
    load_remembered_credentials,
    save_remembered_credentials,
)
from print_service import (
    save_case_paper, save_consultation_receipt, save_pharmacy_receipt,
    save_vaccination_chart, open_pdf, preview_pdf, print_pdf, LOGO_PATH, ASSET_DIR,
)


# Sidebar sections: (section title, [(nav item, icon, shortcut hint)]).
NAV_SECTIONS = [
    ("FRONT DESK", [
        ("Dashboard", "◆", ""),
        ("Patients", "▤", "F2 register · F3 records"),
        ("Billing & Pharmacy", "₹", "F5 consultation · F6 pharmacy · F7 inventory"),
    ]),
    ("CARE & OUTREACH", [
        ("Vaccination Management", "✓", "F8"),
        ("Communications", "◉", "F4"),
    ]),
    ("ADMIN", [
        ("Reports", "▥", ""),
        ("Settings", "⚙", ""),
    ]),
]
NAV_ITEMS = [(label, icon) for _, items in NAV_SECTIONS for label, icon, _ in items]

# Grouped sidebar items hold several pages as tabs: item -> [page labels in tab order].
NAV_TABS = {
    "Patients": ["Patient Records", "Patient Registration"],
    "Billing & Pharmacy": ["Consultation Billing", "Pharmacy Billing", "Medicine Inventory"],
    "Settings": ["Settings", "Backup and Restore"],
}
TAB_TITLES = {
    "Patient Records": "Patient Records",
    "Patient Registration": "Register New Patient",
    "Consultation Billing": "Consultation Bill",
    "Pharmacy Billing": "Pharmacy Bill",
    "Medicine Inventory": "Medicine Inventory",
    "Settings": "Clinic Settings",
    "Backup and Restore": "Backup and Restore",
}

# Brand palette shared with the printed bills (see print_service.py).
BRAND_NAVY = "#273367"
BRAND_MAGENTA = "#CF207D"
BRAND_PURPLE = "#883A9F"
BRAND_PINK = "#FB8BB3"


def logo_label(width: int) -> QLabel | None:
    if not LOGO_PATH.exists():
        return None
    pixmap = QPixmap(str(LOGO_PATH))
    if pixmap.isNull():
        return None
    label = QLabel()
    label.setPixmap(pixmap.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation))
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def receipt_file(bill_number: str, kind: str) -> Path:
    directory = Path(tempfile.gettempdir()) / "BabiesAndChildrensClinic" / "Receipts"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{kind.title()}_Receipt_{bill_number}.pdf"
    if kind == "consultation":
        save_consultation_receipt(bill_number, path, DB_PATH)
    else:
        save_pharmacy_receipt(bill_number, path, DB_PATH)
    return path


def selected_bill_number(history: QTableWidget, latest_bill: str | None) -> str | None:
    selected = history.selectionModel().selectedRows()
    if selected:
        return history.item(selected[0].row(), 0).text()
    return latest_bill


def print_receipt(parent: QWidget, bill_number: str | None, kind: str) -> None:
    if not bill_number:
        QMessageBox.warning(parent, "Receipt", "Finalize a bill or select one from the billing history.")
        return
    try:
        path = receipt_file(bill_number, kind)
        preview_pdf(path, parent)
    except (OSError, RuntimeError) as exc:
        QMessageBox.critical(parent, "Print preview failed", f"Could not preview or print the receipt:\n{exc}")


def open_receipt(parent: QWidget, bill_number: str | None, kind: str) -> None:
    if not bill_number:
        QMessageBox.warning(parent, "Receipt", "Select a finalized bill first.")
        return
    try:
        path = receipt_file(bill_number, kind)
        open_pdf(path)
    except OSError as exc:
        QMessageBox.critical(parent, "Open failed", f"Could not open the receipt PDF:\n{exc}")


def reveal_receipt_in_file_manager(pdf_path: Path) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer.exe", f"/select,{pdf_path}"])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(pdf_path)])
    else:
        subprocess.Popen(["xdg-open", str(pdf_path.parent)])


def show_receipt_options(parent: QWidget, main, bill_number: str, kind: str) -> None:
    """After finalizing any bill: Print / Preview, Send via WhatsApp, or Close."""
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(f"{kind.title()} bill finalized")
    extra = " and inventory has been updated" if kind == "pharmacy" else ""
    dialog.setText(f"Bill {bill_number} is finalized{extra}.")
    print_button = dialog.addButton("Print / Preview", QMessageBox.ButtonRole.AcceptRole)
    whatsapp_button = (
        dialog.addButton("Send via WhatsApp", QMessageBox.ButtonRole.ActionRole) if main is not None else None
    )
    dialog.addButton("Close", QMessageBox.ButtonRole.RejectRole)
    dialog.exec()
    clicked = dialog.clickedButton()
    if clicked is print_button:
        print_receipt(parent, bill_number, kind)
    elif whatsapp_button is not None and clicked is whatsapp_button:
        send_receipt_via_whatsapp(parent, main, bill_number, kind)


def show_pharmacy_receipt_options(parent: QWidget, bill_number: str, main=None) -> None:
    show_receipt_options(parent, main, bill_number, "pharmacy")


INSTAGRAM_INVITATION = "Follow us on Instagram for baby care videos and child health updates."


def with_instagram_invitation(message, instagram_url=None):
    if instagram_url is None:
        con = connect()
        row = con.execute("SELECT value FROM settings WHERE key='instagram_url'").fetchone()
        con.close()
        instagram_url = row["value"] if row else ""
    instagram_url = instagram_url.strip()
    message = message.strip()
    if not instagram_url or instagram_url in message:
        return message
    return f"{message}\n\n{INSTAGRAM_INVITATION}\n{instagram_url}"


def launch_whatsapp_message(phone_digits: str, message: str) -> tuple[bool, str, str]:
    text = urllib.parse.quote(message)
    desktop_url = f"whatsapp://send?phone={phone_digits}&text={text}"
    web_url = f"https://wa.me/{phone_digits}?text={text}"
    desktop_error = ""
    try:
        if sys.platform == "win32":
            startfile = getattr(os, "startfile", None)
            if startfile is None:
                raise OSError("Windows URL protocol launching is unavailable.")
            startfile(desktop_url)
        elif not webbrowser.open(desktop_url):
            raise OSError("The WhatsApp Desktop link was not opened.")
        return True, "WhatsApp Desktop", ""
    except (OSError, webbrowser.Error) as exc:
        desktop_error = str(exc)

    try:
        if webbrowser.open(web_url):
            return True, "WhatsApp Web", ""
    except (OSError, webbrowser.Error) as exc:
        return False, "Manual", str(exc)
    return False, "Manual", desktop_error or "Could not open WhatsApp Desktop or WhatsApp Web."


def send_receipt_via_whatsapp(parent: QWidget, main, bill_number: str | None, kind: str) -> None:
    if not bill_number:
        QMessageBox.warning(parent, "Receipt", "Finalize a bill or select one from the billing history.")
        return

    con = connect()
    table_name = "consultation_bills" if kind == "consultation" else "pharmacy_bills"
    bill = con.execute(
        f"SELECT b.*,p.full_name,p.title,p.mobile_number,p.patient_id "
        f"FROM {table_name} b JOIN patients p ON p.patient_id=b.patient_id "
        "WHERE b.bill_number=?",
        (bill_number,),
    ).fetchone()
    preferences = con.execute(
        "SELECT whatsapp_receipts FROM communication_preferences WHERE patient_id=?",
        (bill["patient_id"],),
    ).fetchone() if bill else None
    clinic_phone = con.execute(
        "SELECT value FROM settings WHERE key='clinic_phone'"
    ).fetchone()
    con.close()

    if not bill:
        QMessageBox.warning(parent, "Receipt", "The selected bill could not be found.")
        return
    if not preferences or not preferences["whatsapp_receipts"]:
        QMessageBox.warning(parent, "Consent", "WhatsApp receipt consent is not enabled for this patient.")
        return
    phone = normalize_indian_mobile(bill["mobile_number"] or "")
    digits = "".join(character for character in phone if character.isdigit())
    if len(digits) != 12 or not digits.startswith("91"):
        QMessageBox.warning(parent, "Recipient", "A valid Indian mobile number is required to open WhatsApp.")
        return

    try:
        pdf_path = receipt_file(bill_number, kind)
    except OSError as exc:
        QMessageBox.critical(parent, "Receipt error", f"Could not generate the receipt PDF:\n{exc}")
        return

    clinic = "Dr. Deepa - Babies and Children's Clinic"
    message = (
        "Dear Parent,\n\n"
        f"Thank you for visiting {clinic}.\n"
        "Please find your requested receipt attached.\n\n"
        f"Contact: {clinic_phone['value'] if clinic_phone else '+91 8125775323'}"
    )
    message = with_instagram_invitation(message)
    opened, sending_mode, error = launch_whatsapp_message(digits, message)
    status = "Opened in WhatsApp" if opened else "Failed"
    file_manager_error = ""
    if opened:
        try:
            reveal_receipt_in_file_manager(pdf_path)
        except OSError as exc:
            file_manager_error = str(exc)

    con = connect()
    con.execute(
        "INSERT INTO communication_history(patient_id,guardian_mobile,category,content,sent_at,sending_mode,status,error_details,attachment_path) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (bill["patient_id"], phone, f"{kind.title()} Receipt", message,
         datetime.now().isoformat(timespec="seconds"), sending_mode, status,
         "; ".join(value for value in (error, f"Could not reveal receipt: {file_manager_error}" if file_manager_error else "") if value), str(pdf_path)),
    )
    audit(
        con,
        main.current_user["username"],
        "Receipt WhatsApp link opened" if opened else "Receipt WhatsApp link failed",
        f"{bill_number}; file manager error: {file_manager_error}" if file_manager_error else bill_number,
    )
    con.commit()
    con.close()

    if opened:
        if file_manager_error:
            QMessageBox.warning(
                parent,
                "WhatsApp opened",
                "The WhatsApp draft opened, but the receipt could not be selected in the file manager. "
                f"{file_manager_error}\n\n"
                "Attach it manually from:\n\n"
                f"{pdf_path}\n\nThe application has not sent the message or attached the PDF.",
            )
        else:
            QMessageBox.information(
                parent,
                "WhatsApp opened",
                "The WhatsApp draft is open and the receipt is selected in the file manager. "
                "Drag the PDF into the chat, review it, and send manually. "
                "The application has not sent the message or attached the PDF.",
            )
    else:
        QMessageBox.warning(parent, "WhatsApp", error)


def table(headers: list[str]) -> QTableWidget:
    t = QTableWidget()
    t.setColumnCount(len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setStretchLastSection(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    return t


def set_rows(t: QTableWidget, rows: list[tuple], columns: int) -> None:
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row[:columns]):
            item = QTableWidgetItem("" if value is None else str(value))
            t.setItem(r, c, item)


class Card(QFrame):
    def __init__(self, title: str, value: str, accent: str = BRAND_PURPLE):
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        title_label = QLabel(title)
        title_label.setObjectName("cardTitle")
        value_label = QLabel(value)
        value_label.setObjectName("cardValue")
        value_label.setStyleSheet(f"color: {accent};")
        layout.addWidget(title_label)
        layout.addWidget(value_label)


class LoginDialog(QDialog):
    def __init__(self, initial_username: str = ""):
        super().__init__()
        self.setWindowTitle("Dr. Deepa - Clinic Login")
        self.setFixedSize(400, 410)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(45, 26, 45, 30)
        logo = logo_label(300)
        if logo:
            layout.addWidget(logo)
        title = QLabel("Clinic Sign In" if logo else "Babies and Children's Clinic")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setObjectName("loginTitle")
        layout.addWidget(title)
        layout.addSpacing(12)
        self.username = QComboBox()
        self.username.setEditable(True)
        self.username.lineEdit().setPlaceholderText("Select username")
        con = connect()
        self.username.addItems([
            row["username"]
            for row in con.execute("SELECT username FROM users WHERE active=1 ORDER BY username")
        ])
        con.close()
        if initial_username:
            self.username.setCurrentText(initial_username)
        self.password = QLineEdit()
        self.password.setPlaceholderText("Password")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self.username)
        layout.addWidget(self.password)
        self.remember_device = QCheckBox("Remember this device securely")
        self.remember_device.setChecked(True)
        layout.addWidget(self.remember_device)
        security_note = QLabel("Saved sign-in is protected by this Windows account.")
        security_note.setWordWrap(True)
        layout.addWidget(security_note)
        button = QPushButton("Sign In")
        button.setObjectName("primary")
        button.clicked.connect(self.accept)
        layout.addWidget(button)
        self.user = None
    def accept(self):
        con = connect()
        self.user = authenticate(con, self.username.currentText().strip(), self.password.text())
        con.close()
        if self.user:
            try:
                if self.remember_device.isChecked():
                    save_remembered_credentials(self.username.currentText().strip(), self.password.text())
                else:
                    clear_remembered_credentials()
            except RememberedCredentialsError as exc:
                QMessageBox.warning(
                    self,
                    "Remember sign-in",
                    f"Sign-in succeeded, but this device could not save or clear the remembered sign-in:\n{exc}",
                )
            super().accept()
        else:
            QMessageBox.warning(self, "Login", "Invalid username or password.")


PATIENT_FIELDS = {
    "title": "Title", "name": "Full name", "gender": "Gender",
    "guardian": "Parent / guardian", "mobile": "Mobile number",
    "alt_mobile": "Alternate mobile", "address": "Address", "allergies": "Known allergies",
    "manual_age": "Manual age (if DOB unavailable)",
    "dob": "Date of birth",
}


def patient_requirements():
    con = connect()
    settings = dict(con.execute("SELECT key,value FROM settings"))
    con.close()
    return {key: key == "mobile" or settings.get("patient_required_" + key, "1" if key == "name" else "0") == "1"
            for key in PATIENT_FIELDS}


def refresh_patient_labels(widget):
    for key, required in patient_requirements().items():
        field = getattr(widget, key)
        if key == "dob":
            field = widget.dob_known.parentWidget()
        label = field.parentWidget().layout().labelForField(field)
        label.setText(PATIENT_FIELDS[key] + (" *" if required else ""))


def validate_patient_fields(widget):
    for key, required in patient_requirements().items():
        if not required:
            continue
        if key == "dob":
            if not widget.dob_known.isChecked():
                QMessageBox.warning(widget, "Required", "Date of birth is required.")
                return False
            continue
        field = getattr(widget, key)
        value = (field.currentText() if isinstance(field, QComboBox)
                 else field.toPlainText() if isinstance(field, QTextEdit) else field.text())
        if key == "manual_age" and widget.dob_known.isChecked():
            continue
        if not value.strip():
            QMessageBox.warning(widget, "Required", PATIENT_FIELDS[key] + " is required.")
            field.setFocus()
            return False
    for key in ("mobile", "alt_mobile"):
        field = getattr(widget, key)
        value = field.text().strip()
        if not value and key == "alt_mobile":
            continue
        # Accept local numbers and the +91 format already stored in patient records.
        compact = re.sub(r"[\s()-]", "", value)
        if not re.fullmatch(r"(?:\+?91)?[0-9]{10}", compact):
            QMessageBox.warning(widget, "Invalid mobile number",
                                PATIENT_FIELDS[key] + " must contain exactly 10 digits, optionally preceded by +91.")
            field.setFocus()
            return False
    return True


def possible_patient_matches(name, mobile):
    name = " ".join(name.split()).casefold()
    mobile = normalize_indian_mobile(mobile)
    con = connect()
    rows = con.execute("SELECT patient_id,full_name,date_of_birth,mobile_number FROM patients ORDER BY full_name").fetchall()
    con.close()
    return [row for row in rows if (name and " ".join((row["full_name"] or "").split()).casefold() == name)
            or (mobile and normalize_indian_mobile(row["mobile_number"] or "") == mobile)]


def confirm_new_patient(parent, matches):
    dialog = QDialog(parent)
    dialog.setWindowTitle("Possible existing patient")
    dialog.resize(650, 340)
    layout = QVBoxLayout(dialog)
    note = QLabel("A child with the same name or mobile number already exists. Check these records first.\nSiblings may share a parent's mobile number: choose Register as new child if this is a different child.")
    note.setWordWrap(True)
    layout.addWidget(note)
    results = table(["Patient ID", "Child's name", "DOB", "Mobile"])
    set_rows(results, [(r["patient_id"],r["full_name"],r["date_of_birth"] or "Unknown",r["mobile_number"] or "") for r in matches], 4)
    layout.addWidget(results)
    actions = QHBoxLayout()
    cancel = QPushButton("Cancel — check Patient Records")
    cancel.clicked.connect(dialog.reject)
    register = QPushButton("Register as new child")
    register.clicked.connect(dialog.accept)
    actions.addWidget(cancel); actions.addWidget(register)
    layout.addLayout(actions)
    return dialog.exec() == QDialog.DialogCode.Accepted


def mark_message_sent(log_id, username):
    con = connect()
    cursor = con.execute(
        "UPDATE communication_history SET status='Sent',confirmed_sent_at=?,confirmed_sent_by=? "
        "WHERE log_id=? AND status='Opened in WhatsApp'",
        (datetime.now().isoformat(timespec="seconds"), username, log_id),
    )
    changed = cursor.rowcount == 1
    if changed:
        audit(con, username, "WhatsApp message marked sent by staff", f"message={log_id}")
    con.commit(); con.close()
    return changed


def mark_queue_message_sent(dialog, category):
    recipient = dialog.recipients[dialog.current_index]
    if not dialog.opened_message:
        return
    con = connect()
    row = con.execute(
        "SELECT log_id FROM communication_history WHERE patient_id=? AND category=? AND content=? "
        "AND status='Opened in WhatsApp' ORDER BY log_id DESC LIMIT 1",
        (recipient["patient_id"], category, dialog.opened_message),
    ).fetchone()
    con.close()
    if row and mark_message_sent(row["log_id"], dialog.parent().main.current_user["username"]):
        dialog.sent_button.setEnabled(False)
        dialog.status.setText("Marked as sent by you. You can continue to the next patient.")
    else:
        QMessageBox.information(dialog,"Message status","No opened draft to mark. Check Communications history.")


CONSENT_GROUPS = [
    ("WhatsApp updates (receipts, reminders, wishes, announcements)",
     ["whatsapp_receipts", "vaccination_reminders", "birthday_wishes", "festival_greetings", "announcements"]),
    ("Promotions & Instagram links", ["promotional_messages", "instagram_links"]),
]


def consent_panel(checkboxes):
    """Two summary ticks over the individual consent checkboxes.

    ``checkboxes`` maps consent field -> QCheckBox. The individual boxes stay the
    source of truth; "Customize each message type" shows them.
    """
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    details = QWidget()
    grid = QGridLayout(details)
    grid.setContentsMargins(24, 0, 0, 0)
    for index, checkbox in enumerate(checkboxes.values()):
        grid.addWidget(checkbox, index // 2, index % 2)
    groups = []
    for label, keys in CONSENT_GROUPS:
        group = QCheckBox(label.replace("&", "&&"))
        members = [checkboxes[key] for key in keys]

        def sync(_=None, group=group, members=members):
            count = sum(member.isChecked() for member in members)
            group.blockSignals(True)
            group.setTristate(0 < count < len(members))
            group.setCheckState(
                Qt.CheckState.Checked if count == len(members)
                else Qt.CheckState.Unchecked if count == 0
                else Qt.CheckState.PartiallyChecked
            )
            group.blockSignals(False)

        def apply(checked, members=members, sync=sync):
            for member in members:
                member.setChecked(checked)
            sync()

        group.clicked.connect(apply)
        for member in members:
            member.toggled.connect(sync)
        sync()
        layout.addWidget(group)
        groups.append(group)
    customize = QPushButton("Customize each message type")
    customize.setCheckable(True)
    customize.setObjectName("linkButton")
    customize.toggled.connect(details.setVisible)
    partial = any(group.checkState() == Qt.CheckState.PartiallyChecked for group in groups)
    details.setVisible(partial)
    customize.setChecked(partial)
    layout.addWidget(customize, alignment=Qt.AlignmentFlag.AlignLeft)
    layout.addWidget(details)
    panel.consent_groups = groups
    return panel


class PatientRegistration(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        form = QFormLayout()
        self.title = QComboBox(); self.title.addItems(["Master", "Miss", ""])
        self.name = QLineEdit()
        self.gender = QComboBox(); self.gender.addItems(["Male", "Female", "Other", ""])
        self.dob = QDateEdit(QDate.currentDate())
        self.dob.setCalendarPopup(True)
        self.dob.setDisplayFormat("dd-MM-yyyy")
        self.dob_known = QCheckBox("Date of birth is known")
        self.dob_known.setChecked(True)
        self.dob_known.toggled.connect(self.dob.setEnabled)
        dob_widget = QWidget()
        dob_layout = QHBoxLayout(dob_widget)
        dob_layout.setContentsMargins(0, 0, 0, 0)
        dob_layout.addWidget(self.dob_known)
        dob_layout.addWidget(self.dob)
        dob_widget.setMaximumHeight(45)
        self.manual_age = QLineEdit()
        self.guardian = QLineEdit()
        self.mobile = QLineEdit()
        self.mobile.setPlaceholderText("10-digit mobile number")
        self.alt_mobile = QLineEdit()
        self.address = QTextEdit(); self.address.setMaximumHeight(55)
        self.allergies = QTextEdit(); self.allergies.setMaximumHeight(55)
        self.whatsapp_receipts = QCheckBox("WhatsApp receipts"); self.whatsapp_receipts.setChecked(True)
        self.vaccination = QCheckBox("Vaccination reminders"); self.vaccination.setChecked(True)
        self.birthday = QCheckBox("Birthday wishes"); self.birthday.setChecked(True)
        self.festival = QCheckBox("Festival greetings"); self.festival.setChecked(True)
        self.announcements = QCheckBox("Clinic announcements"); self.announcements.setChecked(True)
        self.promotions = QCheckBox("Promotional messages")
        self.instagram = QCheckBox("Instagram and social links")
        form.addRow("Title", self.title)
        form.addRow("Full name *", self.name)
        form.addRow("Gender", self.gender)
        form.addRow("Date of birth", dob_widget)
        form.addRow("Manual age (if DOB unavailable)", self.manual_age)
        form.addRow("Parent / guardian", self.guardian)
        form.addRow("Mobile number", self.mobile)
        form.addRow("Alternate mobile", self.alt_mobile)
        form.addRow("Address", self.address)
        form.addRow("Known allergies", self.allergies)
        self.consent_widget = consent_panel({
            "whatsapp_receipts": self.whatsapp_receipts, "vaccination_reminders": self.vaccination,
            "birthday_wishes": self.birthday, "festival_greetings": self.festival,
            "announcements": self.announcements, "promotional_messages": self.promotions,
            "instagram_links": self.instagram,
        })
        form.addRow("Communication consent", self.consent_widget)
        save = QPushButton("Save Patient")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        form.addRow(save)
        left = QFrame(); left.setLayout(form)
        search = QLineEdit(); search.setPlaceholderText("Search name, ID, mobile or guardian...")
        search.textChanged.connect(self.refresh)
        self.results = table(["Patient ID", "Name", "Gender", "Age", "Guardian", "Mobile"])
        layout = QVBoxLayout(self)
        search.hide()
        self.results.hide()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        layout.addWidget(scroll)
        self.gender.currentTextChanged.connect(self.suggest_title)
        self.dob.dateChanged.connect(self.update_age)
        self.search = search
        refresh_patient_labels(self)
        self.refresh("")
    def suggest_title(self, gender):
        self.title.setCurrentText("Master" if gender == "Male" else "Miss" if gender == "Female" else "")
    def update_age(self):
        dob = self.dob.date().toPython().isoformat()
        self.manual_age.setText(pediatric_age(dob))
    def refresh(self, text):
        con = connect()
        q = f"%{text}%"
        rows = con.execute(
            "SELECT patient_id,full_name,gender,date_of_birth,guardian_name,mobile_number FROM patients "
            "WHERE full_name LIKE ? OR patient_id LIKE ? OR guardian_name LIKE ? OR mobile_number LIKE ? "
            "ORDER BY registration_date DESC LIMIT 200", (q,q,q,q)).fetchall()
        con.close()
        output = []
        for r in rows:
            age = pediatric_age(r["date_of_birth"]) if r["date_of_birth"] else "-"
            output.append((r["patient_id"], r["full_name"], r["gender"], age, r["guardian_name"], r["mobile_number"]))
        set_rows(self.results, output, 6)
    def refresh_data(self):
        refresh_patient_labels(self)
        self.refresh(self.search.text())
    def save(self):
        if not validate_patient_fields(self):
            return
        matches = possible_patient_matches(self.name.text(), self.mobile.text())
        if matches and not confirm_new_patient(self, matches):
            return
        con = connect()
        patient_id = next_sequence(con, "patients", "PED", "patient_id")
        dob = self.dob.date().toPython()
        if self.dob_known.isChecked() and dob > date.today():
            con.close()
            QMessageBox.warning(self, "Invalid date", "Date of birth cannot be in the future.")
            return
        dob_text = dob.isoformat() if self.dob_known.isChecked() else None
        con.execute(
            "INSERT INTO patients(patient_id,title,full_name,gender,date_of_birth,manual_age,guardian_name,mobile_number,alternate_mobile,address,allergies,registration_date) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (patient_id, self.title.currentText() or None, self.name.text().strip(),
             self.gender.currentText(), dob_text, self.manual_age.text().strip(),
             self.guardian.text().strip(), normalize_indian_mobile(self.mobile.text()),
             normalize_indian_mobile(self.alt_mobile.text()), self.address.toPlainText().strip(),
             self.allergies.toPlainText().strip(), datetime.now().isoformat(timespec="seconds")))
        con.execute(
            "INSERT INTO communication_preferences(patient_id,whatsapp_receipts,vaccination_reminders,birthday_wishes,"
            "festival_greetings,announcements,promotional_messages,instagram_links,consent_updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (patient_id, int(self.whatsapp_receipts.isChecked()), int(self.vaccination.isChecked()),
             int(self.birthday.isChecked()), int(self.festival.isChecked()),
             int(self.announcements.isChecked()), int(self.promotions.isChecked()),
             int(self.instagram.isChecked()), datetime.now().isoformat(timespec="seconds")))
        audit(con, self.main.current_user["username"], "Patient registered", patient_id)
        con.commit(); con.close()
        choice = QMessageBox.information(
            self, "Saved",
            f"Patient registered: {patient_id}\n\nCreate today's visit and consultation bill now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        self.name.clear(); self.guardian.clear(); self.mobile.clear(); self.alt_mobile.clear()
        self.address.clear(); self.allergies.clear()
        self.refresh("")
        if choice == QMessageBox.StandardButton.Yes and hasattr(self.main, "open_patient_billing"):
            self.main.open_patient_billing("Consultation Billing", patient_id)


class PatientEditDialog(QDialog):
    def __init__(self, patient, preferences, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Patient")
        self.setMinimumWidth(440)
        form = QFormLayout(self)

        self.title = QComboBox()
        self.title.addItems(["", "Master", "Miss"])
        self.title.setEditable(True)
        self.title.setCurrentText(patient["title"] or "")
        self.name = QLineEdit(patient["full_name"] or "")
        self.gender = QComboBox()
        self.gender.addItems(["", "Male", "Female", "Other"])
        self.gender.setEditable(True)
        self.gender.setCurrentText(patient["gender"] or "")

        self.dob_known = QCheckBox("Date of birth is known")
        self.dob_known.setChecked(bool(patient["date_of_birth"]))
        self.dob = QDateEdit()
        self.dob.setCalendarPopup(True)
        self.dob.setDisplayFormat("dd-MM-yyyy")
        dob_date = QDate.fromString(patient["date_of_birth"] or "", "yyyy-MM-dd")
        self.dob.setDate(dob_date if dob_date.isValid() else QDate.currentDate())
        self.dob.setEnabled(self.dob_known.isChecked())
        dob_row = QHBoxLayout()
        dob_row.addWidget(self.dob_known)
        dob_row.addWidget(self.dob)
        dob_widget = QWidget()
        dob_widget.setLayout(dob_row)
        self.dob_known.toggled.connect(self.dob.setEnabled)

        self.manual_age = QLineEdit(patient["manual_age"] or "")
        self.guardian = QLineEdit(patient["guardian_name"] or "")
        self.mobile = QLineEdit(patient["mobile_number"] or "")
        self.mobile.setPlaceholderText("10-digit mobile number")
        self.alt_mobile = QLineEdit(patient["alternate_mobile"] or "")
        self.address = QTextEdit()
        self.address.setPlainText(patient["address"] or "")
        self.address.setMaximumHeight(65)
        self.allergies = QTextEdit()
        self.allergies.setPlainText(patient["allergies"] or "")
        self.allergies.setMaximumHeight(65)

        self.registration_date = QDateEdit()
        self.registration_date.setCalendarPopup(True)
        self.registration_date.setDisplayFormat("dd-MM-yyyy")
        registration_date = QDate.fromString(
            (patient["registration_date"] or "")[:10], "yyyy-MM-dd"
        )
        self.registration_date.setDate(
            registration_date if registration_date.isValid() else QDate.currentDate()
        )
        self.active = QCheckBox("Active patient")
        self.active.setChecked(bool(patient["active"]))

        self.consents = {
            "whatsapp_receipts": QCheckBox("WhatsApp receipts"),
            "vaccination_reminders": QCheckBox("Vaccination reminders"),
            "birthday_wishes": QCheckBox("Birthday wishes"),
            "festival_greetings": QCheckBox("Festival greetings"),
            "announcements": QCheckBox("Clinic announcements"),
            "promotional_messages": QCheckBox("Promotional messages"),
            "instagram_links": QCheckBox("Instagram and social links"),
        }
        for key, checkbox in self.consents.items():
            checkbox.setChecked(bool(preferences[key]) if preferences else key not in {
                "promotional_messages", "instagram_links"
            })

        form.addRow("Patient ID", QLabel(patient["patient_id"]))
        form.addRow("Title", self.title)
        form.addRow("Full name *", self.name)
        form.addRow("Gender", self.gender)
        form.addRow("Date of birth", dob_widget)
        form.addRow("Manual age (if DOB unavailable)", self.manual_age)
        form.addRow("Parent / guardian", self.guardian)
        form.addRow("Mobile number", self.mobile)
        form.addRow("Alternate mobile", self.alt_mobile)
        form.addRow("Address", self.address)
        form.addRow("Known allergies", self.allergies)
        form.addRow("Registration date", self.registration_date)
        form.addRow("", self.active)
        form.addRow("Communication consent", consent_panel(self.consents))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.dob.dateChanged.connect(self.update_age)
        self.dob_known.toggled.connect(self.update_age)
        refresh_patient_labels(self)

    def update_age(self):
        if self.dob_known.isChecked():
            self.manual_age.setText(pediatric_age(self.dob.date().toPython().isoformat()))

    def accept(self):
        if not validate_patient_fields(self):
            return
        if self.dob_known.isChecked() and self.dob.date() > QDate.currentDate():
            QMessageBox.warning(self, "Invalid date", "Date of birth cannot be in the future.")
            return
        if self.registration_date.date() > QDate.currentDate():
            QMessageBox.warning(self, "Invalid date", "Hospital registration date cannot be in the future.")
            return
        super().accept()

    def patient_values(self):
        dob = self.dob.date().toPython().isoformat() if self.dob_known.isChecked() else None
        return {
            "title": self.title.currentText() or None,
            "full_name": self.name.text().strip(),
            "gender": self.gender.currentText() or None,
            "date_of_birth": dob,
            "manual_age": self.manual_age.text().strip() or None,
            "guardian_name": self.guardian.text().strip() or None,
            "mobile_number": normalize_indian_mobile(self.mobile.text()) or None,
            "alternate_mobile": normalize_indian_mobile(self.alt_mobile.text()) or None,
            "address": self.address.toPlainText().strip() or None,
            "allergies": self.allergies.toPlainText().strip() or None,
            "registration_date": self.registration_date.date().toPython().isoformat(),
            "active": int(self.active.isChecked()),
        }

    def preference_values(self):
        return {key: int(checkbox.isChecked()) for key, checkbox in self.consents.items()}


def update_patient_record(con, patient_id, values, preferences, updated_by):
    cursor = con.execute(
        "UPDATE patients SET title=?,full_name=?,gender=?,date_of_birth=?,manual_age=?,guardian_name=?,"
        "mobile_number=?,alternate_mobile=?,address=?,allergies=?,registration_date=?,active=? "
        "WHERE patient_id=?",
        (
            values["title"], values["full_name"], values["gender"], values["date_of_birth"],
            values["manual_age"], values["guardian_name"], values["mobile_number"],
            values["alternate_mobile"], values["address"], values["allergies"],
            values["registration_date"], values["active"], patient_id,
        ),
    )
    if cursor.rowcount == 0:
        raise ValueError("This patient record no longer exists.")
    con.execute(
        "INSERT INTO communication_preferences(patient_id,whatsapp_receipts,vaccination_reminders,"
        "birthday_wishes,festival_greetings,announcements,promotional_messages,instagram_links,consent_updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(patient_id) DO UPDATE SET "
        "whatsapp_receipts=excluded.whatsapp_receipts,vaccination_reminders=excluded.vaccination_reminders,"
        "birthday_wishes=excluded.birthday_wishes,festival_greetings=excluded.festival_greetings,"
        "announcements=excluded.announcements,promotional_messages=excluded.promotional_messages,"
        "instagram_links=excluded.instagram_links,consent_updated_at=excluded.consent_updated_at",
        (
            patient_id, preferences["whatsapp_receipts"], preferences["vaccination_reminders"],
            preferences["birthday_wishes"], preferences["festival_greetings"],
            preferences["announcements"], preferences["promotional_messages"],
            preferences["instagram_links"], datetime.now().isoformat(timespec="seconds"),
        ),
    )
    audit(con, updated_by, "Patient details updated", patient_id)


class PatientRecords(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        top = QHBoxLayout()
        self.search = QLineEdit(); self.search.setPlaceholderText("Search patient...")
        self.search.textChanged.connect(self.refresh)
        top.addWidget(self.search)
        self.patients = table(["Patient ID", "Name", "DOB", "Age", "Guardian", "Mobile"])
        self.visits = table(["Visit ID", "Date", "Type", "Weight", "Height", "Temperature"])
        self.patients.itemSelectionChanged.connect(self.show_visits)
        actions = QHBoxLayout()
        edit = QPushButton("Edit Selected Patient"); edit.clicked.connect(self.edit_patient)
        new_visit = QPushButton("Create New Visit"); new_visit.clicked.connect(self.create_visit)
        case = QPushButton("Print Case Paper"); case.clicked.connect(self.print_case)
        consult = QPushButton("Consultation Bill"); consult.clicked.connect(lambda: self.main.open_patient_billing("Consultation Billing", self.selected_patient(), self.selected_visit()))
        pharmacy = QPushButton("Pharmacy Bill"); pharmacy.clicked.connect(lambda: self.main.open_patient_billing("Pharmacy Billing", self.selected_patient(), self.selected_visit()))
        for b in [edit, new_visit, case, consult, pharmacy]: actions.addWidget(b)
        layout = QVBoxLayout(self)
        layout.addLayout(top); layout.addWidget(self.patients)
        layout.addLayout(actions); layout.addWidget(self.visits)
        self.refresh("")
    def refresh(self, text):
        selected_patient = self.selected_patient()
        con = connect()
        q = f"%{text}%"
        rows = con.execute(
            "SELECT * FROM patients WHERE full_name LIKE ? OR patient_id LIKE ? OR mobile_number LIKE ? "
            "OR guardian_name LIKE ? ORDER BY registration_date DESC", (q,q,q,q)).fetchall()
        con.close()
        set_rows(self.patients, [(r["patient_id"], r["full_name"], r["date_of_birth"] or "-",
                                   pediatric_age(r["date_of_birth"]) if r["date_of_birth"] else r["manual_age"],
                                   r["guardian_name"], r["mobile_number"]) for r in rows], 6)
        if selected_patient:
            for row in range(self.patients.rowCount()):
                if self.patients.item(row, 0).text() == selected_patient:
                    self.patients.selectRow(row)
                    break
    def refresh_data(self):
        self.refresh(self.search.text())
        self.show_visits()
    def selected_patient(self):
        row = self.patients.currentRow()
        if row < 0: return None
        return self.patients.item(row, 0).text()
    def selected_visit(self):
        row = self.visits.currentRow()
        return self.visits.item(row, 0).text() if row >= 0 else None
    def edit_patient(self):
        patient_id = self.selected_patient()
        if not patient_id:
            QMessageBox.warning(self, "Select Patient", "Select a patient to edit.")
            return
        con = connect()
        patient = con.execute(
            "SELECT * FROM patients WHERE patient_id=?", (patient_id,)
        ).fetchone()
        preferences = con.execute(
            "SELECT * FROM communication_preferences WHERE patient_id=?", (patient_id,)
        ).fetchone()
        con.close()
        if not patient:
            QMessageBox.warning(self, "Patient not found", "This patient record no longer exists.")
            self.refresh(self.search.text())
            return
        dialog = PatientEditDialog(patient, preferences, self)
        if not dialog.exec():
            dialog.deleteLater()
            return
        values = dialog.patient_values()
        preference_values = dialog.preference_values()
        dialog.deleteLater()
        con = connect()
        try:
            update_patient_record(
                con, patient_id, values, preference_values,
                self.main.current_user["username"],
            )
            con.commit()
        except (sqlite3.Error, ValueError) as exc:
            con.rollback()
            QMessageBox.critical(self, "Save failed", f"Could not update the patient:\n{exc}")
            return
        finally:
            con.close()
        self.refresh(self.search.text())
        QMessageBox.information(self, "Saved", "Patient details updated.")
    def show_visits(self):
        pid = self.selected_patient()
        if not pid:
            self.visits.setRowCount(0); return
        con = connect()
        rows = con.execute("SELECT * FROM visits WHERE patient_id=? ORDER BY visit_date DESC", (pid,)).fetchall()
        con.close()
        set_rows(self.visits, [(r["visit_id"], r["visit_date"], r["visit_type"], r["weight"] or "",
                                r["height"] or "", r["temperature"] or "") for r in rows], 6)
    def create_visit(self):
        pid = self.selected_patient()
        if not pid:
            QMessageBox.warning(self, "Select Patient", "Select a patient first.")
            return
        dialog = QDialog(self); dialog.setWindowTitle("Create Visit"); dialog.setMinimumWidth(380)
        form = QFormLayout(dialog)
        kind = QComboBox(); kind.addItems(["New Consultation", "Follow-up"])
        weight = QDoubleSpinBox(); weight.setRange(0, 300); weight.setDecimals(2)
        height = QDoubleSpinBox(); height.setRange(0, 250); height.setDecimals(1)
        temp = QDoubleSpinBox(); temp.setRange(0, 120); temp.setDecimals(1)
        form.addRow("Visit type", kind); form.addRow("Weight (kg)", weight)
        form.addRow("Height (cm)", height); form.addRow("Temperature (°F)", temp)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            con = connect()
            visit_id = next_sequence(con, "visits", "VIS", "visit_id")
            con.execute("INSERT INTO visits(visit_id,patient_id,visit_date,visit_type,doctor_name,weight,height,temperature,payment_status) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (visit_id, pid, datetime.now().isoformat(timespec="seconds"), kind.currentText(),
                         "Dr. Deepa", weight.value() or None, height.value() or None, temp.value() or None, "Not Paid"))
            audit(con, self.main.current_user["username"], "Visit created", f"{pid} {visit_id}")
            con.commit(); con.close()
            self.show_visits()
            QMessageBox.information(self, "Saved", f"Visit created: {visit_id}")
    def print_case(self):
        pid = self.selected_patient()
        if not pid or self.visits.currentRow() < 0:
            QMessageBox.warning(self, "Select", "Select a patient and visit.")
            return
        vid = self.visits.item(self.visits.currentRow(), 0).text()
        directory = Path(tempfile.gettempdir()) / "BabiesAndChildrensClinic" / "CasePapers"
        path = directory / f"Case_{vid}.pdf"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            save_case_paper(pid, vid, path)
            preview_pdf(path, self)
        except (OSError, RuntimeError) as exc:
            QMessageBox.critical(self, "Print failed", f"Could not preview or print the case paper:\n{exc}")


NEW_VISIT = "__new_visit__"


def _short_date(value):
    try:
        return datetime.fromisoformat(value).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return value or "-"


class ConsultationBilling(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        form = QFormLayout()
        self.patient_search = QLineEdit(); self.patient_search.setPlaceholderText("Search patient by name, ID or mobile...")
        self.patient = QComboBox()
        self.refresh_patients()
        self.visit = QComboBox()
        self.kind = QComboBox(); self.kind.addItems(["New Consultation", "Follow-up"])
        self.fee = QSpinBox(); self.fee.setRange(0, 10000000); self.fee.setPrefix("₹ ")
        self.discount = QSpinBox(); self.discount.setRange(0, 10000000); self.discount.setPrefix("₹ ")
        self.mode = QComboBox(); self.mode.addItems(["Cash", "UPI", "Card"])
        form.addRow("Find patient", self.patient_search); form.addRow("Patient", self.patient); form.addRow("Visit", self.visit)
        form.addRow("Consultation type", self.kind); form.addRow("Fee", self.fee)
        followup_note = QLabel(
            "The type defaults from the previous paid consultation and configured follow-up window; "
            "you can change it if needed."
        )
        followup_note.setWordWrap(True)
        form.addRow(followup_note)
        form.addRow("Discount (optional)", self.discount); form.addRow("Payment mode", self.mode)
        save = QPushButton("Finalize && Save"); save.setObjectName("primary"); save.clicked.connect(self.save)
        printb = QPushButton("Reprint Selected Receipt"); printb.clicked.connect(self.print_current_receipt)
        whatsapp = QPushButton("Send Selected via WhatsApp"); whatsapp.clicked.connect(self.send_current_receipt)
        form.addRow(save, printb)
        form.addRow(whatsapp)
        self.patient.currentIndexChanged.connect(self.refresh_visits)
        self.patient_search.textChanged.connect(self.filter_patients)
        self.visit.currentIndexChanged.connect(self.refresh_consultation_type)
        self.kind.currentTextChanged.connect(self.update_fee)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        self.history = table(["Bill", "Patient", "Visit", "Date", "Total", "Status"])
        layout.addWidget(self.history)
        self.last_bill = None
        self.refresh_visits(); self.refresh_history(); self.update_fee()
    def refresh_patients(self):
        selected = self.patient.currentData()
        self.patient.clear()
        con = connect()
        for r in con.execute("SELECT patient_id,full_name,mobile_number FROM patients ORDER BY full_name"):
            self.patient.addItem(f"{r['patient_id']} - {r['full_name']} - {r['mobile_number'] or ''}", r["patient_id"])
        con.close()
        if selected: self.set_patient(selected)
    def filter_patients(self, text):
        query = text.strip().casefold()
        selected = self.patient.currentData()
        con = connect()
        rows = con.execute("SELECT patient_id,full_name,mobile_number FROM patients ORDER BY full_name").fetchall()
        con.close()
        self.patient.blockSignals(True)
        self.patient.clear()
        for r in rows:
            label = f"{r['patient_id']} - {r['full_name']} - {r['mobile_number'] or ''}"
            if not query or query in label.casefold(): self.patient.addItem(label, r["patient_id"])
        index = self.patient.findData(selected)
        if index >= 0: self.patient.setCurrentIndex(index)
        elif self.patient.count(): self.patient.setCurrentIndex(0)
        self.patient.blockSignals(False)
        self.refresh_visits()
    def set_patient(self, patient_id):
        index = self.patient.findData(patient_id)
        if index >= 0: self.patient.setCurrentIndex(index)
    def set_context(self, patient_id=None, visit_id=None):
        if patient_id:
            self.patient_search.clear()
            self.filter_patients("")
            self.set_patient(patient_id)
        if visit_id:
            index = self.visit.findData(visit_id)
            if index >= 0: self.visit.setCurrentIndex(index)
    def refresh_data(self):
        self.refresh_patients()
        self.filter_patients(self.patient_search.text())
        self.refresh_history()
    def refresh_visits(self):
        self.visit.blockSignals(True)
        self.visit.clear()
        pid = self.patient.currentData()
        if not pid:
            self.visit.blockSignals(False)
            self.refresh_consultation_type()
            return
        self.visit.addItem("New visit today (created when you finalize)", NEW_VISIT)
        con = connect()
        rows = con.execute(
            "SELECT visit_id,visit_date,payment_status FROM visits WHERE patient_id=? "
            "ORDER BY visit_date DESC,visit_id DESC", (pid,)
        ).fetchall()
        con.close()
        for r in rows:
            paid = "Paid" if (r["payment_status"] or "").lower() == "paid" else "Not paid"
            self.visit.addItem(f"{r['visit_id']}  ·  {_short_date(r['visit_date'])}  ·  {paid}", r["visit_id"])
        # Use today's visit if it was created but not yet billed; otherwise start a new one.
        latest = rows[0] if rows else None
        reuse = (
            latest is not None
            and (latest["visit_date"] or "")[:10] == date.today().isoformat()
            and (latest["payment_status"] or "").lower() != "paid"
        )
        self.visit.setCurrentIndex(1 if reuse else 0)
        self.visit.blockSignals(False)
        self.refresh_consultation_type()

    def refresh_consultation_type(self):
        consultation_type = "New Consultation"
        patient_id = self.patient.currentData()
        visit_id = self.visit.currentData()
        if patient_id and visit_id:
            con = connect()
            window_days = int(con.execute(
                "SELECT value FROM settings WHERE key='followup_window_days'"
            ).fetchone()[0])
            if visit_id == NEW_VISIT:
                current_visit = {"visit_date": datetime.now().isoformat(timespec="seconds")}
                previous_visit = con.execute(
                    "SELECT v.visit_date FROM visits v "
                    "JOIN consultation_bills b ON b.visit_id=v.visit_id "
                    "WHERE b.patient_id=? AND b.cancelled=0 AND UPPER(b.payment_status)='PAID' "
                    "AND v.visit_date<=? ORDER BY v.visit_date DESC,v.visit_id DESC LIMIT 1",
                    (patient_id, current_visit["visit_date"]),
                ).fetchone()
            else:
                current_visit = con.execute(
                    "SELECT visit_date FROM visits WHERE visit_id=? AND patient_id=?",
                    (visit_id, patient_id),
                ).fetchone()
                previous_visit = con.execute(
                    "SELECT v.visit_date FROM visits v "
                    "JOIN consultation_bills b ON b.visit_id=v.visit_id "
                    "WHERE b.patient_id=? AND b.cancelled=0 AND UPPER(b.payment_status)='PAID' "
                    "AND (v.visit_date<? OR (v.visit_date=? AND v.visit_id<?)) "
                    "ORDER BY v.visit_date DESC,v.visit_id DESC LIMIT 1",
                    (patient_id, current_visit["visit_date"], current_visit["visit_date"], visit_id),
                ).fetchone() if current_visit else None
            con.close()
            if current_visit and previous_visit:
                current_date = date.fromisoformat(current_visit["visit_date"][:10])
                previous_date = date.fromisoformat(previous_visit["visit_date"][:10])
                days_since_previous = (current_date - previous_date).days
                if 0 <= days_since_previous <= window_days:
                    consultation_type = "Follow-up"
        self.kind.blockSignals(True)
        self.kind.setCurrentText(consultation_type)
        self.kind.blockSignals(False)
        self.update_fee()

    def update_fee(self):
        con = connect()
        key = "new_consultation_fee_cents" if self.kind.currentText() == "New Consultation" else "followup_consultation_fee_cents"
        cents = int(con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()[0])
        con.close()
        self.fee.setValue(cents // 100)
    def save(self):
        pid = self.patient.currentData(); vid = self.visit.currentData()
        if not pid or not vid:
            QMessageBox.warning(self, "Required", "Select a patient.")
            return
        fee = self.fee.value() * 100; discount = self.discount.value() * 100
        if discount > fee:
            QMessageBox.warning(self, "Invalid", "Discount cannot exceed fee.")
            return
        con = connect()
        now = datetime.now().isoformat(timespec="seconds")
        if vid == NEW_VISIT:
            doctor = con.execute("SELECT value FROM settings WHERE key='doctor_name'").fetchone()
            vid = next_sequence(con, "visits", "VIS", "visit_id")
            con.execute(
                "INSERT INTO visits(visit_id,patient_id,visit_date,visit_type,doctor_name,payment_status) "
                "VALUES(?,?,?,?,?,?)",
                (vid, pid, now, self.kind.currentText(), doctor["value"] if doctor else "Dr. Deepa", "Not Paid"),
            )
            audit(con, self.main.current_user["username"], "Visit created", f"{pid} {vid} (consultation billing)")
        bill = next_sequence(con, "consultation_bills", "CON", "bill_number")
        con.execute("INSERT INTO consultation_bills(bill_number,patient_id,visit_id,bill_date,fee_cents,discount_cents,total_cents,payment_mode,payment_status,created_by)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (bill,pid,vid,now,fee,discount,fee-discount,self.mode.currentText(),"PAID",self.main.current_user["username"]))
        con.execute("UPDATE visits SET payment_status='Paid' WHERE visit_id=?", (vid,))
        audit(con, self.main.current_user["username"], "Consultation bill finalized", bill)
        con.commit(); con.close()
        self.last_bill = bill
        self.discount.setValue(0); self.refresh_history(); self.refresh_visits()
        show_receipt_options(self, self.main, bill, "consultation")
    def print_current_receipt(self):
        bill = selected_bill_number(self.history, self.last_bill)
        print_receipt(self, bill, "consultation")
    def send_current_receipt(self):
        bill = selected_bill_number(self.history, self.last_bill)
        send_receipt_via_whatsapp(self, self.main, bill, "consultation")
    def refresh_history(self):
        con = connect()
        rows = con.execute("SELECT b.*,p.full_name FROM consultation_bills b JOIN patients p USING(patient_id) "
                           "ORDER BY b.bill_date DESC LIMIT 200").fetchall(); con.close()
        set_rows(self.history, [(r["bill_number"],r["full_name"],r["visit_id"],r["bill_date"],
                                 money(r["total_cents"]),r["payment_status"]) for r in rows], 6)


class MedicineInventory(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        top = QHBoxLayout()
        self.search = QLineEdit(); self.search.setPlaceholderText("Search medicines...")
        self.search.textChanged.connect(self.refresh)
        add = QPushButton("Add Medicine"); add.setObjectName("primary"); add.clicked.connect(self.add_medicine)
        top.addWidget(self.search); top.addWidget(add)
        self.table = table(["Medicine Name", "Selling Price", "Available Quantity", "Status"])
        self.table.itemSelectionChanged.connect(self.selected)
        actions = QHBoxLayout()
        edit = QPushButton("Edit"); edit.clicked.connect(self.edit_medicine)
        stock = QPushButton("Add Stock"); stock.clicked.connect(self.add_stock)
        correct = QPushButton("Correct Quantity"); correct.clicked.connect(self.correct_stock)
        deactivate = QPushButton("Deactivate"); deactivate.clicked.connect(self.deactivate)
        for b in [edit,stock,correct,deactivate]: actions.addWidget(b)
        layout = QVBoxLayout(self); layout.addLayout(top); layout.addWidget(self.table); layout.addLayout(actions)
        self.refresh("")
    def refresh(self, text):
        con = connect()
        q = f"%{text}%"
        threshold = int(con.execute("SELECT value FROM settings WHERE key='low_stock_threshold'").fetchone()[0])
        rows = con.execute("SELECT * FROM medicines WHERE active_status=1 AND medicine_name LIKE ? "
                           "ORDER BY medicine_name", (q,)).fetchall(); con.close()
        set_rows(self.table, [(r["medicine_name"], money(r["selling_price_cents"]), r["available_quantity"],
                               "Low stock" if r["available_quantity"] <= threshold else "Available") for r in rows], 4)
    def refresh_data(self):
        self.refresh(self.search.text())
    def selected_id(self):
        row = self.table.currentRow()
        if row < 0: return None
        name = self.table.item(row, 0).text()
        con = connect(); r = con.execute("SELECT medicine_id FROM medicines WHERE medicine_name=?", (name,)).fetchone(); con.close()
        return r["medicine_id"] if r else None
    def add_medicine(self):
        dialog = QDialog(self); dialog.setWindowTitle("Add Medicine"); form = QFormLayout(dialog)
        name = QLineEdit(); price = QSpinBox(); price.setRange(0,10000000); price.setPrefix("₹ ")
        qty = QSpinBox(); qty.setRange(0,1000000)
        form.addRow("Medicine Name", name); form.addRow("Selling Price", price); form.addRow("Quantity",qty)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            if not name.text().strip(): return
            con = connect()
            try:
                now=datetime.now().isoformat(timespec="seconds")
                con.execute("INSERT INTO medicines(medicine_name,selling_price_cents,available_quantity,active_status,created_at,updated_at)"
                            " VALUES(?,?,?,?,?,?)",(name.text().strip(),price.value()*100,qty.value(),1,now,now))
                con.commit()
                audit(con,self.main.current_user["username"],"Medicine added",name.text().strip())
                con.commit()
            except Exception as e:
                QMessageBox.warning(self,"Duplicate","Medicine could not be added. The name may already exist.")
            finally: con.close()
            self.refresh("")
    def edit_medicine(self):
        mid=self.selected_id()
        if not mid: QMessageBox.warning(self,"Select","Select a medicine."); return
        con=connect(); r=con.execute("SELECT * FROM medicines WHERE medicine_id=?", (mid,)).fetchone()
        dialog=QDialog(self); dialog.setWindowTitle("Edit Medicine"); form=QFormLayout(dialog)
        name=QLineEdit(r["medicine_name"]); price=QSpinBox(); price.setRange(0,10000000); price.setValue(r["selling_price_cents"]//100); price.setPrefix("₹ ")
        form.addRow("Medicine Name",name); form.addRow("Selling Price",price)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            con.execute("UPDATE medicines SET medicine_name=?,selling_price_cents=?,updated_at=? WHERE medicine_id=?",
                        (name.text().strip(),price.value()*100,datetime.now().isoformat(timespec="seconds"),mid))
            audit(con,self.main.current_user["username"],"Medicine edited",name.text().strip()); con.commit()
        con.close(); self.refresh("")
    def add_stock(self):
        mid=self.selected_id()
        if not mid: return
        con=connect(); r=con.execute("SELECT * FROM medicines WHERE medicine_id=?",(mid,)).fetchone(); con.close()
        dialog=QDialog(self); form=QFormLayout(dialog); add=QSpinBox(); add.setRange(1,1000000)
        form.addRow("Existing quantity", QLabel(str(r["available_quantity"]))); form.addRow("Additional quantity",add)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            con=connect(); con.execute("UPDATE medicines SET available_quantity=available_quantity+?,updated_at=? WHERE medicine_id=?",
                                       (add.value(),datetime.now().isoformat(timespec="seconds"),mid))
            con.execute("INSERT INTO stock_movements(medicine_id,quantity_change,reason,created_at,created_by) VALUES(?,?,?,?,?)",
                        (mid,add.value(),"Stock replenishment",datetime.now().isoformat(timespec="seconds"),self.main.current_user["username"]))
            audit(con,self.main.current_user["username"],"Stock added",f"{r['medicine_name']} +{add.value()}"); con.commit(); con.close()
        self.refresh("")
    def correct_stock(self):
        mid=self.selected_id()
        if not mid: return
        con=connect(); r=con.execute("SELECT * FROM medicines WHERE medicine_id=?",(mid,)).fetchone(); con.close()
        dialog=QDialog(self); form=QFormLayout(dialog); qty=QSpinBox(); qty.setRange(0,1000000); qty.setValue(r["available_quantity"])
        form.addRow("Correct quantity",qty)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            change=qty.value()-r["available_quantity"]; con=connect()
            con.execute("UPDATE medicines SET available_quantity=?,updated_at=? WHERE medicine_id=?",
                        (qty.value(),datetime.now().isoformat(timespec="seconds"),mid))
            con.execute("INSERT INTO stock_movements(medicine_id,quantity_change,reason,created_at,created_by) VALUES(?,?,?,?,?)",
                        (mid,change,"Stock correction",datetime.now().isoformat(timespec="seconds"),self.main.current_user["username"]))
            audit(con,self.main.current_user["username"],"Stock corrected",f"{r['medicine_name']} to {qty.value()}"); con.commit(); con.close()
        self.refresh("")
    def deactivate(self):
        mid=self.selected_id()
        if not mid: return
        if QMessageBox.question(self,"Deactivate","Deactivate this medicine?") != QMessageBox.StandardButton.Yes: return
        con=connect(); con.execute("UPDATE medicines SET active_status=0,updated_at=? WHERE medicine_id=?",
                                   (datetime.now().isoformat(timespec="seconds"),mid)); con.commit(); con.close(); self.refresh("")
    def selected(self): pass


class PharmacyBilling(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main=main
        self.tabs=QTabWidget()
        billing_page=QWidget()
        top=QFormLayout()
        self.patient_search=QLineEdit(); self.patient_search.setPlaceholderText("Search patient by name, ID or mobile...")
        self.patient=QComboBox()
        self.visit=QComboBox(); self.refresh_patients()
        top.addRow("Find patient",self.patient_search); top.addRow("Patient",self.patient); top.addRow("Visit",self.visit)
        search=QHBoxLayout(); self.medicine_search=QLineEdit(); self.medicine_search.setPlaceholderText("Search medicine...")
        self.quantity=QSpinBox(); self.quantity.setRange(1,1000); self.quantity.setPrefix("Qty ")
        add=QPushButton("Add to Bill"); add.setObjectName("primary"); add.clicked.connect(self.add_line)
        search.addWidget(self.medicine_search); search.addWidget(self.quantity); search.addWidget(add)
        self.medicines=table(["Medicine","Price","Available"])
        self.medicines.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.medicines.itemDoubleClicked.connect(lambda item:self.add_line())
        self.medicine_search.textChanged.connect(self.refresh_medicines)
        self.bill=table(["Medicine","Quantity","Unit Price","Amount"])
        discount=QHBoxLayout(); discount.addWidget(QLabel("Discount"))
        self.discount=QSpinBox(); self.discount.setRange(0,1000000); self.discount.setPrefix("₹ ")
        discount.addWidget(self.discount); self.mode=QComboBox(); self.mode.addItems(["Cash","UPI","Card"])
        discount.addWidget(QLabel("Payment")); discount.addWidget(self.mode)
        finalize=QPushButton("Finalize Bill"); finalize.setObjectName("primary"); finalize.clicked.connect(self.finalize)
        printb=QPushButton("Print Receipt"); printb.clicked.connect(self.print_current_receipt)
        whatsapp=QPushButton("Send via WhatsApp"); whatsapp.clicked.connect(self.send_current_receipt)
        discount.addWidget(finalize); discount.addWidget(printb); discount.addWidget(whatsapp)
        self.total_label=QLabel("Subtotal: ₹0.00"); self.total_label.setObjectName("cardValue")
        layout=QVBoxLayout(billing_page); layout.addLayout(top); layout.addLayout(search)
        layout.addWidget(self.medicines); layout.addWidget(self.bill); layout.addLayout(discount); layout.addWidget(self.total_label)
        history_page=QWidget()
        history_layout=QVBoxLayout(history_page)
        self.history_search=QLineEdit()
        self.history_search.setPlaceholderText("Search bill number, patient name, patient ID or mobile...")
        self.history_search.textChanged.connect(self.refresh_history)
        self.history=table(["Bill Number","Patient ID","Patient Name","Visit","Date","Total","Status"])
        self.history.itemDoubleClicked.connect(lambda item:self.print_current_receipt())
        history_actions=QHBoxLayout()
        print_selected=QPushButton("Print Selected Receipt")
        print_selected.clicked.connect(self.print_current_receipt)
        send_selected=QPushButton("Send Selected via WhatsApp")
        send_selected.clicked.connect(self.send_current_receipt)
        history_actions.addWidget(print_selected)
        history_actions.addWidget(send_selected)
        history_layout.addWidget(self.history_search)
        history_layout.addWidget(self.history)
        history_layout.addLayout(history_actions)
        self.tabs.addTab(billing_page,"New Pharmacy Bill")
        self.tabs.addTab(history_page,"Pharmacy Bill History")
        outer=QVBoxLayout(self); outer.addWidget(self.tabs)
        self.patient.currentIndexChanged.connect(self.refresh_visits)
        self.patient_search.textChanged.connect(self.filter_patients)
        self.medicine_search.returnPressed.connect(self.add_line)
        self.medicines.itemSelectionChanged.connect(self.select_medicine)
        self.lines=[]; self.last_bill=None
        self.refresh_visits(); self.refresh_medicines(""); self.refresh_history("")
    def refresh_patients(self):
        selected=self.patient.currentData()
        self.patient.clear(); con=connect()
        for r in con.execute("SELECT patient_id,full_name,mobile_number FROM patients ORDER BY full_name"):
            self.patient.addItem(f"{r['patient_id']} - {r['full_name']} - {r['mobile_number'] or ''}",r["patient_id"])
        con.close()
        if selected:self.set_patient(selected)
    def filter_patients(self,text):
        query=text.strip().casefold(); selected=self.patient.currentData(); con=connect()
        rows=con.execute("SELECT patient_id,full_name,mobile_number FROM patients ORDER BY full_name").fetchall(); con.close()
        self.patient.blockSignals(True); self.patient.clear()
        for r in rows:
            label=f"{r['patient_id']} - {r['full_name']} - {r['mobile_number'] or ''}"
            if not query or query in label.casefold():self.patient.addItem(label,r["patient_id"])
        index=self.patient.findData(selected)
        if index>=0:self.patient.setCurrentIndex(index)
        elif self.patient.count():self.patient.setCurrentIndex(0)
        self.patient.blockSignals(False); self.refresh_visits()
    def set_patient(self,patient_id):
        index=self.patient.findData(patient_id)
        if index>=0:self.patient.setCurrentIndex(index)
    def set_context(self,patient_id=None,visit_id=None):
        if patient_id:
            self.patient_search.clear()
            self.filter_patients("")
            self.set_patient(patient_id)
        if visit_id:
            index=self.visit.findData(visit_id)
            if index>=0:self.visit.setCurrentIndex(index)
    def refresh_data(self):
        self.refresh_patients()
        self.filter_patients(self.patient_search.text())
        self.refresh_medicines(self.medicine_search.text())
        self.refresh_history(self.history_search.text())
    def refresh_history(self,text):
        query=f"%{text}%"
        con=connect()
        rows=con.execute(
            "SELECT b.bill_number,b.patient_id,p.full_name,b.visit_id,b.bill_date,b.total_cents,b.payment_status "
            "FROM pharmacy_bills b JOIN patients p ON p.patient_id=b.patient_id "
            "WHERE b.bill_number LIKE ? OR b.patient_id LIKE ? OR p.full_name LIKE ? OR p.mobile_number LIKE ? "
            "ORDER BY b.bill_date DESC LIMIT 500",
            (query,query,query,query),
        ).fetchall()
        con.close()
        set_rows(self.history,[
            (r["bill_number"],r["patient_id"],r["full_name"],r["visit_id"],r["bill_date"],
             money(r["total_cents"]),r["payment_status"])
            for r in rows
        ],7)
    def refresh_visits(self):
        self.visit.clear(); pid=self.patient.currentData()
        if not pid:return
        con=connect()
        for r in con.execute("SELECT visit_id FROM visits WHERE patient_id=? ORDER BY visit_date DESC,visit_id DESC",(pid,)):
            self.visit.addItem(r["visit_id"],r["visit_id"])
        con.close()
        if self.visit.count():self.visit.setCurrentIndex(0)
    def refresh_medicines(self,text):
        con=connect(); q=f"%{text}%"
        rows=con.execute("SELECT * FROM medicines WHERE active_status=1 AND medicine_name LIKE ? ORDER BY medicine_name",(q,)).fetchall(); con.close()
        set_rows(self.medicines,[(r["medicine_name"],money(r["selling_price_cents"]),r["available_quantity"]) for r in rows],3)
    def select_medicine(self):
        row=self.medicines.currentRow()
        if row>=0:
            name=self.medicines.item(row,0).text()
    def add_line(self):
        row=self.medicines.currentRow()
        if row<0: QMessageBox.warning(self,"Select","Select a medicine."); return
        name=self.medicines.item(row,0).text(); con=connect()
        r=con.execute("SELECT * FROM medicines WHERE medicine_name=?",(name,)).fetchone(); con.close()
        qty=self.quantity.value()
        if qty>r["available_quantity"]: QMessageBox.warning(self,"Insufficient stock","Quantity exceeds available stock."); return
        existing=next((x for x in self.lines if x["medicine_id"]==r["medicine_id"]),None)
        if existing:
            existing["quantity"]+=qty
            if existing["quantity"]>r["available_quantity"]: QMessageBox.warning(self,"Insufficient stock","Quantity exceeds available stock."); return
        else:
            self.lines.append({"medicine_id":r["medicine_id"],"medicine_name":r["medicine_name"],"quantity":qty,"unit_price":r["selling_price_cents"]})
        self.render_lines()
    def render_lines(self):
        set_rows(self.bill,[(x["medicine_name"],x["quantity"],money(x["unit_price"]),money(x["quantity"]*x["unit_price"])) for x in self.lines],4)
        subtotal=sum(x["quantity"]*x["unit_price"] for x in self.lines)
        discount=self.discount.value()*100
        self.total_label.setText(f"Subtotal: {money(subtotal)}  |  Discount: {money(discount) if discount else '-'}  |  Total: {money(max(subtotal-discount,0))}")
    def finalize(self):
        if not self.lines: QMessageBox.warning(self,"Required","Add at least one medicine."); return
        pid=self.patient.currentData(); vid=self.visit.currentData()
        if not pid or not vid: QMessageBox.warning(self,"Required","Select patient and visit."); return
        subtotal=sum(x["quantity"]*x["unit_price"] for x in self.lines); discount=self.discount.value()*100
        if discount>subtotal: QMessageBox.warning(self,"Invalid","Discount cannot exceed subtotal."); return
        con=connect()
        finalized_bill = None
        try:
            con.execute("BEGIN")
            for x in self.lines:
                current=con.execute("SELECT available_quantity FROM medicines WHERE medicine_id=?", (x["medicine_id"],)).fetchone()[0]
                if current<x["quantity"]: raise ValueError("Stock changed; insufficient quantity")
            bill=next_sequence(con,"pharmacy_bills","PHM","bill_number"); now=datetime.now().isoformat(timespec="seconds")
            con.execute("INSERT INTO pharmacy_bills(bill_number,patient_id,visit_id,bill_date,subtotal_cents,discount_cents,total_cents,payment_mode,payment_status,created_by)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?)",(bill,pid,vid,now,subtotal,discount,subtotal-discount,self.mode.currentText(),"PAID",self.main.current_user["username"]))
            for x in self.lines:
                amount=x["quantity"]*x["unit_price"]
                con.execute("INSERT INTO pharmacy_bill_items(bill_number,medicine_id,medicine_name,quantity,unit_price_cents,amount_cents)"
                            " VALUES(?,?,?,?,?,?)",(bill,x["medicine_id"],x["medicine_name"],x["quantity"],x["unit_price"],amount))
                con.execute("UPDATE medicines SET available_quantity=available_quantity-?,updated_at=? WHERE medicine_id=?",
                            (x["quantity"],now,x["medicine_id"]))
                con.execute("INSERT INTO stock_movements(medicine_id,quantity_change,reason,reference_id,created_at,created_by)"
                            " VALUES(?,?,?,?,?,?)",(x["medicine_id"],-x["quantity"],"Pharmacy bill",bill,now,self.main.current_user["username"]))
            audit(con,self.main.current_user["username"],"Pharmacy bill finalized",bill)
            con.commit()
            self.last_bill=bill
            finalized_bill = bill
        except Exception as e:
            con.rollback(); QMessageBox.critical(self,"Transaction failed",str(e))
        finally: con.close()
        if finalized_bill:
            self.lines=[]; self.discount.setValue(0); self.render_lines(); self.refresh_medicines("")
            self.refresh_history(self.history_search.text())
            show_pharmacy_receipt_options(self,finalized_bill,self.main)
    def print_current_receipt(self):
        bill=selected_bill_number(self.history,self.last_bill)
        print_receipt(self,bill,"pharmacy")
    def open_current_receipt(self):
        bill=selected_bill_number(self.history,self.last_bill)
        open_receipt(self,bill,"pharmacy")
    def send_current_receipt(self):
        bill=selected_bill_number(self.history,self.last_bill)
        send_receipt_via_whatsapp(self,self.main,bill,"pharmacy")


DEFAULT_DUE_REMINDER_TEMPLATE = (
    "Dear {Guardian Name},\n\n"
    "This is a vaccination reminder for {Patient Name}:\n"
    "{Vaccine Details}\n\n"
    "Please contact the clinic to discuss an appointment. This is a reminder only."
)


def due_reminder_message(template, recipient):
    details = "\n".join(
        f"- {item['vaccine']} (Dose {item['dose']}) - {item['due']} ({item['status']})"
        for item in recipient["vaccines"]
    )
    replacements = {
        "{Patient Name}": recipient["patient_name"],
        "{Patient Title}": recipient["patient_title"] or "",
        "{Patient ID}": recipient["patient_id"],
        "{Guardian Name}": recipient["guardian_name"] or "Parent/Guardian",
        "{Vaccine Details}": details,
        "{Vaccine List}": ", ".join(item["vaccine"] for item in recipient["vaccines"]),
        "{Vaccine}": ", ".join(item["vaccine"] for item in recipient["vaccines"]),
        "{Dose}": ", ".join(str(item["dose"]) for item in recipient["vaccines"]),
        "{Due Date}": ", ".join(item["due"] for item in recipient["vaccines"]),
        "{Status}": ", ".join(item["status"] for item in recipient["vaccines"]),
    }
    for placeholder, value in replacements.items():
        template = template.replace(placeholder, value)
    return with_instagram_invitation(template)


class DueReminderQueueDialog(QDialog):
    def __init__(self, recipients, open_message, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Personalized WhatsApp Reminder Queue")
        self.setMinimumSize(680, 620)
        self.recipients = recipients
        self.open_message = open_message
        self.current_index = 0
        self.opened_message = None

        layout = QVBoxLayout(self)
        self.position = QLabel()
        layout.addWidget(self.position)
        layout.addWidget(QLabel("Edit the shared template. Each patient's vaccine details are filled in separately."))
        self.template = QTextEdit()
        self.template.setPlainText(DEFAULT_DUE_REMINDER_TEMPLATE)
        self.template.setMaximumHeight(170)
        layout.addWidget(self.template)
        layout.addWidget(QLabel(
            "Placeholders: {Patient Name}, {Patient Title}, {Patient ID}, {Guardian Name}, "
            "{Vaccine Details}, {Vaccine List}, {Vaccine}, {Dose}, {Due Date}, {Status}"
        ))
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        layout.addWidget(QLabel("Personalized preview"))
        layout.addWidget(self.preview)
        self.status = QLabel("Open each WhatsApp draft, review/send it manually, then continue to the next patient.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        actions = QHBoxLayout()
        self.open_button = QPushButton("Open This Message in WhatsApp")
        self.open_button.setObjectName("primary")
        self.open_button.clicked.connect(self.open_current)
        self.next_button = QPushButton("Next Patient")
        self.next_button.setEnabled(False)
        self.next_button.clicked.connect(self.next_recipient)
        self.sent_button = QPushButton("I sent this - mark as sent")
        self.sent_button.setEnabled(False)
        self.sent_button.clicked.connect(lambda: mark_queue_message_sent(self, "Vaccination Reminder"))
        close_button = QPushButton("Close Queue")
        close_button.clicked.connect(self.reject)
        actions.addWidget(self.open_button)
        actions.addWidget(self.sent_button)
        actions.addWidget(self.next_button)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        self.template.textChanged.connect(self.update_preview)
        self.update_preview()

    def update_preview(self):
        recipient = self.recipients[self.current_index]
        self.position.setText(
            f"Patient {self.current_index + 1} of {len(self.recipients)}: "
            f"{recipient['patient_name']}"
        )
        message = due_reminder_message(self.template.toPlainText(), recipient)
        self.preview.setPlainText(message)
        if self.opened_message != message:
            self.opened_message = None
            self.next_button.setEnabled(False)
            self.sent_button.setEnabled(False)
            self.status.setText("Open this draft, review/send it manually, then continue to the next patient.")

    def open_current(self):
        message = self.preview.toPlainText().strip()
        if not message:
            QMessageBox.warning(self, "Message required", "Enter a reminder message before opening WhatsApp.")
            return
        if self.open_message(self.recipients[self.current_index], message):
            self.opened_message = message
            self.next_button.setEnabled(True)
            self.sent_button.setEnabled(True)
            self.status.setText(
                "WhatsApp opened. Review and send the message there; then choose Next Patient. "
                "The app cannot verify whether it was sent."
            )

    def next_recipient(self):
        if self.opened_message != self.preview.toPlainText().strip():
            return
        if self.current_index + 1 == len(self.recipients):
            self.accept()
            return
        self.current_index += 1
        self.opened_message = None
        self.update_preview()


class VaccinationManagement(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main=main
        self.can_edit=self.main.current_user["role"] in ("admin","doctor")
        self.tabs=QTabWidget()
        outer=QVBoxLayout(self); outer.addWidget(self.tabs)

        schedule_page=QWidget(); schedule_layout=QVBoxLayout(schedule_page)
        schedule_note=QLabel("Sorted by recommended age. Doses at the same age follow their sequence. Confirm the clinic-provided IAP 2020-21 schedule remains appropriate for clinic use.")
        schedule_note.setWordWrap(True); schedule_layout.addWidget(schedule_note)
        schedule_actions=QHBoxLayout()
        self.add_vaccine_button=QPushButton("Add Vaccine Dose"); self.add_vaccine_button.clicked.connect(self.add_vaccine)
        self.edit_vaccine_button=QPushButton("Modify Selected"); self.edit_vaccine_button.clicked.connect(self.edit_vaccine)
        self.deactivate_vaccine_button=QPushButton("Deactivate Selected"); self.deactivate_vaccine_button.clicked.connect(self.deactivate_vaccine)
        self.blank_chart_button=QPushButton("Print Blank Schedule"); self.blank_chart_button.clicked.connect(self.print_blank_chart)
        for button in (self.add_vaccine_button,self.edit_vaccine_button,self.deactivate_vaccine_button):
            button.setVisible(self.can_edit); schedule_actions.addWidget(button)
        schedule_actions.addWidget(self.blank_chart_button)
        schedule_layout.addLayout(schedule_actions)
        self.master=table(["Age group","Vaccine","Dose","Booster","Interval (days)","Routine","Active","Sequence","ID"])
        self.master.setColumnHidden(7,True)
        self.master.setColumnHidden(8,True)
        schedule_layout.addWidget(self.master)
        self.tabs.addTab(schedule_page,"Doctor Schedule")

        chart_page=QWidget(); chart_layout=QVBoxLayout(chart_page)
        patient_actions=QHBoxLayout()
        self.patient=QComboBox()
        patient_actions.addWidget(QLabel("Patient")); patient_actions.addWidget(self.patient,1)
        self.generate_dob_button=QPushButton("Generate From DOB"); self.generate_dob_button.clicked.connect(lambda:self.generate_chart(False))
        self.fresh_chart_button=QPushButton("Create Fresh Chart"); self.fresh_chart_button.clicked.connect(lambda:self.generate_chart(True))
        for button in (self.generate_dob_button,self.fresh_chart_button):
            button.setVisible(self.can_edit); patient_actions.addWidget(button)
        chart_layout.addLayout(patient_actions)
        chart_note=QLabel("Doses scheduled before the hospital registration date are marked Past, not Overdue. Only doses that become due after registration can be Overdue. For doses reported from elsewhere, an unknown date is marked for verification. Check the vaccination card; overdue dates are not catch-up recommendations.")
        chart_note.setWordWrap(True); chart_layout.addWidget(chart_note)
        chart_actions=QHBoxLayout()
        self.modify_record_button=QPushButton("Modify Selected"); self.modify_record_button.clicked.connect(self.modify_record)
        self.not_applicable_button=QPushButton("Mark Not Applicable"); self.not_applicable_button.clicked.connect(self.mark_not_applicable)
        self.record_button=QPushButton("Mark Given / Record Dose"); self.record_button.clicked.connect(self.record_completed)
        self.print_chart_button=QPushButton("Print Patient Chart"); self.print_chart_button.clicked.connect(self.print_patient_chart)
        for button in (self.modify_record_button,self.not_applicable_button,self.record_button):
            button.setVisible(self.can_edit); chart_actions.addWidget(button)
        chart_actions.addWidget(self.print_chart_button)
        chart_layout.addLayout(chart_actions)
        self.records=table(["Record ID","Recommended Age","Vaccine","Dose","Proposed Date / Window","Doctor Approved","Given","Actual Date","Status","Location","Remarks"])
        self.records.setColumnHidden(0,True)
        self.records.itemChanged.connect(self.vaccination_check_changed)
        chart_layout.addWidget(self.records)
        self.tabs.addTab(chart_page,"Patient Chart")

        due_page=QWidget(); due_layout=QVBoxLayout(due_page)
        due_note=QLabel("1. Select a vaccine row below.  2. Click Open reminder in WhatsApp.  3. Review the draft and press Send in WhatsApp.\nFor several patients, select rows and choose Prepare selected reminders.\nThis list shows doses due today, overdue since registration, or due in the next 30 days. If a patient is missing, open Patient Chart and create/check their vaccination chart first.")
        due_note.setWordWrap(True); due_layout.addWidget(due_note)
        self.due_search=QLineEdit(); self.due_search.setPlaceholderText("Filter patient, ID, vaccine or mobile...")
        self.due_search.textChanged.connect(self.refresh_due)
        due_layout.addWidget(self.due_search)
        self.due_table=table(["Due Date","Status","Patient ID","Patient","Vaccine","Dose","Guardian Mobile","Record ID"])
        self.due_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.due_table.setColumnHidden(2,True); self.due_table.setColumnHidden(7,True)
        due_layout.addWidget(self.due_table)
        due_actions=QHBoxLayout()
        select_all_due_button=QPushButton("Select All Visible")
        select_all_due_button.clicked.connect(self.select_all_due)
        clear_due_selection_button=QPushButton("Clear Selection")
        clear_due_selection_button.clicked.connect(self.due_table.clearSelection)
        self.queue_due_button=QPushButton("Send reminders to selected")
        self.queue_due_button.setObjectName("primary")
        self.queue_due_button.setToolTip("Opens one WhatsApp draft per family; works for one or many rows.")
        self.queue_due_button.clicked.connect(self.queue_due_messages)
        self.call_due_button=QPushButton("Copy Number for Call"); self.call_due_button.clicked.connect(self.copy_due_number)
        refresh_due_button=QPushButton("Refresh"); refresh_due_button.clicked.connect(lambda:self.refresh_due(self.due_search.text()))
        due_actions.addWidget(select_all_due_button)
        due_actions.addWidget(clear_due_selection_button)
        due_actions.addWidget(self.queue_due_button)
        due_actions.addWidget(self.call_due_button)
        due_actions.addWidget(refresh_due_button)
        due_layout.addLayout(due_actions)
        message_history = QPushButton("Message history / mark a reminder as sent")
        message_history.clicked.connect(lambda: self.main.navigate("Communications"))
        due_layout.addWidget(message_history)
        self.tabs.addTab(due_page,"Due & Reminders")

        self.patient.currentIndexChanged.connect(self.refresh_records)
        self.refresh_patients()
        self.refresh_master(); self.refresh_records(); self.refresh_due("")

    def refresh_patients(self):
        selected = self.patient.currentData()
        self.patient.blockSignals(True)
        self.patient.clear()
        self.patient.addItem("Select patient", "")
        con=connect()
        for r in con.execute("SELECT patient_id,full_name FROM patients ORDER BY full_name"):
            self.patient.addItem(f"{r['patient_id']} - {r['full_name']}",r["patient_id"])
        con.close()
        index = self.patient.findData(selected) if selected else 0
        self.patient.setCurrentIndex(max(index, 0))
        self.patient.blockSignals(False)

    def refresh_data(self):
        self.refresh_patients()
        self.refresh_master()
        self.refresh_records()
        self.refresh_due(self.due_search.text())

    def refresh_master(self):
        con=connect()
        query="SELECT * FROM vaccine_master"
        if not self.can_edit:
            query+=" WHERE active_status=1"
        rows=con.execute(
            query
            + " ORDER BY CASE age_unit WHEN 'Days' THEN 0 WHEN 'Weeks' THEN 1 "
              "WHEN 'Months' THEN 2 WHEN 'Years' THEN 3 ELSE 4 END,"
              "COALESCE(recommended_age_max,recommended_age),display_order,"
              "recommended_age,vaccine_name,dose_number"
        ).fetchall()
        con.close()
        set_rows(self.master,[
            (format_vaccine_age(r["recommended_age"],r["recommended_age_max"],r["age_unit"]),
             r["vaccine_name"],
             r["dose_number"],
             "Yes" if r["booster"] else "No",r["interval_days"],
             "Routine" if r["routine"] else "Optional","Active" if r["active_status"] else "Inactive",
             r["display_order"],r["vaccine_id"])
            for r in rows
        ],9)
        row = 0
        while row < self.master.rowCount():
            age_item = self.master.item(row, 0)
            end = row + 1
            while (
                end < self.master.rowCount()
                and self.master.item(end, 0).text() == age_item.text()
            ):
                end += 1
            if end - row > 1:
                self.master.setSpan(row, 0, end - row, 1)
            age_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            font = age_item.font()
            font.setBold(True)
            age_item.setFont(font)
            age_item.setBackground(QColor("#F7F0FC"))
            row = end

    def add_vaccine(self):
        self.edit_vaccine_record(None)

    def selected_vaccine_id(self):
        row=self.master.currentRow()
        if row<0:return None
        return int(self.master.item(row,8).text())

    def edit_vaccine(self):
        vaccine_id=self.selected_vaccine_id()
        if vaccine_id is None:
            QMessageBox.warning(self,"Select","Select a vaccine dose first."); return
        self.edit_vaccine_record(vaccine_id)

    def edit_vaccine_record(self,vaccine_id):
        con=connect()
        existing=con.execute("SELECT * FROM vaccine_master WHERE vaccine_id=?",(vaccine_id,)).fetchone() if vaccine_id else None
        con.close()
        d=QDialog(self); d.setWindowTitle("Modify Vaccine Dose" if existing else "Add Vaccine Dose"); d.setMinimumWidth(430)
        f=QFormLayout(d)
        name=QLineEdit(existing["vaccine_name"] if existing else "")
        age=QSpinBox(); age.setRange(0,100); age.setValue(existing["recommended_age"] if existing else 0)
        age_max=QSpinBox(); age_max.setRange(0,100); age_max.setSpecialValueText("Single age")
        age_max.setValue(existing["recommended_age_max"] or 0 if existing else 0)
        unit=QComboBox(); unit.addItems(["Days","Weeks","Months","Years"])
        if existing:unit.setCurrentText(existing["age_unit"])
        dose=QSpinBox(); dose.setRange(0,20); dose.setValue(existing["dose_number"] if existing else 1)
        booster=QCheckBox("Booster"); booster.setChecked(bool(existing["booster"]) if existing else False)
        interval=QSpinBox(); interval.setRange(0,3650); interval.setValue(existing["interval_days"] if existing else 0)
        routine=QCheckBox("Routine"); routine.setChecked(bool(existing["routine"]) if existing else True)
        order=QSpinBox(); order.setRange(0,1000); order.setValue(existing["display_order"] if existing else 0)
        active=QCheckBox("Active in current schedule"); active.setChecked(bool(existing["active_status"]) if existing else True)
        notes=QTextEdit(existing["notes"] if existing else ""); notes.setMaximumHeight(60)
        f.addRow("Vaccine name",name); f.addRow("Age from",age); f.addRow("Age through (optional)",age_max); f.addRow("Age unit",unit)
        f.addRow("Dose number",dose); f.addRow("",booster); f.addRow("Interval after previous dose (days)",interval)
        f.addRow("",routine); f.addRow("Display order",order); f.addRow("",active); f.addRow("Doctor notes",notes)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel); f.addRow(buttons)
        buttons.accepted.connect(d.accept); buttons.rejected.connect(d.reject)
        if not d.exec():return
        if not name.text().strip():
            QMessageBox.warning(self,"Required","Vaccine name is required."); return
        if age_max.value() and age_max.value()<age.value():
            QMessageBox.warning(self,"Invalid age range","Age through must be equal to or greater than Age from."); return
        values=(name.text().strip(),age.value(),age_max.value() or None,unit.currentText(),dose.value(),int(booster.isChecked()),
                interval.value(),int(routine.isChecked()),order.value(),int(active.isChecked()),notes.toPlainText().strip())
        con=connect(); now=datetime.now().isoformat(timespec="seconds")
        if vaccine_id:
            con.execute("UPDATE vaccine_master SET vaccine_name=?,recommended_age=?,recommended_age_max=?,age_unit=?,dose_number=?,booster=?,interval_days=?,routine=?,display_order=?,active_status=?,notes=? WHERE vaccine_id=?",(*values,vaccine_id))
            action="Vaccine schedule dose modified"
        else:
            con.execute("INSERT INTO vaccine_master(vaccine_name,recommended_age,recommended_age_max,age_unit,dose_number,booster,interval_days,routine,display_order,active_status,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?)",values)
            action="Vaccine schedule dose added"
        age_text=f"{values[1]}-{values[2]} {values[3]}" if values[2] else f"{values[1]} {values[3]}"
        audit(con,self.main.current_user["username"],action,f"{values[0]} dose {values[4]} at {age_text}; {now}")
        con.commit(); con.close(); self.refresh_master(); self.refresh_due(self.due_search.text())

    def deactivate_vaccine(self):
        vaccine_id=self.selected_vaccine_id()
        if vaccine_id is None:
            QMessageBox.warning(self,"Select","Select a vaccine dose first."); return
        if QMessageBox.question(self,"Deactivate vaccine","Remove this dose from future charts? Existing patient records will be preserved.")!=QMessageBox.StandardButton.Yes:return
        con=connect()
        row=con.execute("SELECT vaccine_name,dose_number FROM vaccine_master WHERE vaccine_id=?",(vaccine_id,)).fetchone()
        con.execute("UPDATE vaccine_master SET active_status=0 WHERE vaccine_id=?",(vaccine_id,))
        audit(con,self.main.current_user["username"],"Vaccine dose deactivated",f"{row['vaccine_name']} dose {row['dose_number']}")
        con.commit(); con.close(); self.refresh_master()

    def refresh_records(self):
        pid=self.patient.currentData()
        con=connect()
        rows=con.execute(
            "SELECT pv.*,p.registration_date,vm.recommended_age,vm.recommended_age_max,vm.age_unit "
            "FROM patient_vaccinations pv JOIN patients p ON p.patient_id=pv.patient_id "
            "LEFT JOIN vaccine_master vm ON vm.vaccine_id=pv.vaccine_id "
            "WHERE pv.patient_id=? ORDER BY COALESCE(pv.approved_due_date,pv.proposed_due_date),pv.vaccine_name,pv.dose_number",
            (pid,),
        ).fetchall() if pid else []
        con.close()
        statuses=[]
        for row in rows:
            status=row["status"]
            due=row["approved_due_date"] or row["proposed_due_date"]
            if due and status in ("Upcoming","Due","Overdue","Past"):
                due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
                registered=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None
                status=vaccination_due_status(
                    date.fromisoformat(due),
                    due_end=date.fromisoformat(due_end) if due_end else None,
                    registration_date=registered,
                )
            statuses.append(status)
        self.records.blockSignals(True)
        set_rows(self.records,[
            (r["record_id"],
             f"{r['recommended_age']}-{r['recommended_age_max']} {r['age_unit']}" if r["recommended_age_max"] is not None
             else (f"{r['recommended_age']} {r['age_unit']}" if r["recommended_age"] is not None else "-"),
             r["vaccine_name"],r["dose_number"],
             format_vaccine_window(r["proposed_due_date"],r["proposed_due_end_date"]),
             r["approved_due_date"] or "-","",r["actual_date"] or "-",statuses[index],
             r["location"] or "-",r["remarks"] or "")
            for index,r in enumerate(rows)
        ],11)
        for index,row in enumerate(rows):
            check=QTableWidgetItem()
            if self.can_edit:
                check.setFlags(check.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            else:
                check.setFlags(check.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            if row["status"]=="Completed":
                check.setCheckState(Qt.CheckState.Checked)
                check.setToolTip("Given; recorded administration date is shown.")
            elif row["status"]==REPORTED_VACCINATION_STATUS:
                check.setCheckState(Qt.CheckState.PartiallyChecked)
                check.setToolTip("Reported by parent as given elsewhere; administration date is unknown. Verify from the vaccination card.")
            else:
                check.setCheckState(Qt.CheckState.Unchecked)
                check.setToolTip("Tick to record this dose as given.")
            self.records.setItem(index,6,check)
        self.records.blockSignals(False)

    def vaccination_check_changed(self,item):
        if item.column()!=6:return
        record_id=int(self.records.item(item.row(),0).text())
        con=connect()
        row=con.execute(
            "SELECT pv.*,p.registration_date FROM patient_vaccinations pv "
            "JOIN patients p ON p.patient_id=pv.patient_id WHERE pv.record_id=?",
            (record_id,),
        ).fetchone()
        con.close()
        if not row:
            self.refresh_records(); return
        if item.checkState()==Qt.CheckState.Unchecked:
            if row["status"] not in ("Completed",REPORTED_VACCINATION_STATUS):
                return
            answer=QMessageBox.question(
                self,"Undo given status",
                "Remove the recorded/reported given status? The dose will return to its scheduled state.",
            )
            if answer!=QMessageBox.StandardButton.Yes:
                self.refresh_records(); return
            due=row["approved_due_date"] or row["proposed_due_date"]
            due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
            registered=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None
            next_status=vaccination_due_status(
                date.fromisoformat(due),
                due_end=date.fromisoformat(due_end) if due_end else None,
                registration_date=registered,
            ) if due else "Upcoming"
            con=connect()
            con.execute(
                "UPDATE patient_vaccinations SET actual_date=NULL,status=?,location=NULL,updated_by=?,updated_at=? WHERE record_id=?",
                (next_status,self.main.current_user["username"],datetime.now().isoformat(timespec="seconds"),record_id),
            )
            audit(con,self.main.current_user["username"],"Vaccination given status reversed",
                  f"record={record_id}; previous status={row['status']}; previous date={row['actual_date']}")
            con.commit(); con.close()
            self.refresh_records(); self.refresh_due(self.due_search.text())
            return
        self.records.selectRow(item.row())
        self.record_completed()
        self.refresh_records()

    def selected_record_id(self):
        row=self.records.currentRow()
        if row<0:return None
        return int(self.records.item(row,0).text())

    def generate_chart(self,fresh):
        patient_id=self.patient.currentData()
        if not patient_id:
            QMessageBox.warning(self,"Select patient","Select a patient first."); return
        con=connect()
        patient=con.execute("SELECT date_of_birth,registration_date FROM patients WHERE patient_id=?",(patient_id,)).fetchone()
        schedule=con.execute("SELECT * FROM vaccine_master WHERE active_status=1 ORDER BY display_order,vaccine_name,dose_number").fetchall()
        if not schedule:
            con.close(); QMessageBox.warning(self,"Schedule empty","Doctor/admin must add and approve the current clinic schedule first."); return
        if not fresh and (not patient or not patient["date_of_birth"]):
            con.close(); QMessageBox.warning(self,"Date of birth required","This patient has no accurate DOB. Use Create Fresh Chart and have the doctor approve dates manually."); return
        dob=date.fromisoformat(patient["date_of_birth"]) if patient and patient["date_of_birth"] else None
        if dob and dob>date.today():
            con.close(); QMessageBox.warning(self,"Invalid date of birth","DOB-based chart generation requires a DOB that is not in the future."); return
        now=datetime.now().isoformat(timespec="seconds")
        added=0
        try:
            con.execute("BEGIN IMMEDIATE")
            for item in schedule:
                exists=con.execute(
                    "SELECT 1 FROM patient_vaccinations WHERE patient_id=? AND dose_number=? "
                    "AND (vaccine_id=? OR (vaccine_id IS NULL AND vaccine_name=?)) LIMIT 1",
                    (patient_id,item["dose_number"],item["vaccine_id"],item["vaccine_name"]),
                ).fetchone()
                if exists:continue
                due=recommended_vaccine_date(dob,item["recommended_age"],item["age_unit"]).isoformat() if dob and not fresh else None
                due_end=recommended_vaccine_date(dob,item["recommended_age_max"],item["age_unit"]).isoformat() if dob and not fresh and item["recommended_age_max"] is not None else None
                registered=date.fromisoformat(patient["registration_date"][:10]) if patient["registration_date"] else None
                status=vaccination_due_status(
                    date.fromisoformat(due),
                    due_end=date.fromisoformat(due_end) if due_end else None,
                    registration_date=registered,
                ) if due else "Upcoming"
                con.execute(
                    "INSERT INTO patient_vaccinations(patient_id,vaccine_id,vaccine_name,dose_number,proposed_due_date,proposed_due_end_date,status,updated_by,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (patient_id,item["vaccine_id"],item["vaccine_name"],item["dose_number"],due,due_end,status,
                     self.main.current_user["username"],now),
                )
                added+=1
            audit(con,self.main.current_user["username"],"Patient vaccination chart generated",
                  f"{patient_id}; mode={'fresh' if fresh else 'DOB'}; entries={added}")
            con.commit()
        except (sqlite3.Error,ValueError) as exc:
            con.rollback(); QMessageBox.critical(self,"Chart generation failed",str(exc)); return
        finally:
            con.close()
        self.refresh_records(); self.refresh_due(self.due_search.text())
        QMessageBox.information(self,"Chart generated",f"Added {added} schedule entries to the patient chart.")

    def modify_record(self):
        if not self.can_edit:return
        record_id=self.selected_record_id()
        if record_id is None:
            QMessageBox.warning(self,"Select","Select a patient chart entry to modify."); return
        con=connect(); row=con.execute(
            "SELECT pv.*,p.registration_date FROM patient_vaccinations pv "
            "JOIN patients p ON p.patient_id=pv.patient_id WHERE pv.record_id=?",
            (record_id,),
        ).fetchone(); con.close()
        d=QDialog(self); d.setWindowTitle("Modify Patient Vaccination"); f=QFormLayout(d)
        f.addRow("Vaccine / dose",QLabel(f"{row['vaccine_name']} / {row['dose_number']}"))
        approved_check=QCheckBox("Doctor-approved date is set"); approved_check.setChecked(bool(row["approved_due_date"]))
        initial_approved=row["approved_due_date"] or row["proposed_due_date"]
        approved_date=QDateEdit(QDate.fromString(initial_approved,"yyyy-MM-dd") if initial_approved else QDate.currentDate())
        approved_date.setCalendarPopup(True); approved_date.setDisplayFormat("dd-MM-yyyy")
        approved_check.toggled.connect(approved_date.setEnabled); approved_date.setEnabled(approved_check.isChecked())
        initial_status=row["status"]
        initial_due=row["approved_due_date"] or row["proposed_due_date"]
        if initial_due and initial_status in ("Upcoming","Due","Overdue","Past"):
            initial_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
            registered=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None
            initial_status=vaccination_due_status(
                date.fromisoformat(initial_due),
                due_end=date.fromisoformat(initial_end) if initial_end else None,
                registration_date=registered,
            )
        status=QComboBox(); status.addItems(["Upcoming","Due","Overdue","Past","Completed",REPORTED_VACCINATION_STATUS,"Deferred","Not Applicable"]); status.setCurrentText(initial_status)
        remarks=QLineEdit(row["remarks"] or "")
        f.addRow("",approved_check); f.addRow("Approved scheduled date",approved_date); f.addRow("Status",status); f.addRow("Remarks",remarks)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel); f.addRow(buttons)
        buttons.accepted.connect(d.accept); buttons.rejected.connect(d.reject)
        if not d.exec():return
        approved=approved_date.date().toPython().isoformat() if approved_check.isChecked() else None
        if status.currentText()=="Completed" and not row["actual_date"]:
            QMessageBox.warning(self,"Actual date required","Use Record Administered to complete a vaccine record."); return
        if status.currentText()==REPORTED_VACCINATION_STATUS and row["actual_date"]:
            QMessageBox.warning(self,"Use Mark Given","Use Mark Given / Record Dose to change a dated administration to an undated outside report."); return
        updated_status=status.currentText()
        if updated_status in ("Upcoming","Due","Overdue","Past"):
            due=approved or row["proposed_due_date"]
            due_end=None if approved else row["proposed_due_end_date"]
            if due:
                updated_status=vaccination_due_status(
                    date.fromisoformat(due),
                    due_end=date.fromisoformat(due_end) if due_end else None,
                    registration_date=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None,
                )
        con=connect()
        old=f"approved={row['approved_due_date']}; status={row['status']}; remarks={row['remarks'] or ''}"
        location="Elsewhere" if updated_status==REPORTED_VACCINATION_STATUS else row["location"]
        if updated_status in ("Upcoming","Due","Overdue","Past"):
            location=None
        con.execute("UPDATE patient_vaccinations SET approved_due_date=?,status=?,remarks=?,location=?,updated_by=?,updated_at=? WHERE record_id=?",
                    (approved,updated_status,remarks.text().strip(),location,self.main.current_user["username"],datetime.now().isoformat(timespec="seconds"),record_id))
        audit(con,self.main.current_user["username"],"Patient vaccination updated",
              f"record={record_id}; before=({old}); after=(approved={approved}; status={updated_status}; location={location}; remarks={remarks.text().strip()})")
        con.commit(); con.close(); self.refresh_records(); self.refresh_due(self.due_search.text())

    def mark_not_applicable(self):
        if not self.can_edit:return
        record_id=self.selected_record_id()
        if record_id is None:
            QMessageBox.warning(self,"Select","Select a patient chart entry first."); return
        if QMessageBox.question(self,"Mark not applicable","Keep this record in history and mark it Not Applicable?")!=QMessageBox.StandardButton.Yes:return
        con=connect()
        con.execute("UPDATE patient_vaccinations SET status='Not Applicable',updated_by=?,updated_at=? WHERE record_id=?",
                    (self.main.current_user["username"],datetime.now().isoformat(timespec="seconds"),record_id))
        audit(con,self.main.current_user["username"],"Patient vaccination marked not applicable",f"record={record_id}")
        con.commit(); con.close(); self.refresh_records(); self.refresh_due(self.due_search.text())

    def record_completed(self):
        if not self.can_edit:return
        pid=self.patient.currentData()
        if not pid: QMessageBox.warning(self,"Select","Select a patient."); return
        record_id=self.selected_record_id()
        con=connect()
        record=con.execute("SELECT * FROM patient_vaccinations WHERE record_id=?",(record_id,)).fetchone() if record_id else None
        vaccines=con.execute("SELECT vaccine_id,vaccine_name,dose_number FROM vaccine_master WHERE active_status=1 ORDER BY display_order,vaccine_name,dose_number").fetchall()
        con.close()
        d=QDialog(self); d.setWindowTitle("Mark Vaccine Given"); f=QFormLayout(d)
        if record:
            vaccine_label=QLabel(f"{record['vaccine_name']} / Dose {record['dose_number']}")
            f.addRow("Vaccine",vaccine_label)
            vaccine_id=record["vaccine_id"]; vaccine_name=record["vaccine_name"]; dose_value=record["dose_number"]
        else:
            vaccine=QComboBox()
            for item in vaccines:vaccine.addItem(f"{item['vaccine_name']} / Dose {item['dose_number']}",(item["vaccine_id"],item["vaccine_name"],item["dose_number"]))
            f.addRow("Vaccine",vaccine)
        administered=QDateEdit(QDate.currentDate()); administered.setCalendarPopup(True); administered.setDisplayFormat("dd-MM-yyyy")
        administered.setMaximumDate(QDate.currentDate())
        if record and record["actual_date"]:
            administered.setDate(QDate.fromString(record["actual_date"],"yyyy-MM-dd"))
        location=QComboBox(); location.addItems(["At this clinic","Elsewhere"])
        if record and record["location"]:
            location.setCurrentText(record["location"])
        date_known=QCheckBox("Administration date is known")
        date_known.setChecked(bool(record["actual_date"]) if record else True)
        remarks=QLineEdit(record["remarks"] or "" if record else "")
        def update_date_controls():
            at_clinic=location.currentText()=="At this clinic"
            if at_clinic:
                date_known.setChecked(True)
            date_known.setEnabled(not at_clinic)
            administered.setEnabled(at_clinic or date_known.isChecked())
        location.currentTextChanged.connect(update_date_controls)
        date_known.toggled.connect(lambda checked:administered.setEnabled(checked or location.currentText()=="At this clinic"))
        update_date_controls()
        f.addRow("Location",location); f.addRow("",date_known)
        f.addRow("Actual administration date (optional outside)",administered); f.addRow("Remarks",remarks)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel); f.addRow(buttons)
        buttons.accepted.connect(d.accept); buttons.rejected.connect(d.reject)
        if not d.exec():return
        if not record:
            selected=vaccine.currentData()
            if not selected:
                QMessageBox.warning(self,"Schedule empty","Add a vaccine dose to the doctor-approved schedule first."); return
            vaccine_id,vaccine_name,dose_value=selected
        location_value=location.currentText()
        actual_date=administered.date().toPython().isoformat() if date_known.isChecked() else None
        status_value=vaccination_record_status(location_value,actual_date)
        con=connect(); now=datetime.now().isoformat(timespec="seconds")
        if record:
            before=f"actual={record['actual_date']}; status={record['status']}"
            con.execute("UPDATE patient_vaccinations SET actual_date=?,status=?,location=?,remarks=?,updated_by=?,updated_at=? WHERE record_id=?",
                        (actual_date,status_value,location_value,remarks.text().strip(),self.main.current_user["username"],now,record_id))
        else:
            before="new record"
            con.execute("INSERT INTO patient_vaccinations(patient_id,vaccine_id,vaccine_name,dose_number,actual_date,status,location,remarks,updated_by,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (pid,vaccine_id,vaccine_name,dose_value,actual_date,status_value,location_value,remarks.text().strip(),self.main.current_user["username"],now))
        audit_action="Vaccination reported from elsewhere; date unknown" if status_value==REPORTED_VACCINATION_STATUS else "Vaccination administration recorded"
        audit(con,self.main.current_user["username"],audit_action,
              f"{pid}; {vaccine_name} dose {dose_value}; previous={before}; actual={actual_date}; location={location_value}; status={status_value}")
        con.commit(); con.close(); self.refresh_records(); self.refresh_due(self.due_search.text())

    def print_patient_chart(self):
        patient_id=self.patient.currentData()
        if not patient_id:
            QMessageBox.warning(self,"Select patient","Select a patient first."); return
        con=connect(); count=con.execute("SELECT COUNT(*) FROM patient_vaccinations WHERE patient_id=?",(patient_id,)).fetchone()[0]; con.close()
        if not count:
            QMessageBox.information(self,"Chart empty","Generate a chart from the doctor's schedule or create a fresh chart first."); return
        self._print_chart(patient_id)

    def print_blank_chart(self):
        con=connect(); count=con.execute("SELECT COUNT(*) FROM vaccine_master WHERE active_status=1").fetchone()[0]; con.close()
        if not count:
            QMessageBox.information(self,"Schedule empty","The doctor-approved schedule is empty."); return
        self._print_chart(None)

    def _print_chart(self,patient_id):
        chart_name=f"Vaccination_{patient_id or 'Blank'}.pdf"
        directory=Path(tempfile.gettempdir())/"BabiesAndChildrensClinic"/"VaccinationCharts"
        path=directory/chart_name
        try:
            directory.mkdir(parents=True,exist_ok=True)
            save_vaccination_chart(patient_id,path,DB_PATH)
            preview_pdf(path,self)
        except (OSError,RuntimeError,ValueError) as exc:
            QMessageBox.critical(self,"Chart print failed",f"Could not create or preview the chart:\n{exc}")

    def refresh_due(self,text=""):
        today=date.today()
        end=(today+timedelta(days=30)).isoformat()
        con=connect()
        rows=con.execute(
            "SELECT pv.record_id,pv.patient_id,pv.vaccine_name,pv.dose_number,pv.proposed_due_date,pv.proposed_due_end_date,pv.approved_due_date,"
            "p.full_name,p.guardian_name,p.mobile_number,p.registration_date,pv.status "
            "FROM patient_vaccinations pv JOIN patients p ON p.patient_id=pv.patient_id "
            "WHERE pv.actual_date IS NULL AND pv.status NOT IN ('Completed','Deferred','Not Applicable',?) "
            "AND COALESCE(pv.approved_due_date,pv.proposed_due_date) IS NOT NULL "
            "AND COALESCE(pv.approved_due_date,pv.proposed_due_date)<=? "
            "ORDER BY COALESCE(pv.approved_due_date,pv.proposed_due_date),p.full_name",
            (REPORTED_VACCINATION_STATUS,end),
        ).fetchall()
        con.close()
        term=text.strip().casefold()
        display=[]
        for row in rows:
            due=row["approved_due_date"] or row["proposed_due_date"]
            due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
            values=(row["patient_id"],row["full_name"],row["vaccine_name"],row["mobile_number"] or "")
            if term and not any(term in str(value).casefold() for value in values):continue
            registered=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None
            status=vaccination_due_status(
                date.fromisoformat(due),today,date.fromisoformat(due_end) if due_end else None,registered
            )
            if status=="Past":
                continue
            display.append((format_vaccine_window(due,due_end),status,row["patient_id"],row["full_name"],row["vaccine_name"],
                            row["dose_number"],row["mobile_number"] or "",row["record_id"]))
        set_rows(self.due_table,display,8)

    def select_all_due(self):
        self.due_table.selectAll()

    def queue_due_messages(self):
        selected_rows=sorted({index.row() for index in self.due_table.selectionModel().selectedRows()})
        if not selected_rows:
            QMessageBox.warning(self,"Select due patients","Select one or more rows, or choose Select All Visible.")
            return
        record_ids=[
            int(self.due_table.item(row,7).text())
            for row in selected_rows
            if self.due_table.item(row,7)
        ]
        if not record_ids:
            QMessageBox.warning(self,"No reminders selected","Refresh the due list and select reminders again.")
            return
        placeholders=",".join("?" for _ in record_ids)
        con=connect()
        rows=con.execute(
            "SELECT pv.record_id,pv.patient_id,pv.vaccine_name,pv.dose_number,pv.proposed_due_date,"
            "pv.proposed_due_end_date,pv.approved_due_date,pv.actual_date,pv.status,p.title,p.full_name,"
            "p.guardian_name,p.mobile_number,p.registration_date,cp.vaccination_reminders "
            "FROM patient_vaccinations pv JOIN patients p ON p.patient_id=pv.patient_id "
            "LEFT JOIN communication_preferences cp ON cp.patient_id=p.patient_id "
            f"WHERE pv.record_id IN ({placeholders}) ORDER BY p.full_name,"
            "COALESCE(pv.approved_due_date,pv.proposed_due_date),pv.vaccine_name,pv.dose_number",
            record_ids,
        ).fetchall()
        con.close()

        today=date.today()
        recipients={}
        skipped={}
        for row in rows:
            patient_id=row["patient_id"]
            if not row["vaccination_reminders"]:
                skipped[patient_id]="vaccination reminder consent is not enabled"
                continue
            phone=normalize_indian_mobile(row["mobile_number"] or "")
            digits="".join(character for character in phone if character.isdigit())
            if len(digits)!=12 or not digits.startswith("91"):
                skipped[patient_id]="a valid Indian mobile number is unavailable"
                continue
            due=row["approved_due_date"] or row["proposed_due_date"]
            if not due or row["actual_date"]:
                skipped[patient_id]="the selected dose is no longer due"
                continue
            due_date=date.fromisoformat(due)
            if due_date>today+timedelta(days=30):
                skipped[patient_id]="the selected dose is no longer in the reminder period"
                continue
            due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
            registered=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None
            status=vaccination_due_status(
                due_date,
                today,
                date.fromisoformat(due_end) if due_end else None,
                registered,
            )
            if status not in ("Overdue","Due","Upcoming"):
                skipped[patient_id]="the selected dose is no longer eligible for reminders"
                continue
            recipient=recipients.setdefault(patient_id,{
                "patient_id":patient_id,
                "patient_title":row["title"] or "",
                "patient_name":(
                    f"{row['title']} " if row["title"] else ""
                )+row["full_name"],
                "guardian_name":row["guardian_name"] or "",
                "mobile_number":phone,
                "record_ids":[],
                "vaccines":[],
            })
            recipient["record_ids"].append(row["record_id"])
            recipient["vaccines"].append({
                "vaccine":row["vaccine_name"],
                "dose":row["dose_number"],
                "due":format_vaccine_window(due,due_end),
                "status":status,
            })

        if skipped:
            QMessageBox.warning(
                self,
                "Some patients skipped",
                f"{len(skipped)} selected patient(s) were excluded because consent, a valid mobile number, "
                "or current reminder eligibility could not be confirmed.",
            )
        if not recipients:
            if not skipped:
                QMessageBox.information(self,"No eligible reminders","Refresh the due list and try again.")
            return
        dialog=DueReminderQueueDialog(list(recipients.values()),self.open_due_reminder_message,self)
        dialog.exec()
        self.refresh_due(self.due_search.text())

    def open_due_reminder_message(self,recipient,message):
        message=with_instagram_invitation(message)
        record_ids=recipient["record_ids"]
        placeholders=",".join("?" for _ in record_ids)
        con=connect()
        patient=con.execute(
            "SELECT p.mobile_number,cp.vaccination_reminders FROM patients p "
            "LEFT JOIN communication_preferences cp ON cp.patient_id=p.patient_id "
            "WHERE p.patient_id=?",
            (recipient["patient_id"],),
        ).fetchone()
        rows=con.execute(
            "SELECT pv.actual_date,pv.approved_due_date,pv.proposed_due_date,pv.proposed_due_end_date,"
            "p.registration_date FROM patient_vaccinations pv JOIN patients p ON p.patient_id=pv.patient_id "
            f"WHERE pv.patient_id=? AND pv.record_id IN ({placeholders})",
            [recipient["patient_id"],*record_ids],
        ).fetchall()
        con.close()
        if not patient or not patient["vaccination_reminders"]:
            QMessageBox.warning(self,"Consent required","Vaccination reminder consent is not enabled for this patient.")
            return False
        phone=normalize_indian_mobile(patient["mobile_number"] or "")
        digits="".join(character for character in phone if character.isdigit())
        if len(digits)!=12 or not digits.startswith("91"):
            QMessageBox.warning(self,"Recipient","A valid Indian mobile number is required.")
            return False
        today=date.today()
        for row in rows:
            due=row["approved_due_date"] or row["proposed_due_date"]
            if not due or date.fromisoformat(due)>today+timedelta(days=30):
                QMessageBox.warning(
                    self,"Reminder no longer eligible",
                    "At least one selected dose is no longer in the reminder period. Refresh the list before opening this message.",
                )
                self.refresh_due(self.due_search.text())
                return False
            due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
            registered=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None
            status=vaccination_due_status(
                date.fromisoformat(due),
                today,
                date.fromisoformat(due_end) if due_end else None,
                registered,
            ) if due else "Past"
            if row["actual_date"] or status not in ("Overdue","Due","Upcoming"):
                QMessageBox.warning(
                    self,"Reminder no longer eligible",
                    "At least one selected dose is no longer due. Refresh the list before opening this message.",
                )
                self.refresh_due(self.due_search.text())
                return False
        if len(rows)!=len(record_ids):
            QMessageBox.warning(self,"Reminder no longer available","Refresh the due list before opening this message.")
            self.refresh_due(self.due_search.text())
            return False
        con=connect()
        duplicate=con.execute(
            "SELECT 1 FROM communication_history WHERE patient_id=? AND category='Vaccination Reminder' "
            "AND content=? AND substr(sent_at,1,10)=? AND status IN ('Opened in WhatsApp','Sent') LIMIT 1",
            (recipient["patient_id"],message,today.isoformat()),
        ).fetchone()
        if duplicate:
            con.close()
            QMessageBox.information(
                self,"Already opened","This exact reminder was already opened in WhatsApp today."
            )
            return False
        opened,sending_mode,error=launch_whatsapp_message(digits,message)
        status="Opened in WhatsApp" if opened else "Failed"
        con.execute(
            "INSERT INTO communication_history(patient_id,guardian_mobile,category,content,sent_at,sending_mode,status,error_details) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (recipient["patient_id"],phone,"Vaccination Reminder",message,
             datetime.now().isoformat(timespec="seconds"),sending_mode,status,error),
        )
        audit(
            con,self.main.current_user["username"],
            "Vaccination reminder opened" if opened else "Vaccination reminder failed",
            f"patient={recipient['patient_id']}; records={','.join(str(item) for item in record_ids)}",
        )
        con.commit()
        con.close()
        if not opened:
            QMessageBox.warning(self,"WhatsApp",error)
            return False
        return True

    def selected_due_record(self):
        row=self.due_table.currentRow()
        if row<0:return None
        record_id=int(self.due_table.item(row,7).text())
        con=connect()
        result=con.execute(
            "SELECT pv.*,p.full_name,p.mobile_number,p.guardian_name,p.registration_date,cp.vaccination_reminders "
            "FROM patient_vaccinations pv JOIN patients p ON p.patient_id=pv.patient_id "
            "LEFT JOIN communication_preferences cp ON cp.patient_id=p.patient_id WHERE pv.record_id=?",
            (record_id,),
        ).fetchone()
        con.close()
        return result

    def send_due_whatsapp(self):
        row=self.selected_due_record()
        if not row:
            QMessageBox.warning(self,"Select due vaccine","Select a due vaccine reminder first."); return
        if not row["vaccination_reminders"]:
            QMessageBox.warning(self,"Consent","Guardian consent for vaccination reminders is not enabled."); return
        phone=normalize_indian_mobile(row["mobile_number"] or "")
        digits="".join(ch for ch in phone if ch.isdigit())
        if len(digits)!=12 or not digits.startswith("91"):
            QMessageBox.warning(self,"Recipient","A valid Indian mobile number is required."); return
        due=row["approved_due_date"] or row["proposed_due_date"]
        due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
        status=vaccination_due_status(
            date.fromisoformat(due),
            due_end=date.fromisoformat(due_end) if due_end else None,
            registration_date=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None,
        )
        if status=="Past":
            self.refresh_due(self.due_search.text())
            QMessageBox.information(self,"Past schedule date","This vaccine was scheduled before the hospital registration date, so no reminder was opened.")
            return
        if status=="Overdue":
            timing=f"was due by {format_vaccine_window(due,due_end).split(' to ')[-1]}."
        elif status=="Due":
            timing=f"is within the recommended window {format_vaccine_window(due,due_end)}."
        else:
            timing=f"is scheduled for {format_vaccine_window(due,due_end)}."
        message=(f"Dear Parent, this is a reminder from Dr. Deepa - Babies and Children's Clinic. "
                 f"The {row['vaccine_name']} dose {row['dose_number']} {timing} "
                 "Please contact the clinic to confirm an appointment. This is a reminder only.")
        message=with_instagram_invitation(message)
        con=connect()
        duplicate=con.execute(
            "SELECT 1 FROM communication_history WHERE patient_id=? AND category='Vaccination Reminder' "
            "AND content=? AND substr(sent_at,1,10)=? AND status IN ('Opened in WhatsApp','Sent') LIMIT 1",
            (row["patient_id"],message,date.today().isoformat()),
        ).fetchone()
        if duplicate:
            con.close(); QMessageBox.information(self,"Already opened","This reminder was already opened in WhatsApp today."); return
        opened,sending_mode,error=launch_whatsapp_message(digits,message)
        status="Opened in WhatsApp" if opened else "Failed"
        con.execute(
            "INSERT INTO communication_history(patient_id,guardian_mobile,category,content,sent_at,sending_mode,status,error_details) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (row["patient_id"],phone,"Vaccination Reminder",message,datetime.now().isoformat(timespec="seconds"),sending_mode,status,error),
        )
        audit(con,self.main.current_user["username"],"Vaccination reminder opened" if opened else "Vaccination reminder failed",
              f"patient={row['patient_id']}; record={row['record_id']}")
        con.commit(); con.close()
        if opened:
            QMessageBox.information(self,"WhatsApp opened","Review the reminder in WhatsApp and send it manually. It has not been sent automatically.")
        else:
            QMessageBox.warning(self,"WhatsApp",error)

    def copy_due_number(self):
        row=self.selected_due_record()
        if not row:
            QMessageBox.warning(self,"Select due vaccine","Select a due vaccine reminder first."); return
        if not row["vaccination_reminders"]:
            QMessageBox.warning(self,"Consent","Guardian consent for vaccination reminders is not enabled."); return
        phone=normalize_indian_mobile(row["mobile_number"] or "")
        digits="".join(ch for ch in phone if ch.isdigit())
        if not (len(digits)==10 or (len(digits)==12 and digits.startswith("91"))):
            QMessageBox.warning(self,"Recipient","A guardian mobile number is not available."); return
        due=row["approved_due_date"] or row["proposed_due_date"]
        due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
        status=vaccination_due_status(
            date.fromisoformat(due),
            due_end=date.fromisoformat(due_end) if due_end else None,
            registration_date=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None,
        )
        if status=="Past":
            self.refresh_due(self.due_search.text())
            QMessageBox.information(self,"Past schedule date","This vaccine was scheduled before the hospital registration date, so no call reminder is needed.")
            return
        QApplication.clipboard().setText(phone)
        con=connect()
        con.execute(
            "INSERT INTO communication_history(patient_id,guardian_mobile,category,content,sent_at,sending_mode,status) "
            "VALUES(?,?,?,?,?,?,?)",
            (row["patient_id"],phone,"Vaccination Reminder",
             f"Call reminder about {row['vaccine_name']} dose {row['dose_number']} in window {format_vaccine_window(due,due_end)}.",
             datetime.now().isoformat(timespec="seconds"),"Phone","Number copied for call"),
        )
        audit(con,self.main.current_user["username"],"Vaccination call number copied",
              f"patient={row['patient_id']}; record={row['record_id']}")
        con.commit(); con.close()
        QMessageBox.information(self,"Number copied",f"{phone} copied. Call the guardian using your phone service; no call was placed.")


COMMUNICATION_CONSENT_FIELDS = {
    "Birthday Wishes": "birthday_wishes",
    "Festival Greetings": "festival_greetings",
    "Children's Day Wishes": "festival_greetings",
    "Vaccination Reminder": "vaccination_reminders",
    "Clinic Announcement": "announcements",
    "Instagram Promotion": "promotional_messages",
}

GREETING_TEMPLATES = {
    "Birthday Wishes": (
        "Dear {Guardian Name},\n\n"
        "Wishing {Patient Name} a very happy birthday and a happy, prosperous life ahead!\n\n"
        "With warm wishes,\nDr. Deepa - Babies and Children's Clinic\n{Instagram Invitation}"
    ),
    "Festival Greetings": (
        "Dear {Guardian Name},\n\n"
        "Wishing {Patient Name} and your family joy and prosperity this {Festival Name}!\n\n"
        "Warm wishes,\nDr. Deepa - Babies and Children's Clinic\n{Instagram Invitation}"
    ),
    "Children's Day Wishes": (
        "Dear {Guardian Name},\n\n"
        "Happy Children's Day to {Patient Name}! Wishing them joy, laughter, and a bright future.\n\n"
        "Warm wishes,\nDr. Deepa - Babies and Children's Clinic\n{Instagram Invitation}"
    ),
    "Clinic Announcement": (
        "Dear {Guardian Name},\n\n"
        "An update from Dr. Deepa - Babies and Children's Clinic:\n\n"
        "\n\n"
        "Thank you for trusting us with {Patient Name}'s care.\n"
        "Dr. Deepa - Babies and Children's Clinic\n{Instagram Invitation}"
    ),
}
BULK_MESSAGE_CATEGORIES = [
    "Clinic Announcement", "Festival Greetings", "Birthday Wishes", "Children's Day Wishes",
]


def next_birthday_on_or_after(date_of_birth, from_date):
    try:
        dob = date.fromisoformat(str(date_of_birth)[:10])
    except (TypeError, ValueError):
        return None

    def in_year(year):
        try:
            return date(year, dob.month, dob.day)
        except ValueError:
            if dob.month == 2 and dob.day == 29:
                return date(year, 2, 28)
            return None

    birthday = in_year(from_date.year)
    if birthday is not None and birthday < from_date:
        birthday = in_year(from_date.year + 1)
    return birthday


def render_greeting_message(template, recipient, instagram_url="", festival_name=""):
    instagram_url = instagram_url.strip()
    invitation = f"{INSTAGRAM_INVITATION}\n{instagram_url}" if instagram_url else ""
    replacements = {
        "{Patient Name}": recipient["patient_name"],
        "{Patient Title}": recipient.get("patient_title", ""),
        "{Patient ID}": recipient["patient_id"],
        "{Guardian Name}": recipient.get("guardian_name") or "Parent/Guardian",
        "{Instagram URL}": instagram_url,
        "{Instagram Invitation}": invitation,
        "{Festival Name}": festival_name.strip() or "festive season",
    }
    for placeholder, value in replacements.items():
        template = template.replace(placeholder, value)
    return with_instagram_invitation(template, instagram_url)


class GreetingComposeDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Compose Bulk Message")
        self.setMinimumSize(680, 540)
        layout=QVBoxLayout(self)
        form=QFormLayout()
        self.category=QComboBox()
        self.category.addItems(BULK_MESSAGE_CATEGORIES)
        form.addRow("Message type",self.category)
        self.occasion_label=QLabel("Festival / occasion")
        self.occasion=QLineEdit()
        self.occasion.setPlaceholderText("For example, Diwali or Eid")
        form.addRow(self.occasion_label,self.occasion)
        layout.addLayout(form)
        layout.addWidget(QLabel(
            "Write the message, then choose recipients (all eligible patients are selected by default). "
            "It will be personalized for each family."
        ))
        self.message=QTextEdit()
        layout.addWidget(self.message)
        layout.addWidget(QLabel(
            "Placeholders: {Patient Name}, {Patient Title}, {Patient ID}, {Guardian Name}, "
            "{Festival Name}, {Instagram URL}, {Instagram Invitation}"
        ))
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose Recipients")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.templates=dict(GREETING_TEMPLATES)
        self.current_category=self.category.currentText()
        self.message.setPlainText(self.templates[self.current_category])
        self.category.currentTextChanged.connect(self.on_category_changed)
        self.on_category_changed(self.current_category)

    def on_category_changed(self,category):
        if category != self.current_category:
            self.templates[self.current_category]=self.message.toPlainText()
            self.current_category=category
            self.message.setPlainText(self.templates[category])
        is_festival=category=="Festival Greetings"
        self.occasion_label.setVisible(is_festival)
        self.occasion.setVisible(is_festival)

    def accept(self):
        if not self.message.toPlainText().strip():
            QMessageBox.warning(self,"Message required","Enter a greeting before choosing recipients.")
            return
        if (self.category.currentText()=="Clinic Announcement"
                and self.message.toPlainText().strip()==GREETING_TEMPLATES["Clinic Announcement"].strip()):
            QMessageBox.warning(self,"Announcement required","Type the announcement in the blank space of the message first.")
            return
        if self.category.currentText()=="Festival Greetings" and not self.occasion.text().strip():
            QMessageBox.warning(self,"Festival required","Enter the festival or occasion name first.")
            return
        super().accept()


BROADCAST_LIST_LIMIT = 256  # WhatsApp Business app broadcast-list size limit


def _vcard_text(value):
    return value.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", " ")


def write_broadcast_contacts(path, contacts, limit=BROADCAST_LIST_LIMIT):
    """Write contacts as vCard files of at most ``limit`` people each.

    ``contacts`` rows are ``(patient_id, patient_name, guardian_name, phone)``.
    Returns the written file paths (one per broadcast list).
    """
    path = Path(path)
    chunks = [contacts[i:i+limit] for i in range(0, len(contacts), limit)]
    written = []
    for number, chunk in enumerate(chunks, 1):
        target = path if len(chunks) == 1 else path.with_name(f"{path.stem}_list{number}{path.suffix}")
        cards = []
        for patient_id, patient_name, guardian_name, phone in chunk:
            guardian = guardian_name if guardian_name and guardian_name != "-" else "Parent"
            name = f"{guardian} ({patient_name}) {patient_id}"
            cards.append(
                "BEGIN:VCARD\r\nVERSION:3.0\r\n"
                f"FN:{_vcard_text(name)}\r\n"
                f"N:{_vcard_text(name)};;;;\r\n"
                f"TEL;TYPE=CELL:{phone}\r\n"
                "ORG:Dr. Deepa Clinic patients\r\n"
                "END:VCARD\r\n"
            )
        target.write_text("".join(cards), encoding="utf-8")
        written.append(target)
    return written


class BulkGreetingSelectionDialog(QDialog):
    def __init__(self, category, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Select {category} Recipients")
        self.setMinimumSize(720, 520)
        layout=QVBoxLayout(self)
        self.category=category
        layout.addWidget(QLabel(f"Message type: {category}"))
        date_filter=QHBoxLayout()
        date_filter.addWidget(QLabel("Birthday date range"))
        self.birthday_start=QDateEdit(QDate.currentDate())
        self.birthday_start.setCalendarPopup(True)
        self.birthday_start.setDisplayFormat("dd MMM yyyy")
        self.birthday_end=QDateEdit(QDate.currentDate().addDays(29))
        self.birthday_end.setCalendarPopup(True)
        self.birthday_end.setDisplayFormat("dd MMM yyyy")
        date_filter.addWidget(self.birthday_start)
        date_filter.addWidget(QLabel("to"))
        date_filter.addWidget(self.birthday_end)
        self.date_filter_widget=QWidget()
        self.date_filter_widget.setLayout(date_filter)
        layout.addWidget(self.date_filter_widget)
        self.range_error=QLabel()
        self.range_error.setStyleSheet("color: #b42318;")
        layout.addWidget(self.range_error)
        note=QLabel(
            "Only active patients with matching consent and a valid mobile number are listed. "
            "Birthday rows show the next birthday within the selected dates. Children's Day uses Festival Greetings consent."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.summary=QLabel()
        self.summary.setWordWrap(True)
        self.summary.setObjectName("cardTitle")
        layout.addWidget(self.summary)
        self.search=QLineEdit()
        self.search.setPlaceholderText("Filter patient, ID, guardian or mobile...")
        self.search.textChanged.connect(self.refresh)
        layout.addWidget(self.search)
        self.patients=table(["Patient ID","Upcoming Birthday","Patient","Guardian","Mobile"])
        self.patients.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.patients.setColumnHidden(0,True)
        layout.addWidget(self.patients)
        actions=QHBoxLayout()
        select_all=QPushButton("Select All Visible")
        select_all.clicked.connect(self.patients.selectAll)
        clear=QPushButton("Clear Selection")
        clear.clicked.connect(self.patients.clearSelection)
        export=QPushButton("Export selected as contacts (free broadcast list)")
        export.setToolTip(
            f"Saves a .vcf contacts file ({BROADCAST_LIST_LIMIT} people per file) to import on the clinic phone "
            "and add to a WhatsApp Business broadcast list."
        )
        export.clicked.connect(self.export_contacts)
        actions.addWidget(select_all)
        actions.addWidget(clear)
        actions.addWidget(export)
        layout.addLayout(actions)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Continue to Queue")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.birthday_start.dateChanged.connect(self.refresh)
        self.birthday_end.dateChanged.connect(self.refresh)
        is_birthday=self.category=="Birthday Wishes"
        self.date_filter_widget.setVisible(is_birthday)
        self.range_error.setVisible(is_birthday)
        self.refresh()

    def refresh(self,*_args):
        field=COMMUNICATION_CONSENT_FIELDS[self.category]
        query=f"%{self.search.text().strip()}%"
        params=[query,query,query,query]
        is_birthday=self.category=="Birthday Wishes"
        start=self.birthday_start.date().toPython()
        end=self.birthday_end.date().toPython()
        if is_birthday and end < start:
            self.range_error.setText("End date must be on or after the start date.")
            set_rows(self.patients,[],5)
            return
        self.range_error.clear()
        con=connect()
        active_total=con.execute("SELECT COUNT(*) FROM patients WHERE active=1").fetchone()[0]
        rows=con.execute(
            f"SELECT p.patient_id,p.title,p.full_name,p.date_of_birth,p.guardian_name,p.mobile_number "
            f"FROM patients p JOIN communication_preferences cp ON cp.patient_id=p.patient_id "
            f"WHERE p.active=1 AND cp.{field}=1 AND "
            "(p.full_name LIKE ? OR p.patient_id LIKE ? OR p.guardian_name LIKE ? OR p.mobile_number LIKE ?) "
            "ORDER BY p.full_name",
            params,
        ).fetchall()
        con.close()
        eligible=[]
        for row in rows:
            phone=normalize_indian_mobile(row["mobile_number"] or "")
            digits="".join(character for character in phone if character.isdigit())
            if len(digits)!=12 or not digits.startswith("91"):
                continue
            birthday=None
            if is_birthday:
                birthday=next_birthday_on_or_after(row["date_of_birth"],start)
                if birthday is None or not start <= birthday <= end:
                    continue
            name=(f"{row['title']} " if row["title"] else "")+row["full_name"]
            values=(
                row["patient_id"],birthday.strftime("%d %b %Y") if birthday else "",
                name,row["guardian_name"] or "-",phone,
            )
            eligible.append((birthday,values) if is_birthday else (None,values))
        if is_birthday:
            eligible.sort(key=lambda item: (item[0],item[1][2].casefold()))
        set_rows(self.patients,[item[1] for item in eligible],5)
        self.patients.setColumnHidden(1,not is_birthday)
        self.patients.selectAll()
        scope="with a birthday in these dates, " if is_birthday else ""
        self.summary.setText(
            f"{len(eligible)} of {active_total} active registered patients {scope}can receive this message "
            "and are all selected. Others are excluded because guardian consent for this message type "
            "is off or the mobile number is missing or invalid. Deselect anyone you want to leave out."
        )

    def selected_contacts(self):
        selected_rows={index.row() for index in self.patients.selectionModel().selectedRows()}
        return [
            tuple(self.patients.item(row,column).text() for column in (0,2,3,4))
            for row in range(self.patients.rowCount())
            if row in selected_rows
        ]

    def export_contacts(self):
        contacts=self.selected_contacts()
        if not contacts:
            QMessageBox.warning(self,"Select recipients","Select one or more eligible patients first.")
            return
        stamp=date.today().strftime("%Y%m%d")
        slug="".join(character for character in self.category if character.isalnum() or character==" ").replace(" ","_")
        default=str(Path.home()/f"Clinic_{slug}_{stamp}.vcf")
        path=QFileDialog.getSaveFileName(self,"Export contacts for broadcast list",default,"vCard contacts (*.vcf)")[0]
        if not path:
            return
        try:
            written=write_broadcast_contacts(path,contacts)
        except OSError as exc:
            QMessageBox.critical(self,"Export failed",f"Could not save the contacts file:\n{exc}")
            return
        con=connect()
        audit(
            con,
            self.parent().main.current_user["username"] if hasattr(self.parent(),"main") else "",
            "Broadcast contacts exported",
            f"category={self.category}; contacts={len(contacts)}; files={len(written)}",
        )
        con.commit(); con.close()
        files="\n".join(str(item) for item in written)
        QMessageBox.information(
            self,"Contacts exported",
            f"Saved {len(contacts)} contacts in {len(written)} file(s):\n{files}\n\n"
            "On the clinic phone: import the file into Contacts (for example, send it to yourself and open it). "
            "Then in WhatsApp Business choose New broadcast, add these contacts and send the message once. "
            f"A broadcast list holds up to {BROADCAST_LIST_LIMIT} people. Only parents who have saved the "
            "clinic's number receive broadcasts; others can still be reached with Continue to Queue.",
        )

    def selected_patient_ids(self):
        selected_rows={
            index.row()
            for index in self.patients.selectionModel().selectedRows()
        }
        return [
            self.patients.item(row,0).text()
            for row in range(self.patients.rowCount())
            if row in selected_rows
        ]

    def accept(self):
        if not self.selected_patient_ids():
            QMessageBox.warning(self,"Select recipients","Select one or more eligible patients first.")
            return
        super().accept()


class GreetingQueueDialog(QDialog):
    def __init__(
        self,category,recipients,instagram_url,open_message,
        festival_name="",template=None,parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(f"{category} WhatsApp Queue")
        self.setMinimumSize(680,600)
        self.category=category
        self.recipients=recipients
        self.instagram_url=instagram_url
        self.open_message=open_message
        self.festival_name=festival_name
        self.current_index=0
        self.opened_message=None
        layout=QVBoxLayout(self)
        self.position=QLabel()
        layout.addWidget(self.position)
        layout.addWidget(QLabel(
            "Edit this template; each draft is personalized and opened separately. "
            "The clinic Instagram invitation is included when its URL is configured."
        ))
        self.template=QTextEdit()
        self.template.setPlainText(template or GREETING_TEMPLATES[category])
        self.template.setMaximumHeight(160)
        layout.addWidget(self.template)
        layout.addWidget(QLabel(
            "Placeholders: {Patient Name}, {Patient Title}, {Patient ID}, {Guardian Name}, {Festival Name}, "
            "{Instagram URL}, {Instagram Invitation}"
        ))
        if not instagram_url:
            instagram_note=QLabel("Instagram URL is not configured. Set it in Settings to include the follow link.")
            instagram_note.setWordWrap(True)
            layout.addWidget(instagram_note)
        layout.addWidget(QLabel("Personalized preview"))
        self.preview=QTextEdit()
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview)
        self.status=QLabel("Open each WhatsApp draft, review/send it manually, then continue to the next patient.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions=QHBoxLayout()
        self.open_button=QPushButton("Open This Message in WhatsApp")
        self.open_button.setObjectName("primary")
        self.open_button.clicked.connect(self.open_current)
        self.next_button=QPushButton("Next Patient")
        self.next_button.setEnabled(False)
        self.next_button.clicked.connect(self.next_recipient)
        self.sent_button = QPushButton("I sent this - mark as sent")
        self.sent_button.setEnabled(False)
        self.sent_button.clicked.connect(lambda: mark_queue_message_sent(self, self.category))
        self.sent_next_button=QPushButton("I sent it - open next patient")
        self.sent_next_button.setObjectName("primary")
        self.sent_next_button.setEnabled(False)
        self.sent_next_button.clicked.connect(self.sent_and_next)
        self.skip_button=QPushButton("Skip patient")
        self.skip_button.clicked.connect(self.skip_recipient)
        close_button=QPushButton("Close Queue")
        close_button.clicked.connect(self.reject)
        actions.addWidget(self.open_button)
        actions.addWidget(self.sent_next_button)
        actions.addWidget(self.sent_button)
        actions.addWidget(self.next_button)
        actions.addWidget(self.skip_button)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        self.sent_count=0
        self.template.textChanged.connect(self.update_preview)
        self.update_preview()

    def update_preview(self):
        recipient=self.recipients[self.current_index]
        self.position.setText(
            f"Patient {self.current_index+1} of {len(self.recipients)}: {recipient['patient_name']}"
        )
        message=render_greeting_message(
            self.template.toPlainText(),recipient,self.instagram_url,self.festival_name
        )
        self.preview.setPlainText(message)
        if self.opened_message!=message:
            self.opened_message=None
            self.next_button.setEnabled(False)
            self.sent_button.setEnabled(False)
            self.sent_next_button.setEnabled(False)
            self.status.setText("Open this draft, review/send it manually, then continue to the next patient.")

    def advance(self):
        if self.current_index+1>=len(self.recipients):
            QMessageBox.information(
                self,"Queue finished",
                f"All {len(self.recipients)} patients in this queue are done. "
                f"{self.sent_count} marked as sent by you.",
            )
            self.accept()
            return False
        self.current_index+=1
        self.opened_message=None
        self.update_preview()
        return True

    def sent_and_next(self):
        """Mark the open draft sent, then open the next family's draft straight away."""
        if self.opened_message!=self.preview.toPlainText().strip():
            return
        if self.sent_button.isEnabled():
            mark_queue_message_sent(self,self.category)
            if not self.sent_button.isEnabled():
                self.sent_count+=1
        if self.advance():
            self.open_current()

    def skip_recipient(self):
        self.advance()

    def open_current(self):
        message=self.preview.toPlainText().strip()
        if not message:
            QMessageBox.warning(self,"Message required","Enter a message before opening WhatsApp.")
            return
        if self.open_message(self.recipients[self.current_index],self.category,message):
            self.opened_message=message
            self.next_button.setEnabled(True)
            self.sent_button.setEnabled(True)
            self.sent_next_button.setEnabled(True)
            self.status.setText(
                "WhatsApp opened. Press Send there, then choose 'I sent it - open next patient'. "
                "The app cannot verify whether it was sent."
            )

    def next_recipient(self):
        if self.opened_message!=self.preview.toPlainText().strip():
            return
        self.advance()


class Communications(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main=main
        self.tabs=QTabWidget()
        send_page=QWidget()
        form=QFormLayout(send_page)
        instructions=QLabel("1. Choose a patient and message type.  2. Review the message below.  3. Open WhatsApp, then press Send there.")
        instructions.setWordWrap(True)
        form.addRow(instructions)
        self.patient=QComboBox()
        self.category=QComboBox()
        self.category.addItems([
            "General Message","Birthday Wishes","Festival Greetings",
            "Children's Day Wishes","Clinic Announcement","Instagram Promotion",
        ])
        if dict(self.main.current_user).get("role") in ("admin", "doctor"):
            self.category.addItem("Doctor Message / Article")
        self.message=QTextEdit(); self.message.setMinimumHeight(130)
        form.addRow("1. Patient",self.patient); form.addRow("Message type",self.category); form.addRow("2. Review / edit message",self.message)
        self.resources = QTextEdit()
        self.resources.setMaximumHeight(65)
        self.resources.setPlaceholderText("Paste Instagram, YouTube or article links here (one https:// link per line)")
        form.addRow("Helpful links (optional)", self.resources)
        self.attachment_path = ""
        pdf_actions = QHBoxLayout()
        attach = QPushButton("Choose PDF")
        attach.clicked.connect(self.choose_pdf)
        remove = QPushButton("Remove PDF")
        remove.clicked.connect(self.clear_pdf)
        self.pdf_label = QLabel("No PDF selected")
        self.pdf_label.setWordWrap(True)
        pdf_actions.addWidget(attach); pdf_actions.addWidget(remove); pdf_actions.addWidget(self.pdf_label, 1)
        pdf_widget = QWidget(); pdf_widget.setLayout(pdf_actions)
        form.addRow("PDF (attach in WhatsApp)", pdf_widget)
        openwa=QPushButton("3. Open draft in WhatsApp"); openwa.setObjectName("primary"); openwa.clicked.connect(self.open_whatsapp)
        preview=QPushButton("Reset message to template"); preview.clicked.connect(self.reset_message)
        individual_actions=QHBoxLayout()
        individual_actions.addWidget(openwa); individual_actions.addWidget(preview)
        individual_widget=QWidget(); individual_widget.setLayout(individual_actions)
        form.addRow(individual_widget)

        bulk_page=QWidget()
        bulk_layout=QVBoxLayout(bulk_page)
        bulk_note=QLabel(
            "Send one message to all eligible registered patients, or a chosen group.\n\n"
            "1. Choose the message type (Clinic Announcement, Festival Greetings, Birthday Wishes or "
            "Children's Day Wishes) and write the message.\n"
            "2. Everyone who can receive it is selected; deselect anyone to leave out.\n"
            "3. Continue to the queue: press Send in WhatsApp, then 'I sent it - open next patient'.\n\n"
            "Free alternative: on the recipient screen, export the contacts and send once from a "
            "WhatsApp Business broadcast list (up to 256 people per list)."
        )
        bulk_note.setWordWrap(True)
        bulk_layout.addWidget(bulk_note)
        bulk=QPushButton("Start bulk message")
        bulk.setObjectName("primary")
        bulk.clicked.connect(self.start_bulk_greetings)
        bulk_layout.addWidget(bulk, alignment=Qt.AlignmentFlag.AlignLeft)
        bulk_layout.addStretch()

        history_page=QWidget()
        history_layout=QVBoxLayout(history_page)
        history_note=QLabel("'Opened in WhatsApp' means a draft was opened. After you press Send in WhatsApp, select it and mark it as sent.")
        history_note.setWordWrap(True)
        history_layout.addWidget(history_note)
        self.history=table(["Draft opened","Patient","Category","Status","Mode","Sent confirmed","Confirmed by"])
        history_layout.addWidget(self.history); self.refresh_history()
        history_actions = QHBoxLayout()
        for label, action in [("View selected message", self.view_history_message),
                              ("I sent it — mark selected as sent", self.mark_selected_sent),
                              ("Retry unsent draft", self.retry_history_message)]:
            button = QPushButton(label); button.clicked.connect(action); history_actions.addWidget(button)
        history_layout.addLayout(history_actions)

        self.tabs.addTab(send_page,"Send Message")
        self.tabs.addTab(bulk_page,"Bulk Message")
        self.tabs.addTab(history_page,"History")
        layout=QVBoxLayout(self); layout.addWidget(self.tabs)
        self.refresh_patients()
        self.patient.currentIndexChanged.connect(self.reset_message)
        self.category.currentTextChanged.connect(self.reset_message)
        self.reset_message()

    def reset_message(self, *_):
        self.resources.clear()
        self.clear_pdf()
        self.message.clear()
        self.message.setPlainText(self.personalize())

    def choose_pdf(self):
        path = QFileDialog.getOpenFileName(self, "Choose PDF to share", "", "PDF files (*.pdf)")[0]
        if path:
            self.attachment_path = path
            self.pdf_label.setText(Path(path).name + " — drag this file into WhatsApp before sending")

    def clear_pdf(self):
        self.attachment_path = ""
        self.pdf_label.setText("No PDF selected")

    def show_birthdays(self):
        dialog=QDialog(self)
        dialog.setWindowTitle("Today's birthday wishes")
        dialog.resize(700, 420)
        layout=QVBoxLayout(dialog)
        layout.addWidget(QLabel("Select a patient, then prepare their birthday wish."))
        patients=table(["Patient ID", "Name", "Mobile", "Birthday consent"])
        con=connect()
        rows=con.execute(
            "SELECT p.patient_id,p.full_name,p.mobile_number,cp.birthday_wishes "
            "FROM patients p LEFT JOIN communication_preferences cp USING(patient_id) "
            "WHERE p.active=1 AND substr(p.date_of_birth,6,5)=? ORDER BY p.full_name",
            (date.today().strftime("%m-%d"),),
        ).fetchall()
        con.close()
        set_rows(patients, [(r["patient_id"], r["full_name"], r["mobile_number"] or "Add mobile in Patient Records",
                            "Yes" if r["birthday_wishes"] else "Not enabled") for r in rows], 4)
        layout.addWidget(patients)
        if not rows:
            layout.addWidget(QLabel("No active patients have a birthday today. Check their DOB in Patient Records."))
        prepare=QPushButton("Prepare birthday wish")
        prepare.setEnabled(bool(rows))
        def select_patient():
            row=patients.currentRow()
            if row < 0:
                QMessageBox.information(dialog,"Select patient","Select a birthday patient first.")
                return
            self.prepare_birthday(patients.item(row,0).text())
            dialog.accept()
        prepare.clicked.connect(select_patient)
        layout.addWidget(prepare)
        if rows: patients.selectRow(0)
        dialog.exec()

    def prepare_birthday(self, patient_id):
        self.tabs.setCurrentIndex(0)
        self.refresh_patients()
        self.patient.setCurrentIndex(self.patient.findData(patient_id))
        self.category.setCurrentText("Birthday Wishes")
        self.reset_message()

    def show_vaccine_reminders(self):
        self.main.navigate("Vaccination Management")
        page=self.main.pages["Vaccination Management"]
        page.tabs.setCurrentIndex(2)
    def refresh_patients(self):
        selected = self.patient.currentData()
        self.patient.blockSignals(True)
        self.patient.clear()
        con=connect()
        for r in con.execute("SELECT patient_id,full_name,mobile_number FROM patients ORDER BY full_name"):
            self.patient.addItem(f"{r['patient_id']} - {r['full_name']} - {r['mobile_number'] or 'No mobile number'}",r["patient_id"])
        con.close()
        index = self.patient.findData(selected) if selected else 0
        self.patient.setCurrentIndex(max(index, 0))
        self.patient.blockSignals(False)
    def refresh_data(self):
        self.refresh_patients()
        self.refresh_history()
        self.reset_message()
    def preview(self):
        text=self.personalize(); self.message.setPlainText(text)
    def personalize(self):
        pid=self.patient.currentData()
        if not pid:
            return self.message.toPlainText()
        con=connect()
        p=con.execute("SELECT * FROM patients WHERE patient_id=?",(pid,)).fetchone()
        consent=con.execute(
            "SELECT instagram_links FROM communication_preferences WHERE patient_id=?",(pid,)
        ).fetchone()
        instagram=con.execute(
            "SELECT value FROM settings WHERE key='instagram_url'"
        ).fetchone()
        con.close()
        if not p:
            return self.message.toPlainText()
        template=self.message.toPlainText().strip()
        if not template:
            template=GREETING_TEMPLATES.get(
                self.category.currentText(),
                ("Dear {Guardian Name},\n\nSharing information for {Patient Name}.\n\nDr. Deepa"
                 if self.category.currentText() == "Doctor Message / Article" else
                 "Dear {Guardian Name},\n\nThank you for visiting Dr. Deepa - Babies and Children's Clinic."),
            )
        recipient={
            "patient_id":p["patient_id"],
            "patient_name":p["full_name"],
            "patient_title":p["title"] or "",
            "guardian_name":p["guardian_name"] or "",
            "instagram_links":bool(consent and consent["instagram_links"]),
        }
        return render_greeting_message(
            template,recipient,instagram["value"] if instagram else ""
        )
    def open_whatsapp(self):
        patient_id=self.patient.currentData()
        if not patient_id:
            QMessageBox.warning(self,"Select patient","Select a patient first.")
            return
        recipient={"patient_id":patient_id}
        links = [line.strip() for line in self.resources.toPlainText().splitlines() if line.strip()]
        for link in links:
            try:
                parsed = urllib.parse.urlsplit(link)
            except ValueError:
                QMessageBox.warning(self,"Invalid link","Enter a valid https:// link, one per line.")
                return
            if parsed.scheme not in ("https", "http") or not parsed.netloc or any(c.isspace() for c in link):
                QMessageBox.warning(self,"Invalid link","Enter complete https:// links, one per line.")
                return
        attachment = self.attachment_path
        if attachment and (not Path(attachment).is_file() or Path(attachment).suffix.lower() != ".pdf"):
            QMessageBox.warning(self,"PDF unavailable","Choose an existing PDF before opening WhatsApp.")
            return
        message = self.personalize()
        if links:
            message += "\n\nHelpful articles and videos:\n" + "\n".join(links)
        if attachment:
            message += "\n\nPlease see the PDF shared with this message: " + Path(attachment).name
        self.open_personalized_message(
            recipient,self.category.currentText(),message,attachment
        )

    def open_personalized_message(self,recipient,category,message,attachment_path="",quiet=False):
        message=with_instagram_invitation(message)
        patient_id=recipient["patient_id"]
        con=connect()
        row=con.execute(
            "SELECT p.mobile_number,cp.birthday_wishes,cp.festival_greetings,cp.vaccination_reminders,"
            "cp.announcements,cp.promotional_messages,cp.instagram_links "
            "FROM patients p LEFT JOIN communication_preferences cp ON cp.patient_id=p.patient_id "
            "WHERE p.patient_id=?",
            (patient_id,),
        ).fetchone()
        if not row:
            con.close()
            QMessageBox.warning(self,"Recipient","Patient record was not found.")
            return False
        consent_field=COMMUNICATION_CONSENT_FIELDS.get(category)
        if consent_field and not row[consent_field]:
            con.close()
            QMessageBox.warning(self,"Consent","Guardian consent is not enabled for this message category.")
            return False
        if category=="Instagram Promotion" and not row["instagram_links"]:
            con.close()
            QMessageBox.warning(self,"Consent","Consent for Instagram and social links is not enabled.")
            return False
        phone=normalize_indian_mobile(row["mobile_number"] or "")
        digits="".join(character for character in phone if character.isdigit())
        if len(digits)!=12 or not digits.startswith("91"):
            con.close()
            QMessageBox.warning(self,"Recipient","A valid Indian mobile number is required.")
            return False
        today=date.today().isoformat()
        duplicate=con.execute(
            "SELECT 1 FROM communication_history WHERE patient_id=? AND category=? AND content=? "
            "AND substr(sent_at,1,10)=? AND COALESCE(attachment_path,'')=? AND status IN ('Opened in WhatsApp','Sent') LIMIT 1",
            (patient_id,category,message,today,attachment_path),
        ).fetchone()
        if duplicate:
            con.close()
            QMessageBox.information(self,"Already opened or sent","This message was already opened or marked sent today. Use Retry unsent draft in history if you have not sent it.")
            return False
        opened,sending_mode,error=launch_whatsapp_message(digits,message)
        status="Opened in WhatsApp" if opened else "Failed"
        con.execute(
            "INSERT INTO communication_history(patient_id,guardian_mobile,category,content,sent_at,sending_mode,status,error_details,attachment_path) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (patient_id,phone,category,message,datetime.now().isoformat(timespec="seconds"),
             sending_mode,status,error,attachment_path or None),
        )
        audit(
            con,self.main.current_user["username"],
            "WhatsApp conversation opened" if opened else "WhatsApp conversation failed",
            f"patient={patient_id}; category={category}",
        )
        con.commit()
        con.close()
        if not opened:
            QMessageBox.warning(self,"WhatsApp",error)
        else:
            if attachment_path:
                try:
                    reveal_receipt_in_file_manager(Path(attachment_path))
                except OSError as exc:
                    QMessageBox.warning(self,"Attach PDF manually",f"Could not select the PDF in File Explorer: {exc}\nAttach {attachment_path} manually in WhatsApp.")
            if not quiet:
                self.tabs.setCurrentIndex(2)
                QMessageBox.information(self,"Draft ready in WhatsApp",
                    ("Drag the selected PDF into WhatsApp. " if attachment_path else "") +
                    "Review and send in WhatsApp, then click 'I sent it — mark selected as sent' below (the new message is selected).")
        self.refresh_history()
        return opened

    def start_bulk_greetings(self):
        compose=GreetingComposeDialog(self)
        if not compose.exec():
            return
        category=compose.category.currentText()
        selection=BulkGreetingSelectionDialog(category,self)
        if not selection.exec():
            return
        patient_ids=selection.selected_patient_ids()
        if not patient_ids:
            return
        field=COMMUNICATION_CONSENT_FIELDS[category]
        placeholders=",".join("?" for _ in patient_ids)
        con=connect()
        rows=con.execute(
            "SELECT p.patient_id,p.title,p.full_name,p.guardian_name,p.mobile_number,cp.instagram_links "
            "FROM patients p JOIN communication_preferences cp ON cp.patient_id=p.patient_id "
            f"WHERE p.active=1 AND cp.{field}=1 AND p.patient_id IN ({placeholders}) "
            "ORDER BY p.full_name",
            patient_ids,
        ).fetchall()
        instagram=con.execute(
            "SELECT value FROM settings WHERE key='instagram_url'"
        ).fetchone()
        con.close()
        recipients=[]
        rows_by_id={row["patient_id"]:row for row in rows}
        for patient_id in patient_ids:
            row=rows_by_id.get(patient_id)
            if row is None:
                continue
            phone=normalize_indian_mobile(row["mobile_number"] or "")
            digits="".join(character for character in phone if character.isdigit())
            if len(digits)!=12 or not digits.startswith("91"):
                continue
            recipients.append({
                "patient_id":row["patient_id"],
                "patient_name":row["full_name"],
                "patient_title":row["title"] or "",
                "guardian_name":row["guardian_name"] or "",
                "mobile_number":phone,
                "instagram_links":bool(row["instagram_links"]),
            })
        if len(recipients)!=len(patient_ids):
            QMessageBox.warning(
                self,"Some recipients skipped",
                "Some selected patients no longer have the required greeting consent or a valid mobile number. "
                "Only eligible recipients were added to the queue.",
            )
        if not recipients:
            return
        queue=GreetingQueueDialog(
            category,recipients,instagram["value"] if instagram else "",
            lambda recipient,category,message: self.open_personalized_message(
                recipient,category,message,quiet=True
            ),
            compose.occasion.text().strip() if category=="Festival Greetings" else "",
            compose.message.toPlainText(),
            self,
        )
        queue.exec()
        self.refresh_history()
    def refresh_history(self):
        con=connect(); rows=con.execute("SELECT h.*,p.full_name FROM communication_history h LEFT JOIN patients p USING(patient_id) ORDER BY sent_at DESC").fetchall(); con.close()
        self.history_ids = [r["log_id"] for r in rows]
        set_rows(self.history,[(r["sent_at"],r["full_name"] or "-",r["category"],r["status"],r["sending_mode"],
                               r["confirmed_sent_at"] or "",r["confirmed_sent_by"] or "") for r in rows],7)
        if rows: self.history.selectRow(0)

    def selected_message(self):
        index = self.history.currentRow()
        if index < 0 or index >= len(self.history_ids):
            QMessageBox.information(self,"Select message","Select a message in history first.")
            return None
        con = connect()
        row = con.execute("SELECT * FROM communication_history WHERE log_id=?", (self.history_ids[index],)).fetchone()
        con.close()
        return row

    def view_history_message(self):
        row = self.selected_message()
        if not row: return
        dialog = QDialog(self); dialog.setWindowTitle("Message details"); dialog.resize(600, 430)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"To: {row['guardian_mobile']} | {row['category']} | {row['status']}"))
        content = QTextEdit(); content.setReadOnly(True); content.setPlainText(row["content"] or "")
        layout.addWidget(content)
        attachment = QLabel("PDF: " + (row["attachment_path"] or "None")); attachment.setWordWrap(True)
        layout.addWidget(attachment)
        close = QPushButton("Close"); close.clicked.connect(dialog.accept); layout.addWidget(close)
        dialog.exec()

    def mark_selected_sent(self):
        row = self.selected_message()
        if not row: return
        if row["status"] != "Opened in WhatsApp":
            QMessageBox.information(self,"Message status","Only an opened WhatsApp draft can be marked sent.")
            return
        if QMessageBox.question(self,"Confirm sent",
            f"Have you sent this {row['category']} to {row['guardian_mobile']} in WhatsApp"
            + (", including the PDF?" if row["attachment_path"] else "?")
            + "\nThis records your confirmation; delivery is not verified automatically.") != QMessageBox.StandardButton.Yes:
            return
        mark_message_sent(row["log_id"], self.main.current_user["username"])
        self.refresh_history()

    def retry_history_message(self):
        row = self.selected_message()
        if not row: return
        if row["status"] not in ("Opened in WhatsApp", "Failed"):
            QMessageBox.information(self,"Already sent","Only failed or unconfirmed drafts can be retried.")
            return
        con = connect()
        preferences = con.execute("SELECT * FROM communication_preferences WHERE patient_id=?", (row["patient_id"],)).fetchone()
        con.close()
        consent = "whatsapp_receipts" if row["category"] in ("Consultation Receipt", "Pharmacy Receipt") else COMMUNICATION_CONSENT_FIELDS.get(row["category"])
        if (consent and (not preferences or not preferences[consent])) or (
            row["category"] == "Instagram Promotion" and (not preferences or not preferences["instagram_links"])):
            QMessageBox.warning(self,"Consent","Consent is no longer enabled for this message type.")
            return
        attachment = row["attachment_path"]
        if attachment and not Path(attachment).is_file():
            QMessageBox.warning(self,"PDF unavailable","The original PDF is missing. Prepare a new message and choose the PDF again.")
            return
        phone = normalize_indian_mobile(row["guardian_mobile"] or "")
        if not re.fullmatch(r"\+91[0-9]{10}", phone):
            QMessageBox.warning(self,"Invalid mobile","Prepare a new message with a valid mobile number.")
            return
        if QMessageBox.question(self,"Retry unsent draft",
            f"Reopen this message to {phone}? Continue only if it has not already been sent in WhatsApp.") != QMessageBox.StandardButton.Yes:
            return
        opened, mode, error = launch_whatsapp_message(phone[1:], row["content"])
        con = connect()
        con.execute("UPDATE communication_history SET status=?,sending_mode=?,error_details=? WHERE log_id=?",
                    ("Opened in WhatsApp" if opened else "Failed", mode, error, row["log_id"]))
        audit(con,self.main.current_user["username"],"WhatsApp draft retried",f"message={row['log_id']}")
        con.commit(); con.close()
        if not opened:
            QMessageBox.warning(self,"WhatsApp",error)
        elif attachment:
            try:
                reveal_receipt_in_file_manager(Path(attachment))
            except OSError as exc:
                QMessageBox.warning(self,"Attach PDF manually",str(exc))
        self.refresh_history()


class Reports(QWidget):
    def __init__(self,main):
        super().__init__(); self.main=main
        layout=QVBoxLayout(self)
        controls=QHBoxLayout(); self.start=QDateEdit(QDate.currentDate().addDays(-30)); self.start.setCalendarPopup(True)
        self.end=QDateEdit(QDate.currentDate()); self.end.setCalendarPopup(True)
        controls.addWidget(QLabel("From")); controls.addWidget(self.start); controls.addWidget(QLabel("To")); controls.addWidget(self.end)
        export=QPushButton("Export CSV"); export.clicked.connect(self.export_csv); controls.addWidget(export)
        layout.addLayout(controls)
        self.report=table(["Metric","Value"])
        layout.addWidget(self.report); self.refresh()
        self.start.dateChanged.connect(lambda: self.refresh()); self.end.dateChanged.connect(lambda: self.refresh())
    def refresh(self):
        start=self.start.date().toPython().isoformat()+"T00:00:00"; end=self.end.date().toPython().isoformat()+"T23:59:59"
        con=connect()
        metrics=[
            ("Patient visits",con.execute("SELECT COUNT(*) FROM visits WHERE visit_date BETWEEN ? AND ?",(start,end)).fetchone()[0]),
            ("New patients",con.execute("SELECT COUNT(*) FROM patients WHERE registration_date BETWEEN ? AND ?",(start,end)).fetchone()[0]),
            ("Consultation revenue",con.execute("SELECT COALESCE(SUM(total_cents),0) FROM consultation_bills WHERE cancelled=0 AND bill_date BETWEEN ? AND ?",(start,end)).fetchone()[0]),
            ("Pharmacy revenue",con.execute("SELECT COALESCE(SUM(total_cents),0) FROM pharmacy_bills WHERE cancelled=0 AND bill_date BETWEEN ? AND ?",(start,end)).fetchone()[0]),
            ("Consultation discounts",con.execute("SELECT COALESCE(SUM(discount_cents),0) FROM consultation_bills WHERE cancelled=0 AND bill_date BETWEEN ? AND ?",(start,end)).fetchone()[0]),
            ("Pharmacy discounts",con.execute("SELECT COALESCE(SUM(discount_cents),0) FROM pharmacy_bills WHERE cancelled=0 AND bill_date BETWEEN ? AND ?",(start,end)).fetchone()[0]),
        ]
        con.close()
        set_rows(self.report,[ (m, money(v) if "revenue" in m.lower() or "discount" in m.lower() else str(v)) for m,v in metrics],2)
    def export_csv(self):
        path=QFileDialog.getSaveFileName(self,"Export Report","Clinic_Report.csv","CSV (*.csv)")[0]
        if not path:return
        import csv
        with open(path,"w",newline="",encoding="utf-8-sig") as f:
            w=csv.writer(f); w.writerow(["Metric","Value"])
            for r in range(self.report.rowCount()):
                w.writerow([self.report.item(r,c).text() for c in range(2)])
        QMessageBox.information(self,"Exported","Report exported successfully.")


class SettingsPage(QWidget):
    def __init__(self,main):
        super().__init__(); self.main=main
        layout=QVBoxLayout(self); form=QFormLayout()
        con=connect(); s={r["key"]:r["value"] for r in con.execute("SELECT * FROM settings")}; con.close()
        self.fields={}
        labels={
            "doctor_name":"Doctor name","clinic_name":"Clinic name","clinic_address":"Address",
            "clinic_phone":"Mobile number","doctor_qualifications":"Qualifications",
            "doctor_registration":"Registration number","instagram_url":"Instagram URL",
            "new_consultation_fee_cents":"New consultation fee (₹)",
            "followup_consultation_fee_cents":"Follow-up fee (₹)",
            "followup_window_days":"Follow-up window (days)",
            "low_stock_threshold":"Low-stock threshold",
        }
        for key,label in labels.items():
            value=s.get(key,"")
            if "fee_cents" in key: value=str(int(value)//100)
            if key=="clinic_address":
                w=QTextEdit(value)
            elif key=="followup_window_days":
                w=QSpinBox(); w.setRange(0,3650); w.setValue(int(value))
            else:
                w=QLineEdit(value)
            if key=="clinic_address": w.setMaximumHeight(70)
            self.fields[key]=w; form.addRow(label,w)
        requirements=QPushButton("Patient field requirements")
        requirements.clicked.connect(self.configure_patient_fields)
        form.addRow(requirements)
        save=QPushButton("Save Settings"); save.setObjectName("primary"); save.clicked.connect(self.save)
        form.addRow(save); layout.addLayout(form)
        if self.main.current_user["role"]=="admin":
            users=QPushButton("Add Staff Account"); users.clicked.connect(self.add_staff_account)
            layout.addWidget(users)
    def save(self):
        con=connect(); now=datetime.now().isoformat(timespec="seconds")
        for key,w in self.fields.items():
            value=(
                w.toPlainText().strip() if isinstance(w,QTextEdit)
                else str(w.value()) if isinstance(w,QSpinBox)
                else w.text().strip()
            )
            if "fee_cents" in key:
                try:
                    value=str(int(float(value)*100))
                except (ValueError, OverflowError):
                    con.close()
                    QMessageBox.warning(self,"Invalid fee","Consultation fees must be valid numbers.")
                    return
            con.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        (key,value,now))
        audit(con,self.main.current_user["username"],"Settings changed",""); con.commit(); con.close()
        QMessageBox.information(self,"Saved","Settings saved.")
    def configure_patient_fields(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Patient field requirements")
        form = QFormLayout(dialog)
        note = QLabel("Required fields are marked with *. Mobile number is always required. Manual age is required only when DOB is unknown.")
        note.setWordWrap(True)
        form.addRow(note)
        choices = {}
        for key, required in patient_requirements().items():
            choice = QComboBox()
            choice.addItems(["Not required", "Required"])
            choice.setCurrentIndex(int(required))
            if key == "mobile":
                choice.setEnabled(False)
                choice.setToolTip("A 10-digit mobile number is required for every patient.")
            choices[key] = choice
            form.addRow(PATIENT_FIELDS[key], choice)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        con = connect()
        now = datetime.now().isoformat(timespec="seconds")
        for key, choice in choices.items():
            con.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        ("patient_required_" + key, str(choice.currentIndex()), now))
        audit(con, self.main.current_user["username"], "Patient field requirements changed", "")
        con.commit()
        con.close()
        for widget in QApplication.allWidgets():
            if isinstance(widget, (PatientRegistration, PatientEditDialog)):
                refresh_patient_labels(widget)
        QMessageBox.information(self, "Saved", "Patient field requirements saved.")

    def add_staff_account(self):
        d=QDialog(self); d.setWindowTitle("Add Staff Account"); f=QFormLayout(d)
        username=QLineEdit()
        role=QComboBox(); role.addItems(["doctor","reception","pharmacist"])
        password=QLineEdit(); password.setEchoMode(QLineEdit.EchoMode.Password)
        confirm=QLineEdit(); confirm.setEchoMode(QLineEdit.EchoMode.Password)
        f.addRow("Username",username); f.addRow("Role",role); f.addRow("Password",password); f.addRow("Confirm password",confirm)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel); f.addRow(buttons)
        buttons.accepted.connect(d.accept); buttons.rejected.connect(d.reject)
        if not d.exec():return
        account_name=username.text().strip()
        if not account_name or len(password.text())<8 or password.text()!=confirm.text():
            QMessageBox.warning(self,"Check account details","Enter a username, a password of at least 8 characters, and matching confirmation."); return
        con=connect()
        try:
            con.execute("INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?)",
                        (account_name,password_hash(password.text()),role.currentText(),1,datetime.now().isoformat(timespec="seconds")))
        except sqlite3.IntegrityError:
            con.close(); QMessageBox.warning(self,"Account exists","That username is already in use."); return
        audit(con,self.main.current_user["username"],"Staff account created",f"{account_name}; role={role.currentText()}")
        con.commit(); con.close()
        QMessageBox.information(self,"Account created",f"{role.currentText().title()} account created. It is available on the sign-in screen.")


class BackupRestore(QWidget):
    def __init__(self,main):
        super().__init__(); self.main=main
        layout=QVBoxLayout(self)
        layout.addWidget(Card("Automatic backup","Once a day, when the app opens"))
        self.status=QLabel(); self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        buttons=QHBoxLayout()
        manual=QPushButton("Backup Now"); manual.setObjectName("primary"); manual.clicked.connect(self.backup)
        folder=QPushButton("Change Backup Folder"); folder.clicked.connect(self.choose_folder)
        open_folder=QPushButton("Open Backup Folder"); open_folder.clicked.connect(self.open_folder)
        restore=QPushButton("Restore Backup"); restore.clicked.connect(self.restore)
        for button in (manual,folder,open_folder,restore): buttons.addWidget(button)
        layout.addLayout(buttons)
        layout.addStretch()
        self.refresh_data()
    def refresh_data(self):
        folder=backup_service.configured_backup_dir()
        last_at,last_path=backup_service.last_backup()
        where=("Google Drive (uploads automatically when Google Drive for desktop is running)"
               if backup_service.is_google_drive_path(folder) else
               "this computer only. Choose a Google Drive folder so a copy is kept off this PC")
        last=(f"{datetime.fromisoformat(last_at).strftime('%d %b %Y, %I:%M %p')}\n{last_path}"
              if last_at else "No backup yet")
        self.status.setText(
            f"Backup folder: {folder}\nStored on: {where}\n\n"
            f"Last backup: {last}\n\n"
            f"The newest {backup_service.BACKUP_KEEP} backups are kept; older ones are deleted automatically.\n"
            f"Database in use: {DB_PATH}"
        )
    def backup(self):
        try:
            path,warning=backup_service.make_backup()
        except (OSError,sqlite3.Error) as exc:
            QMessageBox.critical(self,"Backup failed",f"Could not create the backup:\n{exc}")
            return
        self.refresh_data()
        if warning:
            QMessageBox.warning(self,"Backup saved locally",warning)
        else:
            QMessageBox.information(self,"Backup",f"Backup created:\n{path}")
    def choose_folder(self):
        start=str(backup_service.configured_backup_dir())
        folder=QFileDialog.getExistingDirectory(self,"Choose backup folder (for example in Google Drive)",start)
        if not folder:return
        backup_service.set_backup_dir(folder)
        self.refresh_data()
    def open_folder(self):
        folder=backup_service.configured_backup_dir()
        if not folder.is_dir():
            QMessageBox.information(self,"Backup folder","The folder does not exist yet. Choose Backup Now to create it.")
            return
        os.startfile(str(folder))
    def restore(self):
        if self.main.current_user["role"]!="admin":
            QMessageBox.warning(self,"Authorization","Administrator authorization required."); return
        path=QFileDialog.getOpenFileName(self,"Select Backup",str(backup_service.configured_backup_dir()),"SQLite Database (*.db)")[0]
        if not path:return
        if QMessageBox.question(self,"Restore","Replace all current clinic data with this backup? A safety copy of the current data is saved first.") != QMessageBox.StandardButton.Yes:return
        try:
            safety=backup_service.restore_database(path)
        except (OSError,sqlite3.Error) as exc:
            QMessageBox.critical(self,"Restore failed",f"The backup was not restored:\n{exc}")
            return
        QMessageBox.information(
            self,"Restore",
            f"Database restored. A copy of the previous data was saved to:\n{safety}\n\nThe app will now close; open it again to continue.",
        )
        QApplication.instance().quit()


class Dashboard(QWidget):
    def __init__(self,main):
        super().__init__(); self.main=main
        layout=QVBoxLayout(self); layout.setSpacing(12)
        self.refresh_data()

    def refresh_data(self):
        layout=self.layout()
        def clear_layout(container):
            while container.count():
                item=container.takeAt(0)
                if item.widget():
                    item.widget().hide()
                    item.widget().deleteLater()
                elif item.layout():
                    clear_layout(item.layout())
        clear_layout(layout)
        grid=QGridLayout()
        now=datetime.now(); today=now.date().isoformat()
        con=connect()
        visits=con.execute("SELECT COUNT(*) FROM visits WHERE substr(visit_date,1,10)=?",(today,)).fetchone()[0]
        consult=con.execute("SELECT COALESCE(SUM(total_cents),0) FROM consultation_bills WHERE substr(bill_date,1,10)=? AND cancelled=0",(today,)).fetchone()[0]
        pharmacy=con.execute("SELECT COALESCE(SUM(total_cents),0) FROM pharmacy_bills WHERE substr(bill_date,1,10)=? AND cancelled=0",(today,)).fetchone()[0]
        threshold=int(con.execute("SELECT value FROM settings WHERE key='low_stock_threshold'").fetchone()[0])
        low=con.execute("SELECT COUNT(*) FROM medicines WHERE active_status=1 AND available_quantity>0 AND available_quantity<=?",(threshold,)).fetchone()[0]
        out=con.execute("SELECT COUNT(*) FROM medicines WHERE active_status=1 AND available_quantity=0").fetchone()[0]
        birthday_rows=con.execute(
            "SELECT patient_id,full_name,mobile_number FROM patients "
            "WHERE active=1 AND substr(date_of_birth,6,5)=? ORDER BY full_name",
            (now.strftime("%m-%d"),),
        ).fetchall()
        birthdays=len(birthday_rows)
        due_rows=con.execute(
            "SELECT pv.approved_due_date,pv.proposed_due_date,pv.proposed_due_end_date,pv.status,"
            "p.registration_date FROM patient_vaccinations pv "
            "JOIN patients p ON p.patient_id=pv.patient_id "
            "WHERE pv.actual_date IS NULL AND pv.status NOT IN ('Completed','Deferred','Not Applicable',?) "
            "AND COALESCE(pv.approved_due_date,pv.proposed_due_date) IS NOT NULL",
            (REPORTED_VACCINATION_STATUS,),
        ).fetchall()
        overdue=0
        for row in due_rows:
            due=row["approved_due_date"] or row["proposed_due_date"]
            due_end=None if row["approved_due_date"] else row["proposed_due_end_date"]
            registered=date.fromisoformat(row["registration_date"][:10]) if row["registration_date"] else None
            if vaccination_due_status(
                date.fromisoformat(due),
                now.date(),
                date.fromisoformat(due_end) if due_end else None,
                registered,
            )=="Overdue":
                overdue+=1
        con.close()
        cards=[
            ("Today's visits",str(visits),BRAND_PURPLE),
            ("Today's revenue",money(consult+pharmacy),BRAND_MAGENTA),
            ("Low / out of stock",f"{low} / {out}","#C8323C" if out else "#D9822B" if low else BRAND_NAVY),
            ("Today's birthdays",str(birthdays),"#E0679A"),
            ("Overdue vaccinations",str(overdue),"#C8323C" if overdue else BRAND_NAVY),
        ]
        for i,(title,value,accent) in enumerate(cards):
            grid.addWidget(Card(title,value,accent),0,i)
        layout.addLayout(grid)
        birthday_actions=QHBoxLayout()
        birthday_actions.addWidget(QLabel("Today's birthday patients"))
        wish=QPushButton("Prepare birthday wish")
        wish.setEnabled(bool(birthday_rows))
        wish.clicked.connect(self.prepare_birthday)
        birthday_actions.addWidget(wish)
        vaccines=QPushButton("Vaccination reminders")
        vaccines.clicked.connect(self.open_vaccine_reminders)
        birthday_actions.addWidget(vaccines)
        layout.addLayout(birthday_actions)
        self.birthdays=table(["Patient ID", "Name", "Mobile"])
        self.birthdays.setMaximumHeight(140)
        set_rows(self.birthdays, [(r["patient_id"],r["full_name"],r["mobile_number"] or "") for r in birthday_rows],3)
        layout.addWidget(self.birthdays)
        if birthday_rows: self.birthdays.selectRow(0)
        else: layout.addWidget(QLabel("No birthdays today. Check the patient's date of birth in Patient Records if someone is missing."))
        layout.addWidget(QLabel("Recent patient visits"))
        self.recent=table(["Visit","Patient","Type","Date"])
        con=connect()
        rows=con.execute("SELECT v.visit_id,p.full_name,v.visit_type,v.visit_date FROM visits v JOIN patients p USING(patient_id) "
                         "ORDER BY v.visit_date DESC LIMIT 12").fetchall(); con.close()
        set_rows(self.recent,[(r["visit_id"],r["full_name"],r["visit_type"],r["visit_date"]) for r in rows],4)
        layout.addWidget(self.recent)

    def prepare_birthday(self):
        row=self.birthdays.currentRow()
        if row < 0:
            QMessageBox.information(self,"Select patient","Select a birthday patient first.")
            return
        patient_id=self.birthdays.item(row,0).text()
        self.main.navigate("Communications")
        self.main.pages["Communications"].prepare_birthday(patient_id)

    def open_vaccine_reminders(self):
        self.main.pages["Communications"].show_vaccine_reminders()


class ClinicMainWindow(QMainWindow):
    def __init__(self,current_user):
        super().__init__()
        self.current_user=current_user
        self.setWindowTitle("Babies and Children's Clinic - Pediatric Clinic Management")
        self.resize(1280,820)
        root=QWidget(); outer=QHBoxLayout(root); outer.setContentsMargins(0,0,0,0); outer.setSpacing(0)
        sidebar=QFrame(); sidebar.setObjectName("sidebar"); sidebar.setFixedWidth(248)
        side=QVBoxLayout(sidebar); side.setContentsMargins(12,14,12,16); side.setSpacing(2)
        logo=logo_label(218)
        if logo:
            side.addWidget(logo)
        else:
            brand=QLabel("Dr. Deepa")
            brand.setObjectName("brand"); brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
            clinic=QLabel("BABIES & CHILDREN'S CLINIC")
            clinic.setObjectName("brandSub"); clinic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            side.addWidget(brand); side.addWidget(clinic)
        side.addSpacing(6)
        is_admin=current_user["role"]=="admin"
        self.nav={}
        for section,items in NAV_SECTIONS:
            heading=QLabel(section); heading.setObjectName("navSection"); side.addWidget(heading)
            for label,icon,shortcut in items:
                text=label
                if label=="Settings" and not is_admin:
                    icon,text="⇩","Backup and Restore"
                b=QPushButton(f"{icon}   {text}".replace("&","&&")); b.setObjectName("nav")
                if shortcut:
                    b.setToolTip(f"Shortcut: {shortcut}")
                b.clicked.connect(lambda checked=False,l=label:self.navigate(l))
                side.addWidget(b); self.nav[label]=b
        side.addStretch()
        user=QLabel(f"{current_user['username']}  ·  {current_user['role'].title()}")
        user.setObjectName("userLabel"); side.addWidget(user)
        logout=QPushButton("Lock / Sign Out"); logout.clicked.connect(self.logout); side.addWidget(logout)
        outer.addWidget(sidebar)
        self.stack=QStackedWidget(); outer.addWidget(self.stack)
        # Individual pages keep their original names so links, shortcuts and
        # dashboard buttons can open them directly.
        self.pages={
            "Dashboard":Dashboard(self),
            "Patient Registration":PatientRegistration(self),
            "Patient Records":PatientRecords(self),
            "Consultation Billing":ConsultationBilling(self),
            "Medicine Inventory":MedicineInventory(self),
            "Pharmacy Billing":PharmacyBilling(self),
            "Vaccination Management":VaccinationManagement(self),
            "Communications":Communications(self),
            "Reports":Reports(self),
            "Backup and Restore":BackupRestore(self),
        }
        if is_admin:
            self.pages["Settings"]=SettingsPage(self)
        # page label -> (sidebar item, tab index or None)
        self.routes={}
        self.sections={}
        self.section_tabs={}
        for _,items in NAV_SECTIONS:
            for item,_icon,_hint in items:
                labels=[label for label in NAV_TABS.get(item,[item]) if label in self.pages]
                if item not in NAV_TABS:
                    self.sections[item]=self.pages[item]
                    self.routes[item]=(item,None)
                    continue
                tabs=QTabWidget(); tabs.setObjectName("sectionTabs")
                for index,label in enumerate(labels):
                    tabs.addTab(self.pages[label],TAB_TITLES[label])
                    self.routes[label]=(item,index)
                tabs.tabBar().setVisible(len(labels)>1)
                tabs.currentChanged.connect(lambda index,i=item:self._tab_changed(i,index))
                self.sections[item]=tabs
                self.section_tabs[item]=labels
                self.routes.setdefault(item,(item,0))
        for section in self.sections.values(): self.stack.addWidget(section)
        self.setCentralWidget(root)
        self._navigating=False
        self.navigate("Dashboard")
        QShortcut(QKeySequence("F2"),self,lambda:self.navigate("Patient Registration"))
        QShortcut(QKeySequence("F3"),self,lambda:self.navigate("Patient Records"))
        QShortcut(QKeySequence("F4"),self,lambda:self.navigate("Communications"))
        QShortcut(QKeySequence("F5"),self,lambda:self.navigate("Consultation Billing"))
        QShortcut(QKeySequence("F6"),self,lambda:self.navigate("Pharmacy Billing"))
        QShortcut(QKeySequence("F7"),self,lambda:self.navigate("Medicine Inventory"))
        QShortcut(QKeySequence("F8"),self,lambda:self.navigate("Vaccination Management"))
    def _refresh_page(self,page):
        refresh = getattr(page, "refresh_data", None)
        if refresh:
            refresh()
    def _tab_changed(self,item,index):
        # A tab clicked by the user refreshes like a sidebar click does.
        if not self._navigating and 0 <= index < len(self.section_tabs[item]):
            self._refresh_page(self.pages[self.section_tabs[item][index]])
    def navigate(self,label):
        if label not in self.routes:return
        item,index=self.routes[label]
        section=self.sections[item]
        if index is None:
            self._refresh_page(section)
        else:
            self._navigating=True
            try:
                section.setCurrentIndex(index)
            finally:
                self._navigating=False
            self._refresh_page(self.pages[self.section_tabs[item][index]])
        self.stack.setCurrentWidget(section)
        for name,b in self.nav.items(): b.setProperty("active","true" if name==item else "false"); b.style().unpolish(b); b.style().polish(b)
    def open_patient_billing(self,label,patient_id,visit_id=None):
        self.navigate(label)
        page=self.pages[label]
        page.set_context(patient_id,visit_id)
    def logout(self):
        try:
            clear_remembered_credentials()
        except RememberedCredentialsError as exc:
            QMessageBox.warning(
                self,
                "Sign out",
                f"Could not clear the remembered sign-in. The application will remain open:\n{exc}",
            )
            return
        self.close()


def apply_style(app):
    # Palette from the clinic poster: navy text, magenta highlights,
    # purple actions, lavender surfaces and a pink accent.
    app.setStyleSheet("""
    QWidget { font-family: Segoe UI; font-size: 10pt; color: #273367; }
    QMainWindow, QDialog { background: #FAF6FD; }
    #sidebar { background: #FFFFFF; border-right: 1px solid #EADCF4; }
    #brand { color: #273367; font-size: 20pt; font-weight: 700; }
    #brandSub { color: #CF207D; font-size: 8pt; font-weight: 700; letter-spacing: 1px; }
    #navSection { color: #A07CB8; font-size: 7.5pt; font-weight: 700; letter-spacing: 1px; padding: 12px 12px 3px 12px; }
    QPushButton#nav { text-align: left; color: #273367; background: transparent; border: none; border-radius: 10px; padding: 8px 14px; }
    QPushButton#nav:hover { background: #F3E8FA; color: #883A9F; }
    QPushButton#nav[active="true"] { background: #883A9F; color: white; font-weight: 600; }
    #userLabel { color: #6B6584; padding: 8px; }
    QPushButton { background: white; color: #273367; border: 1px solid #DCC8EA; border-radius: 8px; padding: 8px 14px; }
    QPushButton:hover { background: #F7F0FC; border-color: #883A9F; color: #883A9F; }
    QPushButton:pressed { background: #EFE2F8; }
    QPushButton:disabled { color: #A9A3B8; background: #F4F1F7; border-color: #E6E0EC; }
    QPushButton#primary { background: #883A9F; color: white; border: none; font-weight: 600; }
    QPushButton#primary:hover { background: #CF207D; }
    QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox, QTextEdit {
        background: white; border: 1px solid #DCC8EA; border-radius: 7px; padding: 7px;
        selection-background-color: #883A9F; selection-color: white;
    }
    QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {
        border: 1px solid #883A9F;
    }
    QCheckBox::indicator:checked { background: #883A9F; border: 1px solid #883A9F; border-radius: 3px; }
    QCheckBox::indicator:unchecked { background: white; border: 1px solid #B79BCB; border-radius: 3px; }
    QTableWidget { background: white; alternate-background-color: #FBF7FE; border: 1px solid #EADCF4; border-radius: 10px;
        gridline-color: #F1E8F8; selection-background-color: #E6D3F3; selection-color: #273367; }
    QTableView::item:selected { background: #E6D3F3; color: #273367; }
    QHeaderView::section { background: #F1E6F9; color: #273367; border: none; border-right: 1px solid #E6D3F3; padding: 8px; font-weight: 700; }
    QTabWidget::pane { border: 1px solid #EADCF4; border-radius: 10px; background: #FAF6FD; top: -1px; }
    QTabBar::tab { background: #F1E6F9; color: #6B4C84; border-radius: 10px; padding: 7px 18px; margin: 4px 6px 6px 0; }
    QTabBar::tab:selected { background: #883A9F; color: white; font-weight: 600; }
    QTabBar::tab:hover:!selected { background: #E6D3F3; }
    #card { background: white; border: 1px solid #EADCF4; border-radius: 14px; }
    #cardTitle { color: #6B6584; font-size: 9pt; }
    #cardValue { font-size: 17pt; font-weight: 700; }
    #loginTitle { color: #CF207D; font-size: 14pt; font-weight: 700; }
    QPushButton#linkButton { background: transparent; border: none; color: #883A9F; text-decoration: underline; padding: 2px 0; text-align: left; }
    QPushButton#linkButton:hover { color: #CF207D; }
    QToolTip { background: #273367; color: white; border: none; padding: 4px; }
    """)


APP_ICON_PATH = ASSET_DIR / "clinic_icon.ico"
APP_USER_MODEL_ID = "DrDeepa.BabiesAndChildrensClinic"


def use_clinic_taskbar_identity():
    """Give the app its own Windows taskbar entry (and icon) instead of Python's."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def main():
    init_db()
    use_clinic_taskbar_identity()
    app=QApplication(sys.argv)
    if APP_ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(APP_ICON_PATH)))
    apply_style(app)
    current_user = None
    initial_username = ""
    try:
        credentials = load_remembered_credentials()
    except RememberedCredentialsError as exc:
        QMessageBox.warning(
            None,
            "Remembered sign-in unavailable",
            f"Saved sign-in could not be used. Please sign in manually.\n\n{exc}",
        )
        try:
            clear_remembered_credentials()
        except RememberedCredentialsError as clear_error:
            QMessageBox.warning(None, "Remembered sign-in", str(clear_error))
        credentials = None

    if credentials:
        initial_username, password = credentials
        con = connect()
        current_user = authenticate(con, initial_username, password)
        con.close()
        if not current_user:
            QMessageBox.warning(
                None,
                "Saved sign-in expired",
                "The saved account is no longer active or its password changed. Please sign in again.",
            )
            try:
                clear_remembered_credentials()
            except RememberedCredentialsError as exc:
                QMessageBox.warning(None, "Remembered sign-in", str(exc))

    if not current_user:
        login=LoginDialog(initial_username)
        if login.exec()!=QDialog.DialogCode.Accepted:
            return 0
        current_user = login.user

    window=ClinicMainWindow(current_user)
    window.show()
    try:
        _, backup_warning = backup_service.run_daily_backup()
    except (OSError, sqlite3.Error) as exc:
        backup_warning = f"Today's automatic backup failed: {exc}\nUse Settings → Backup and Restore → Backup Now."
    if backup_warning:
        QMessageBox.warning(window, "Backup", backup_warning)
    return app.exec()


if __name__=="__main__":
    raise SystemExit(main())

