import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import database
import main as clinic_main
from database import init_db
from services import (
    pediatric_age, normalize_indian_mobile, password_hash,
    recommended_vaccine_date, vaccination_due_status, format_vaccine_window,
    format_vaccine_age,
    REPORTED_VACCINATION_STATUS, vaccination_record_status,
)


def test_configurable_patient_requirements(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QDialog, QComboBox

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    init_db(db_path).close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(clinic_main.QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(clinic_main.QMessageBox, "warning", lambda *args: None)
    main = SimpleNamespace(current_user={"username": "admin", "role": "admin"})
    registration = clinic_main.PatientRegistration(main)
    assert not clinic_main.validate_patient_fields(registration)

    def configure(dialog):
        choices = dict(zip(clinic_main.PATIENT_FIELDS, dialog.findChildren(QComboBox)))
        choices["name"].setCurrentIndex(0)
        choices["guardian"].setCurrentIndex(1)
        choices["manual_age"].setCurrentIndex(1)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", configure)
    settings = clinic_main.SettingsPage(main)
    settings.configure_patient_fields()
    assert not clinic_main.patient_requirements()["name"]
    assert not clinic_main.validate_patient_fields(registration)
    registration.guardian.setText("Parent")
    registration.mobile.setText("8125775323")
    assert clinic_main.validate_patient_fields(registration)
    registration.dob_known.setChecked(False)
    assert not clinic_main.validate_patient_fields(registration)
    registration.manual_age.setText("2 years")
    assert clinic_main.validate_patient_fields(registration)
    registration.save()
    con = database.connect(db_path)
    patient = con.execute("SELECT * FROM patients WHERE guardian_name='Parent'").fetchone()
    assert patient["date_of_birth"] is None
    edit = clinic_main.PatientEditDialog(patient, None)
    edit.guardian.clear()
    assert not clinic_main.validate_patient_fields(edit)
    con.close()
    edit.close()
    registration.close()
    settings.close()
    app.processEvents()


def test_patient_mobile_validation_blocks_invalid_saves(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QDialog
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute("INSERT INTO settings(key,value,updated_at) VALUES('patient_required_mobile','0','2026-11-26')")
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(clinic_main.QMessageBox, "information", lambda *args: None)
    warnings = []
    monkeypatch.setattr(clinic_main.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    registration = clinic_main.PatientRegistration(SimpleNamespace(current_user={"username": "admin"}))
    registration.name.setText("Test Patient")
    assert clinic_main.patient_requirements()["mobile"]
    invalid = ["", "   ", "123456789", "12345678901", "+91 123456789", "8125775323abc", "+44 8125775323"]
    for number in invalid:
        registration.mobile.setText(number)
        registration.save()
    con = database.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 0
    con.close()
    assert len(warnings) == len(invalid)
    for number in ["8125775323", "+918125775323", "918125775323", "+91 81257 75323"]:
        registration.mobile.setText(number)
        assert clinic_main.validate_patient_fields(registration)
    registration.alt_mobile.setText("1234")
    assert not clinic_main.validate_patient_fields(registration)
    registration.alt_mobile.clear()
    registration.save()
    con = database.connect(db_path)
    patient = con.execute("SELECT * FROM patients").fetchone()
    assert patient["mobile_number"] == "+918125775323"
    con.close()
    edit = clinic_main.PatientEditDialog(patient, None)
    for number in invalid:
        edit.mobile.setText(number)
        edit.accept()
        assert edit.result() == QDialog.DialogCode.Rejected
    edit.mobile.setText("8125775323")
    edit.accept()
    assert edit.result() == QDialog.DialogCode.Accepted
    edit.close()
    registration.close()
    app.processEvents()


def test_duplicate_patient_warning_allows_siblings(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "clinic.db"
    con = init_db(db)
    con.execute("INSERT INTO patients(patient_id,full_name,mobile_number,registration_date) VALUES('PED-000001','First Child','+918125775323','2026-11-26')")
    con.commit(); con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db))
    monkeypatch.setattr(clinic_main.QMessageBox, "information", lambda *args: None)
    assert len(clinic_main.possible_patient_matches(" FIRST  child ", "8125775324")) == 1
    assert len(clinic_main.possible_patient_matches("Sibling", "8125775323")) == 1
    assert clinic_main.possible_patient_matches("Different", "8125775324") == []
    widget = clinic_main.PatientRegistration(SimpleNamespace(current_user={"username":"admin"}))
    widget.name.setText("Sibling")
    widget.mobile.setText("8125775323")
    monkeypatch.setattr(clinic_main,"confirm_new_patient",lambda *args:False)
    widget.save()
    con=database.connect(db)
    assert con.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 1
    con.close()
    monkeypatch.setattr(clinic_main,"confirm_new_patient",lambda *args:True)
    widget.save()
    con=database.connect(db)
    assert con.execute("SELECT COUNT(*) FROM patients WHERE mobile_number='+918125775323'").fetchone()[0] == 2
    con.close(); widget.close(); app.processEvents()


def test_doctor_message_pdf_links_and_sent_tracking(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    app=QApplication.instance() or QApplication([])
    db=tmp_path / "clinic.db"
    con=init_db(db)
    con.execute("INSERT INTO patients(patient_id,full_name,mobile_number,registration_date) VALUES('PED-000001','Child','+918125775323','2026-11-26')")
    con.commit(); con.close()
    monkeypatch.setattr(clinic_main,"connect",lambda:database.connect(db))
    monkeypatch.setattr(QMessageBox,"information",lambda *args:None)
    monkeypatch.setattr(QMessageBox,"warning",lambda *args:None)
    monkeypatch.setattr(QMessageBox,"question",lambda *args:QMessageBox.StandardButton.Yes)
    opened=[]; revealed=[]
    monkeypatch.setattr(clinic_main,"launch_whatsapp_message",lambda phone,message:(opened.append((phone,message)) or True,"WhatsApp Desktop",""))
    monkeypatch.setattr(clinic_main,"reveal_receipt_in_file_manager",lambda path:revealed.append(path))
    page=clinic_main.Communications(SimpleNamespace(current_user={"username":"doctor","role":"doctor"}))
    page.category.setCurrentText("Doctor Message / Article")
    page.message.setPlainText("Dear {Guardian Name}, information for {Patient Name}.")
    page.resources.setPlainText("https://www.youtube.com/watch?v=example\nhttps://www.instagram.com/clinic/")
    pdf=tmp_path / "Article.pdf"; pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    page.attachment_path=str(pdf)
    page.open_whatsapp()
    assert "information for Child" in opened[0][1]
    assert "https://www.youtube.com/watch?v=example" in opened[0][1]
    assert "Article.pdf" in opened[0][1]
    assert revealed == [pdf]
    row=page.selected_message()
    assert row["status"] == "Opened in WhatsApp"
    assert row["attachment_path"] == str(pdf)
    assert not row["confirmed_sent_at"]
    page.retry_history_message()
    assert len(opened) == 2
    page.mark_selected_sent()
    row=page.selected_message()
    assert row["status"] == "Sent"
    assert row["confirmed_sent_by"] == "doctor"
    assert row["confirmed_sent_at"]
    assert not clinic_main.mark_message_sent(row["log_id"],"admin")
    page.retry_history_message()
    page.open_whatsapp()
    assert len(opened) == 2
    page.resources.setPlainText("https://[broken")
    page.open_whatsapp()
    assert len(opened) == 2
    page.reset_message()
    assert page.attachment_path == ""
    assert page.resources.toPlainText() == ""
    page.close(); app.processEvents()


@pytest.mark.parametrize("category", ["Birthday Wishes", "Vaccination Reminder"])
def test_queue_sent_confirmation_requires_opened_draft(tmp_path, monkeypatch, category):
    from PySide6.QtWidgets import QApplication, QWidget
    app=QApplication.instance() or QApplication([])
    db=tmp_path / "clinic.db"
    init_db(db).close()
    monkeypatch.setattr(clinic_main,"connect",lambda:database.connect(db))
    parent=QWidget()
    parent.main=SimpleNamespace(current_user={"username":"doctor"})
    recipient=dict(patient_id="PED-000001",patient_name="Child",patient_title="",guardian_name="Parent",vaccines=[])
    def opened(recipient, *args):
        con=database.connect(db)
        con.execute("INSERT INTO communication_history(patient_id,category,content,status) VALUES(?,?,?,'Opened in WhatsApp')",
                    (recipient["patient_id"],category,args[-1]))
        con.commit(); con.close()
        return True
    if category == "Birthday Wishes":
        queue=clinic_main.GreetingQueueDialog(category,[recipient],"",opened,parent=parent)
    else:
        queue=clinic_main.DueReminderQueueDialog([recipient],opened,parent)
    assert not queue.sent_button.isEnabled()
    queue.open_current()
    assert queue.sent_button.isEnabled()
    queue.sent_button.click()
    con=database.connect(db)
    row=con.execute("SELECT * FROM communication_history").fetchone()
    assert row["status"] == "Sent"
    assert row["confirmed_sent_by"] == "doctor"
    con.close()
    assert not queue.sent_button.isEnabled()
    queue.template.setPlainText("A changed message")
    assert not queue.sent_button.isEnabled()
    assert not queue.next_button.isEnabled()
    queue.close(); parent.close(); app.processEvents()


def test_message_tracking_migration_preserves_existing_logs(tmp_path):
    db=tmp_path / "clinic.db"
    con=sqlite3.connect(db)
    con.executescript(database.SCHEMA)
    con.execute("INSERT INTO communication_history(patient_id,category,content,status) VALUES('OLD','General Message','Old message','Opened in WhatsApp')")
    con.commit(); con.close()
    for _ in range(2):
        con=init_db(db)
        row=con.execute("SELECT * FROM communication_history").fetchone()
        assert row["content"] == "Old message"
        assert row["confirmed_sent_at"] is None
        assert row["attachment_path"] is None
        con.close()


def test_pediatric_age_formats(tmp_path):
    assert pediatric_age("2026-11-20", date(2026, 11, 25)) == "5 Days"
    assert pediatric_age("2026-05-25", date(2026, 11, 25)).endswith("Months")


def test_indian_mobile_normalization():
    assert normalize_indian_mobile("8125775323") == "+918125775323"
    assert normalize_indian_mobile("918125775323") == "+918125775323"


def test_vaccine_due_date_and_status_calculation():
    assert recommended_vaccine_date(date(2024, 1, 31), 1, "Months") == date(2024, 2, 29)
    assert recommended_vaccine_date(date(2025, 2, 28), 1, "Years") == date(2026, 2, 28)
    with pytest.raises(ValueError):
        recommended_vaccine_date(date(2025, 1, 1), -1, "Days")
    today = date(2025, 1, 1)
    assert vaccination_due_status(today - timedelta(days=1), today) == "Overdue"
    assert vaccination_due_status(today, today) == "Due"
    assert vaccination_due_status(today + timedelta(days=1), today) == "Upcoming"
    assert vaccination_due_status(today - timedelta(days=5), today, today + timedelta(days=5)) == "Due"
    assert vaccination_due_status(today - timedelta(days=6), today, today - timedelta(days=1)) == "Overdue"
    registered = date(2025, 1, 1)
    assert vaccination_due_status(
        registered - timedelta(days=1), today, registration_date=registered
    ) == "Past"
    assert vaccination_due_status(
        registered, registered + timedelta(days=1), registration_date=registered
    ) == "Overdue"
    assert vaccination_due_status(
        registered - timedelta(days=5), registered + timedelta(days=2),
        registered + timedelta(days=5), registration_date=registered,
    ) == "Due"
    assert vaccination_due_status(
        registered - timedelta(days=5), registered + timedelta(days=2),
        registered - timedelta(days=1), registration_date=registered,
    ) == "Past"
    assert format_vaccine_window("2025-01-01", "2025-01-31") == "01-01-2025 to 31-01-2025"
    assert vaccination_record_status("At this clinic", "2025-01-01") == "Completed"
    assert vaccination_record_status("Elsewhere", None) == REPORTED_VACCINATION_STATUS
    with pytest.raises(ValueError):
        vaccination_record_status("At this clinic", None)


def test_vaccine_age_formatting():
    assert format_vaccine_age(0, None, "Days") == "Birth"
    assert format_vaccine_age(1, None, "Years") == "1 year"
    assert format_vaccine_age(6, 9, "Months") == "6-9 months"
    assert format_vaccine_age(None, None, None) == "-"


def test_unverified_external_vaccination_does_not_trigger_due_reminder(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute(
        "INSERT INTO patients(patient_id,full_name,registration_date) "
        "VALUES('PED-VAX-0004','Rishab','2026-01-01')"
    )
    con.execute(
        "INSERT INTO patient_vaccinations(patient_id,vaccine_name,dose_number,proposed_due_date,status,location,updated_at) "
        "VALUES('PED-VAX-0004','BCG',1,'2020-08-10',?,'Elsewhere','2026-01-01')",
        (REPORTED_VACCINATION_STATUS,),
    )
    con.commit()
    con.close()

    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    widget = clinic_main.VaccinationManagement(
        SimpleNamespace(current_user={"username": "reception", "role": "reception"})
    )
    widget.patient.setCurrentIndex(widget.patient.findData("PED-VAX-0004"))
    check_item = widget.records.item(0, 6)
    assert check_item is not None
    assert not (check_item.flags() & clinic_main.Qt.ItemFlag.ItemIsUserCheckable)
    assert widget.due_table.rowCount() == 0
    widget.close()
    app.processEvents()


def test_iap_schedule_import_is_repeatable_and_keeps_ranges(tmp_path):
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    assert con.execute("SELECT COUNT(*) FROM vaccine_master").fetchone()[0] == 43
    window = con.execute(
        "SELECT recommended_age,recommended_age_max,age_unit FROM vaccine_master "
        "WHERE vaccine_name='Typhoid Conjugate Vaccine' AND dose_number=1"
    ).fetchone()
    assert tuple(window) == (6, 9, "Months")
    assert con.execute(
        "SELECT dose_number FROM vaccine_master WHERE vaccine_name='OPV'"
    ).fetchone()[0] == 0
    con.close()

    con = init_db(db_path)
    assert con.execute("SELECT COUNT(*) FROM vaccine_master").fetchone()[0] == 43
    con.close()


def test_vaccine_schedule_table_keeps_age_groups_chronological(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute(
        "UPDATE vaccine_master SET display_order=100-display_order WHERE age_unit='Weeks'"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))

    widget = clinic_main.VaccinationManagement(
        SimpleNamespace(current_user={"username": "doctor", "role": "doctor"})
    )
    displayed_ages = [
        widget.master.item(row, 0).text()
        for row in range(widget.master.rowCount())
    ]

    assert [age for age in displayed_ages if age.endswith("weeks")] == (
        ["6 weeks"] * 6 + ["10 weeks"] * 6 + ["14 weeks"] * 6
    )
    assert displayed_ages[0] == "Birth"
    assert "6-9 months" in displayed_ages
    assert displayed_ages.index("6 months") < displayed_ages.index("7 months")
    assert displayed_ages.index("7 months") < displayed_ages.index("6-9 months")
    six_week_row = displayed_ages.index("6 weeks")
    assert widget.master.horizontalHeaderItem(0).text() == "Age group"
    assert widget.master.isColumnHidden(7)
    assert widget.master.rowSpan(0, 0) == 3
    assert widget.master.rowSpan(six_week_row, 0) == 6
    widget.master.setCurrentCell(six_week_row, 1)
    assert widget.selected_vaccine_id() == int(widget.master.item(six_week_row, 8).text())
    widget.close()
    app.processEvents()


def test_vaccine_age_window_columns_migrate_existing_database(tmp_path):
    db_path = tmp_path / "legacy.db"
    con = sqlite3.connect(db_path)
    con.executescript(
        "CREATE TABLE vaccine_master (vaccine_id INTEGER PRIMARY KEY, vaccine_name TEXT NOT NULL, "
        "recommended_age INTEGER NOT NULL, age_unit TEXT NOT NULL, dose_number INTEGER NOT NULL DEFAULT 1, "
        "booster INTEGER NOT NULL DEFAULT 0, interval_days INTEGER NOT NULL DEFAULT 0, "
        "routine INTEGER NOT NULL DEFAULT 1, display_order INTEGER NOT NULL DEFAULT 0, "
        "active_status INTEGER NOT NULL DEFAULT 1, notes TEXT);"
        "CREATE TABLE patient_vaccinations (record_id INTEGER PRIMARY KEY, patient_id TEXT NOT NULL, "
        "vaccine_id INTEGER, vaccine_name TEXT NOT NULL, dose_number INTEGER NOT NULL, "
        "proposed_due_date TEXT, approved_due_date TEXT, actual_date TEXT, status TEXT NOT NULL, "
        "location TEXT, remarks TEXT, updated_by TEXT, updated_at TEXT NOT NULL);"
    )
    con.execute(
        "INSERT INTO vaccine_master(vaccine_id,vaccine_name,recommended_age,age_unit,dose_number,notes) "
        "VALUES(1,'1',1,'Years',1,'')"
    )
    con.execute(
        "INSERT INTO patient_vaccinations(record_id,patient_id,vaccine_id,vaccine_name,dose_number,actual_date,status,updated_at) "
        "VALUES(1,'PED-OLD',1,'1',1,'2026-01-01','Completed','2026-01-01')"
    )
    con.commit()
    con.close()

    con = init_db(db_path)
    master_columns = {row["name"] for row in con.execute("PRAGMA table_info(vaccine_master)")}
    patient_columns = {row["name"] for row in con.execute("PRAGMA table_info(patient_vaccinations)")}
    assert "recommended_age_max" in master_columns
    assert "proposed_due_end_date" in patient_columns
    assert con.execute("SELECT COUNT(*) FROM vaccine_master WHERE active_status=1").fetchone()[0] == 43
    assert con.execute("SELECT active_status FROM vaccine_master WHERE vaccine_id=1").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM patient_vaccinations WHERE vaccine_id=1").fetchone()[0] == 1
    con.close()


def test_vaccine_chart_generation_is_idempotent_and_reminders_are_logged(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    today = date.today()
    dob = today - timedelta(days=1)
    con = init_db(db_path)
    con.execute(
        "INSERT INTO patients(patient_id,full_name,date_of_birth,guardian_name,mobile_number,registration_date) "
        "VALUES('PED-VAX-0001','Rishab',?,?,?,?)",
        (dob.isoformat(), "Parent", "8125775323", (today - timedelta(days=2)).isoformat()),
    )
    con.execute(
        "INSERT INTO communication_preferences(patient_id,vaccination_reminders) VALUES('PED-VAX-0001',1)"
    )
    con.execute(
        "INSERT INTO patients(patient_id,full_name,registration_date) "
        "VALUES('PED-VAX-0002','Asha',?)",
        (datetime.now().isoformat(timespec="seconds"),),
    )
    con.execute(
        "INSERT INTO patients(patient_id,full_name,date_of_birth,registration_date) "
        "VALUES('PED-VAX-0003','Legacy Patient',?,?)",
        (dob.isoformat(), datetime.now().isoformat(timespec="seconds")),
    )
    con.execute(
        "INSERT INTO patients(patient_id,full_name,registration_date) "
        "VALUES('PED-VAX-0004','New clinic patient',?)",
        (today.isoformat(),),
    )
    con.execute(
        "INSERT INTO patients(patient_id,full_name,mobile_number,registration_date) "
        "VALUES('PED-VAX-0005','Nila','8000000000',?)",
        ((today - timedelta(days=2)).isoformat(),),
    )
    con.execute(
        "INSERT INTO communication_preferences(patient_id,vaccination_reminders) "
        "VALUES('PED-VAX-0005',1)"
    )
    con.execute("DELETE FROM vaccine_master")
    con.executemany(
        "INSERT INTO vaccine_master(vaccine_name,recommended_age,age_unit,dose_number,display_order,active_status) "
        "VALUES(?,?,?,?,?,1)",
        [
            ("Test Vaccine", 0, "Days", 1, 1),
            ("Later Vaccine", 3, "Weeks", 1, 2),
            ("Legacy Vaccine", 0, "Days", 1, 3),
        ],
    )
    con.execute(
        "INSERT INTO vaccine_master(vaccine_name,recommended_age,recommended_age_max,age_unit,dose_number,display_order) "
        "VALUES('Window Vaccine',6,9,'Months',1,4)"
    )
    con.execute(
        "INSERT INTO patient_vaccinations(patient_id,vaccine_name,dose_number,actual_date,status,updated_at) "
        "VALUES('PED-VAX-0001','Legacy Vaccine',1,?,'Completed',?)",
        (today.isoformat(), datetime.now().isoformat(timespec="seconds")),
    )
    con.execute(
        "INSERT INTO patient_vaccinations(patient_id,vaccine_name,dose_number,proposed_due_date,status,updated_at) "
        "VALUES('PED-VAX-0004','Old Vaccine',1,?,'Overdue',?)",
        ((today - timedelta(days=30)).isoformat(), datetime.now().isoformat(timespec="seconds")),
    )
    con.execute(
        "INSERT INTO patient_vaccinations(patient_id,vaccine_name,dose_number,proposed_due_date,status,updated_at) "
        "VALUES('PED-VAX-0005','Nila Vaccine',1,?,'Overdue',?)",
        ((today - timedelta(days=1)).isoformat(), datetime.now().isoformat(timespec="seconds")),
    )
    con.commit()
    con.close()

    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    monkeypatch.setattr(
        clinic_main,
        "launch_whatsapp_message",
        lambda phone, message: (
            phone == "918125775323", "WhatsApp Desktop", ""
        ),
    )
    widget = clinic_main.VaccinationManagement(
        SimpleNamespace(current_user={"username": "doctor", "role": "doctor"})
    )
    widget.patient.setCurrentIndex(widget.patient.findData("PED-VAX-0001"))
    widget.generate_chart(False)
    widget.generate_chart(False)

    con = database.connect(db_path)
    generated = con.execute(
        "SELECT vaccine_name,proposed_due_date,proposed_due_end_date,status FROM patient_vaccinations "
        "WHERE patient_id='PED-VAX-0001' ORDER BY vaccine_name"
    ).fetchall()
    assert len(generated) == 4
    test_vaccine = next(row for row in generated if row["vaccine_name"] == "Test Vaccine")
    assert test_vaccine["proposed_due_date"] == dob.isoformat()
    assert test_vaccine["status"] == "Overdue"
    assert next(row for row in generated if row["vaccine_name"] == "Legacy Vaccine")["status"] == "Completed"
    window_vaccine = next(row for row in generated if row["vaccine_name"] == "Window Vaccine")
    assert window_vaccine["proposed_due_date"] == recommended_vaccine_date(dob, 6, "Months").isoformat()
    assert window_vaccine["proposed_due_end_date"] == recommended_vaccine_date(dob, 9, "Months").isoformat()
    con.close()

    widget.refresh_due("")
    assert widget.due_table.rowCount() == 3
    assert widget.due_table.item(0, 1).text() == "Overdue"
    widget.patient.setCurrentIndex(widget.patient.findData("PED-VAX-0004"))
    assert widget.records.item(0, 8).text() == "Past"
    assert all(widget.due_table.item(row, 2).text() != "PED-VAX-0004"
               for row in range(widget.due_table.rowCount()))
    widget.patient.setCurrentIndex(widget.patient.findData("PED-VAX-0001"))
    queued_recipients=[]
    monkeypatch.setattr(
        clinic_main.DueReminderQueueDialog,
        "exec",
        lambda dialog: queued_recipients.extend(dialog.recipients) or 0,
    )
    widget.due_table.selectAll()
    widget.queue_due_messages()
    assert len(queued_recipients)==2
    rishab_recipient=next(item for item in queued_recipients if item["patient_id"]=="PED-VAX-0001")
    assert len(rishab_recipient["vaccines"])==2
    custom_message=clinic_main.due_reminder_message(
        "Dear {Guardian Name}: {Patient Name} has {Vaccine Details}. Contact {Patient ID}.",
        rishab_recipient,
    )
    assert "Dear Parent" in custom_message
    assert "Rishab" in custom_message
    assert "Test Vaccine (Dose 1)" in custom_message
    assert "PED-VAX-0001" in custom_message
    rishab_due_row=next(
        row for row in range(widget.due_table.rowCount())
        if widget.due_table.item(row,2).text()=="PED-VAX-0001"
    )
    widget.due_table.selectRow(rishab_due_row)
    widget.send_due_whatsapp()
    widget.send_due_whatsapp()
    con = database.connect(db_path)
    opened = con.execute(
        "SELECT status,category FROM communication_history WHERE patient_id='PED-VAX-0001'"
    ).fetchone()
    assert con.execute(
        "SELECT COUNT(*) FROM communication_history WHERE patient_id='PED-VAX-0001'"
    ).fetchone()[0] == 1
    con.close()
    assert tuple(opened) == ("Opened in WhatsApp", "Vaccination Reminder")
    con = database.connect(db_path)
    assert "was due by" in con.execute(
        "SELECT content FROM communication_history WHERE patient_id='PED-VAX-0001' AND status='Opened in WhatsApp'"
    ).fetchone()[0]
    con.close()
    assert widget.open_due_reminder_message(rishab_recipient,custom_message)
    con = database.connect(db_path)
    assert con.execute(
        "SELECT COUNT(*) FROM communication_history WHERE patient_id='PED-VAX-0001'"
    ).fetchone()[0] == 2
    assert con.execute(
        "SELECT content FROM communication_history WHERE patient_id='PED-VAX-0001' "
        "AND content=?",
        (custom_message,),
    ).fetchone()[0] == custom_message
    con.close()
    widget.copy_due_number()
    con = database.connect(db_path)
    assert con.execute(
        "SELECT status FROM communication_history WHERE patient_id='PED-VAX-0001' ORDER BY log_id DESC"
    ).fetchone()[0] == "Number copied for call"
    con.execute("UPDATE communication_preferences SET vaccination_reminders=0 WHERE patient_id='PED-VAX-0001'")
    con.close()
    widget.send_due_whatsapp()
    con = database.connect(db_path)
    assert con.execute(
        "SELECT COUNT(*) FROM communication_history WHERE patient_id='PED-VAX-0001'"
    ).fetchone()[0] == 3
    con.close()

    widget.refresh_patients()
    widget.patient.setCurrentIndex(widget.patient.findData("PED-VAX-0002"))
    widget.generate_chart(True)
    con = database.connect(db_path)
    fresh_entries = con.execute(
        "SELECT proposed_due_date FROM patient_vaccinations WHERE patient_id='PED-VAX-0002'"
    ).fetchall()
    assert len(fresh_entries) == 4
    assert all(row["proposed_due_date"] is None for row in fresh_entries)
    con.close()

    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    widget.master.selectRow(0)
    widget.deactivate_vaccine()
    con = database.connect(db_path)
    assert con.execute("SELECT COUNT(*) FROM patient_vaccinations WHERE patient_id='PED-VAX-0001'").fetchone()[0] == 4
    assert con.execute("SELECT COUNT(*) FROM vaccine_master WHERE active_status=0").fetchone()[0] == 1
    con.close()
    widget.close()
    app.processEvents()


def test_vaccination_chart_pdf_can_be_generated(tmp_path):
    from print_service import save_vaccination_chart

    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute("DELETE FROM vaccine_master")
    con.execute(
        "INSERT INTO patients(patient_id,full_name,date_of_birth,registration_date) "
        "VALUES('PED-VAX-0002','Asha','2024-01-31','2026-01-01')"
    )
    con.execute(
        "INSERT INTO vaccine_master(vaccine_name,recommended_age,recommended_age_max,age_unit,dose_number) "
        "VALUES('Configured Vaccine',1,3,'Months',1)"
    )
    vaccine_id = con.execute(
        "SELECT vaccine_id FROM vaccine_master WHERE vaccine_name='Configured Vaccine'"
    ).fetchone()[0]
    con.execute(
        "INSERT INTO patient_vaccinations(patient_id,vaccine_id,vaccine_name,dose_number,proposed_due_date,proposed_due_end_date,status,updated_at) "
        "VALUES('PED-VAX-0002',?,'Configured Vaccine',1,'2024-02-29','2024-04-30','Overdue','2026-01-01')",
        (vaccine_id,),
    )
    con.commit()
    con.close()

    patient_pdf = tmp_path / "patient-chart.pdf"
    blank_pdf = tmp_path / "blank-chart.pdf"
    assert save_vaccination_chart("PED-VAX-0002", patient_pdf, db_path) == str(patient_pdf)
    assert save_vaccination_chart(None, blank_pdf, db_path) == str(blank_pdf)
    assert patient_pdf.read_bytes().startswith(b"%PDF")
    assert blank_pdf.read_bytes().startswith(b"%PDF")


def test_blank_vaccination_schedule_fits_on_one_page(tmp_path):
    from PySide6.QtPdf import QPdfDocument
    from PySide6.QtWidgets import QApplication
    from print_service import save_vaccination_chart

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.close()
    blank_pdf = tmp_path / "blank-schedule.pdf"

    save_vaccination_chart(None, blank_pdf, db_path)
    document = QPdfDocument()
    document.load(str(blank_pdf))

    assert document.pageCount() == 1
    printed_text = document.getAllText(0).text()
    assert "Age Vaccine Dose no. Due on Given no. Batch no." in printed_text
    assert printed_text.index("6 months") < printed_text.index("7 months")
    assert printed_text.index("7 months") < printed_text.index("6-9 months")
    document.close()


def test_database_initializes_and_authenticates(tmp_path):
    db = tmp_path / "test.db"
    con = init_db(db)
    assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 2
    assert con.execute("SELECT COUNT(*) FROM medicines").fetchone()[0] == 0
    assert con.execute(
        "SELECT value FROM settings WHERE key='followup_window_days'"
    ).fetchone()[0] == "5"
    con.close()


def test_consultation_billing_uses_configured_followup_window(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute(
        "INSERT INTO patients(patient_id,full_name,registration_date) "
        "VALUES('PED-FEE-0001','Asha','2026-01-01T09:00:00')"
    )
    con.executemany(
        "INSERT INTO visits(visit_id,patient_id,visit_date,visit_type,payment_status) "
        "VALUES(?,?,?,?,?)",
        [
            ("VIS-FEE-0001", "PED-FEE-0001", "2026-01-01T09:00:00", "New Consultation", "Paid"),
            ("VIS-FEE-0002", "PED-FEE-0001", "2026-01-06T09:00:00", "Follow-up", "Not Paid"),
            ("VIS-FEE-0003", "PED-FEE-0001", "2026-01-07T09:00:00", "New Consultation", "Not Paid"),
        ],
    )
    con.execute(
        "INSERT INTO consultation_bills(bill_number,patient_id,visit_id,bill_date,fee_cents,"
        "discount_cents,total_cents,payment_mode,payment_status) "
        "VALUES('CON-FEE-0001','PED-FEE-0001','VIS-FEE-0001','2026-01-01T09:05:00',"
        "50000,0,50000,'Cash','PAID')"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))

    widget = clinic_main.ConsultationBilling(
        SimpleNamespace(current_user={"username": "admin"})
    )
    # Old unbilled visits are not reused; billing defaults to a new visit today.
    assert widget.visit.currentData() == clinic_main.NEW_VISIT
    widget.visit.setCurrentIndex(widget.visit.findData("VIS-FEE-0003"))
    assert widget.kind.currentText() == "New Consultation"
    assert widget.fee.value() == 500

    widget.visit.setCurrentIndex(widget.visit.findData("VIS-FEE-0002"))
    assert widget.kind.currentText() == "Follow-up"
    assert widget.fee.value() == 400

    con = database.connect(db_path)
    con.execute(
        "UPDATE settings SET value='4' WHERE key='followup_window_days'"
    )
    con.commit()
    con.close()
    widget.refresh_consultation_type()
    assert widget.kind.currentText() == "New Consultation"
    assert widget.fee.value() == 500
    widget.close()
    app.processEvents()


def test_settings_page_persists_followup_window(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(clinic_main.QMessageBox, "information", lambda *args: None)
    settings = clinic_main.SettingsPage(
        SimpleNamespace(current_user={"username": "admin", "role": "admin"})
    )
    assert settings.fields["followup_window_days"].value() == 5
    settings.fields["followup_window_days"].setValue(3)

    settings.save()

    con = database.connect(db_path)
    assert con.execute(
        "SELECT value FROM settings WHERE key='followup_window_days'"
    ).fetchone()[0] == "3"
    con.close()
    settings.close()
    app.processEvents()


def test_patient_lists_refresh_when_opening_dependent_screens(tmp_path, monkeypatch):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    user = con.execute("SELECT * FROM users WHERE username='admin'").fetchone()
    con.close()

    window = clinic_main.ClinicMainWindow(user)
    con = database.connect(db_path)
    con.execute(
        "INSERT INTO patients(patient_id,title,full_name,gender,date_of_birth,registration_date) "
        "VALUES('PED-000001','Master','Rishab','Male','2019-08-10','2026-11-25T10:00:00')"
    )
    con.execute(
        "INSERT INTO communication_preferences(patient_id) VALUES('PED-000001')"
    )
    con.execute(
        "INSERT INTO visits(visit_id,patient_id,visit_date,visit_type) "
        "VALUES('VIS-000001','PED-000001','2026-11-25T10:00:00','New Consultation')"
    )
    con.commit()
    con.close()

    window.navigate("Patient Records")
    assert window.pages["Patient Records"].patients.rowCount() == 1
    window.navigate("Consultation Billing")
    assert window.pages["Consultation Billing"].patient.currentData() == "PED-000001"
    assert window.pages["Consultation Billing"].visit.currentData() == clinic_main.NEW_VISIT
    assert window.pages["Consultation Billing"].visit.findData("VIS-000001") > 0
    window.navigate("Pharmacy Billing")
    assert window.pages["Pharmacy Billing"].patient.currentData() == "PED-000001"
    assert window.pages["Pharmacy Billing"].visit.currentData() == "VIS-000001"
    window.navigate("Vaccination Management")
    assert window.pages["Vaccination Management"].patient.findData("PED-000001") > 0
    window.navigate("Communications")
    assert window.pages["Communications"].patient.currentData() == "PED-000001"

    con = database.connect(db_path)
    con.execute("UPDATE patients SET date_of_birth=? WHERE patient_id='PED-000001'",
                (date.today().replace(year=date.today().year - 1).isoformat(),))
    con.commit()
    con.close()
    window.navigate("Dashboard")
    dashboard = window.pages["Dashboard"]
    assert dashboard.birthdays.rowCount() == 1
    assert dashboard.birthdays.item(0, 1).text() == "Rishab"
    dashboard.prepare_birthday()
    communications = window.pages["Communications"]
    assert window.stack.currentWidget() is communications
    assert communications.category.currentText() == "Birthday Wishes"
    assert "Rishab" in communications.message.toPlainText()
    communications.show_vaccine_reminders()
    assert window.stack.currentWidget() is window.pages["Vaccination Management"]
    assert window.pages["Vaccination Management"].tabs.currentIndex() == 2
    window.navigate("Dashboard")
    assert dashboard.birthdays.rowCount() == 1

    window.close()
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_communication_draft_changes_with_recipient_and_category(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    for pid, name, guardian in [("PED-000001", "Alice", "Anu"), ("PED-000002", "Bala", "Banu")]:
        con.execute("INSERT INTO patients(patient_id,full_name,guardian_name,registration_date) VALUES(?,?,?,?)",
                    (pid, name, guardian, date.today().isoformat()))
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    page = clinic_main.Communications(SimpleNamespace(current_user={"username": "admin"}))
    page.category.setCurrentText("Birthday Wishes")
    assert "Alice" in page.message.toPlainText()
    page.patient.setCurrentIndex(1)
    assert "Bala" in page.message.toPlainText()
    assert "Alice" not in page.message.toPlainText()
    page.category.setCurrentText("Children's Day Wishes")
    assert "birthday" not in page.message.toPlainText().lower()
    assert "Bala" in page.message.toPlainText()
    page.close()
    app.processEvents()


def test_receipt_whatsapp_checks_consent_and_logs_opened_status(tmp_path, monkeypatch):
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute("UPDATE settings SET value='https://instagram.com/clinic' WHERE key='instagram_url'")
    con.execute(
        "INSERT INTO patients(patient_id,title,full_name,gender,mobile_number,registration_date) "
        "VALUES('PED-000001','Master','Rishab','Male','+918125775323','2026-11-25T10:00:00')"
    )
    con.execute(
        "INSERT INTO communication_preferences(patient_id,whatsapp_receipts) VALUES('PED-000001',1)"
    )
    con.execute(
        "INSERT INTO consultation_bills(bill_number,patient_id,bill_date,fee_cents,discount_cents,total_cents,payment_mode,payment_status) "
        "VALUES('CON-000001','PED-000001','2026-11-25T10:00:00',50000,0,50000,'UPI','PAID')"
    )
    con.commit()
    con.close()

    monkeypatch.setattr(clinic_main, "DB_PATH", db_path)
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    receipt_path = tmp_path / "CON-000001.pdf"
    monkeypatch.setattr(clinic_main, "receipt_file", lambda bill_number, kind: receipt_path)
    monkeypatch.setattr(
        clinic_main,"launch_whatsapp_message",
        lambda phone,message:(True,"WhatsApp Desktop",""),
    )
    revealed_receipts = []
    monkeypatch.setattr(
        clinic_main,
        "reveal_receipt_in_file_manager",
        lambda path: revealed_receipts.append(path),
    )
    information_messages = []
    warning_messages = []
    monkeypatch.setattr(
        clinic_main.QMessageBox,
        "information",
        lambda *args: information_messages.append(args),
    )
    monkeypatch.setattr(
        clinic_main.QMessageBox,
        "warning",
        lambda *args: warning_messages.append(args),
    )
    app_user = SimpleNamespace(current_user={"username": "admin"})

    clinic_main.send_receipt_via_whatsapp(None, app_user, "CON-000001", "consultation")

    con = database.connect(db_path)
    message = con.execute("SELECT status,content FROM communication_history").fetchone()
    con.close()
    assert message["status"] == "Opened in WhatsApp"
    assert "requested receipt attached" in message["content"]
    assert clinic_main.INSTAGRAM_INVITATION in message["content"]
    assert message["content"].count("https://instagram.com/clinic") == 1
    assert revealed_receipts == [receipt_path]
    assert "Drag the PDF into the chat" in information_messages[0][2]

    def fail_to_reveal(_path):
        raise OSError("File Explorer unavailable")

    monkeypatch.setattr(clinic_main, "reveal_receipt_in_file_manager", fail_to_reveal)
    clinic_main.send_receipt_via_whatsapp(None, app_user, "CON-000001", "consultation")
    assert "File Explorer unavailable" in warning_messages[0][2]


def test_reveal_receipt_in_file_manager_selects_pdf_on_windows(tmp_path, monkeypatch):
    explorer_calls = []
    monkeypatch.setattr(clinic_main.sys, "platform", "win32")
    monkeypatch.setattr(
        clinic_main.subprocess,
        "Popen",
        lambda args: explorer_calls.append(args),
    )
    pdf_path = tmp_path / "receipt copy.pdf"

    clinic_main.reveal_receipt_in_file_manager(pdf_path)

    assert explorer_calls == [["explorer.exe", f"/select,{pdf_path}"]]


def test_remembered_credentials_are_windows_user_protected(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows DPAPI is required for this test.")
    from secure_auth import (
        clear_remembered_credentials,
        load_remembered_credentials,
        save_remembered_credentials,
    )

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    save_remembered_credentials("reception", "a-private-password")
    saved_file = tmp_path / "BabiesAndChildrensClinic" / "remembered-login.bin"
    encrypted = saved_file.read_bytes()

    assert b"reception" not in encrypted
    assert b"a-private-password" not in encrypted
    assert load_remembered_credentials() == ("reception", "a-private-password")

    clear_remembered_credentials()
    assert not saved_file.exists()


def test_case_paper_action_sends_pdf_to_default_printer(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute(
        "INSERT INTO patients(patient_id,full_name,registration_date) "
        "VALUES('PED-000001','Rishab','2026-11-25T10:00:00')"
    )
    con.execute(
        "INSERT INTO visits(visit_id,patient_id,visit_date,visit_type) "
        "VALUES('VIS-000001','PED-000001','2026-11-25T10:00:00','New Consultation')"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(clinic_main.tempfile, "gettempdir", lambda: str(tmp_path))
    printed = []
    monkeypatch.setattr(clinic_main, "save_case_paper", lambda patient, visit, path: printed.append(("pdf", path)))
    monkeypatch.setattr(clinic_main, "print_pdf", lambda path: printed.append(("direct", path)))
    monkeypatch.setattr(clinic_main, "preview_pdf", lambda path, parent=None: printed.append(("print", path)))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *args: (_ for _ in ()).throw(AssertionError("Should not prompt to save a PDF")),
    )

    records = clinic_main.PatientRecords(SimpleNamespace(navigate=lambda page: None))
    records.patients.selectRow(0)
    records.visits.selectRow(0)
    records.print_case()

    assert printed[0][0] == "pdf"
    assert printed[1] == ("print", printed[0][1])
    assert Path(printed[1][1]).name == "Case_VIS-000001.pdf"
    assert Path(printed[1][1]).parent.name == "CasePapers"
    app.processEvents()


def test_pharmacy_stock_is_deducted_on_finalize_not_on_print(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute(
        "INSERT INTO patients(patient_id,full_name,registration_date) "
        "VALUES('PED-000001','Rishab','2026-11-25T10:00:00')"
    )
    con.execute(
        "INSERT INTO visits(visit_id,patient_id,visit_date,visit_type) "
        "VALUES('VIS-000001','PED-000001','2026-11-25T10:00:00','New Consultation')"
    )
    con.execute(
        "INSERT INTO medicines(medicine_name,selling_price_cents,available_quantity,active_status,created_at,updated_at) "
        "VALUES('Calpol 250 Syrup 60 mL',9500,20,1,'2026-11-25','2026-11-25')"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: None)
    monkeypatch.setattr(clinic_main, "show_pharmacy_receipt_options", lambda *args: None)
    user = {"username": "admin"}
    billing = clinic_main.PharmacyBilling(SimpleNamespace(current_user=user))
    con = database.connect(db_path)
    medicine = con.execute(
        "SELECT medicine_id,available_quantity FROM medicines WHERE medicine_name='Calpol 250 Syrup 60 mL'"
    ).fetchone()
    con.close()
    billing.medicines.selectRow(0)
    medicine_row = next(
        row for row in range(billing.medicines.rowCount())
        if billing.medicines.item(row, 0).text() == "Calpol 250 Syrup 60 mL"
    )
    billing.medicines.selectRow(medicine_row)
    billing.add_line()

    con = database.connect(db_path)
    assert con.execute(
        "SELECT available_quantity FROM medicines WHERE medicine_id=?",
        (medicine["medicine_id"],),
    ).fetchone()[0] == medicine["available_quantity"]
    con.close()

    billing.finalize()

    con = database.connect(db_path)
    quantity_after_finalize = con.execute(
        "SELECT available_quantity FROM medicines WHERE medicine_id=?",
        (medicine["medicine_id"],),
    ).fetchone()[0]
    bill_count_after_finalize = con.execute("SELECT COUNT(*) FROM pharmacy_bills").fetchone()[0]
    con.close()
    assert quantity_after_finalize == medicine["available_quantity"] - 1
    assert bill_count_after_finalize == 1

    monkeypatch.setattr(clinic_main, "print_receipt", lambda *args: None)
    billing.print_current_receipt()
    reprinted = []
    monkeypatch.setattr(clinic_main, "print_receipt", lambda parent, bill, kind: reprinted.append((bill, kind)))
    reopened_billing = clinic_main.PharmacyBilling(SimpleNamespace(current_user=user))
    assert reopened_billing.history.rowCount() == 1
    reopened_billing.history_search.setText("PHM-000001")
    assert reopened_billing.history.rowCount() == 1
    reopened_billing.history.selectRow(0)
    reopened_billing.last_bill = None
    reopened_billing.print_current_receipt()
    assert reprinted == [("PHM-000001", "pharmacy")]

    con = database.connect(db_path)
    assert con.execute(
        "SELECT available_quantity FROM medicines WHERE medicine_id=?",
        (medicine["medicine_id"],),
    ).fetchone()[0] == quantity_after_finalize
    assert con.execute("SELECT COUNT(*) FROM pharmacy_bills").fetchone()[0] == 1
    con.close()
    app.processEvents()


def test_pdf_renderer_creates_printable_preview_output(tmp_path):
    from reportlab.pdfgen import canvas
    from PySide6.QtPdf import QPdfDocument
    from PySide6.QtPrintSupport import QPrinter
    from PySide6.QtWidgets import QApplication
    from print_service import render_pdf_to_printer

    app = QApplication.instance() or QApplication([])
    source = tmp_path / "receipt.pdf"
    output = tmp_path / "printer-output.pdf"
    pdf = canvas.Canvas(str(source))
    pdf.drawString(40, 750, "Receipt preview")
    pdf.save()

    document = QPdfDocument()
    assert document.load(str(source)) == QPdfDocument.Error.None_
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setResolution(150)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(output))
    render_pdf_to_printer(document, printer)

    assert output.read_bytes().startswith(b"%PDF-")
    app.processEvents()


def test_receipt_preview_dialog_renders_pdf_before_print(tmp_path, monkeypatch):
    from reportlab.pdfgen import canvas
    from PySide6.QtPrintSupport import QPrintPreviewDialog
    from PySide6.QtWidgets import QApplication
    from print_service import preview_pdf

    app = QApplication.instance() or QApplication([])
    source = tmp_path / "receipt-preview.pdf"
    pdf = canvas.Canvas(str(source))
    pdf.drawString(40, 750, "Receipt preview")
    pdf.save()

    def render_preview(dialog):
        dialog.paintRequested.emit(dialog.printer())
        return 0

    monkeypatch.setattr(QPrintPreviewDialog, "exec", render_preview)
    preview_pdf(source)
    app.processEvents()


def test_patient_records_edit_action_preserves_id_and_saves_details(tmp_path, monkeypatch):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    con.execute(
        "INSERT INTO patients(patient_id,title,full_name,gender,date_of_birth,manual_age,guardian_name,"
        "mobile_number,alternate_mobile,address,allergies,registration_date) "
        "VALUES('PED-000001','Master','Rishab','Male','2019-08-10','7 Years','Rajendra',"
        "'+91916942500',NULL,'Old address','None','2026-01-01T10:00:00')"
    )
    con.execute(
        "INSERT INTO communication_preferences(patient_id,whatsapp_receipts,vaccination_reminders) "
        "VALUES('PED-000001',1,1)"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)

    def accept_with_edits(dialog):
        dialog.name.setText("Rishab Updated")
        dialog.guardian.setText("New Guardian")
        dialog.mobile.setText("8125775323")
        dialog.address.setPlainText("New address")
        dialog.allergies.setPlainText("Peanuts")
        dialog.consents["vaccination_reminders"].setChecked(False)
        return 1

    monkeypatch.setattr(clinic_main.PatientEditDialog, "exec", accept_with_edits)
    records = clinic_main.PatientRecords(SimpleNamespace(
        current_user={"username": "admin"},
        navigate=lambda page: None,
    ))
    records.patients.selectRow(0)
    records.edit_patient()

    con = database.connect(db_path)
    patient = con.execute("SELECT * FROM patients").fetchone()
    consent = con.execute("SELECT * FROM communication_preferences").fetchone()
    audit_entry = con.execute(
        "SELECT action FROM audit_logs ORDER BY log_id DESC LIMIT 1"
    ).fetchone()
    con.close()
    assert patient["patient_id"] == "PED-000001"
    assert patient["full_name"] == "Rishab Updated"
    assert patient["guardian_name"] == "New Guardian"
    assert patient["mobile_number"] == "+918125775323"
    assert patient["address"] == "New address"
    assert patient["allergies"] == "Peanuts"
    assert consent["vaccination_reminders"] == 0
    assert audit_entry["action"] == "Patient details updated"
    assert records.patients.item(records.patients.currentRow(), 1).text() == "Rishab Updated"
    records.close()
    records.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_upcoming_birthday_dates_respect_range_and_leap_day():
    assert clinic_main.next_birthday_on_or_after(
        "2016-11-26", date(2026, 11, 26)
    ) == date(2026, 11, 26)
    assert clinic_main.next_birthday_on_or_after(
        "2016-11-25", date(2026, 11, 26)
    ) == date(2027, 11, 25)
    assert clinic_main.next_birthday_on_or_after(
        "2016-02-29", date(2025, 2, 27)
    ) == date(2025, 2, 28)
    assert clinic_main.next_birthday_on_or_after(
        "invalid", date(2026, 11, 26)
    ) is None


def test_greeting_personalization_and_festival_substitution():
    recipient = {
        "patient_id": "PED-GREET-0001",
        "patient_name": "Riya",
        "patient_title": "",
        "guardian_name": "Riya's Parent",
        "instagram_links": True,
    }
    festival = clinic_main.render_greeting_message(
        clinic_main.GREETING_TEMPLATES["Festival Greetings"],
        recipient,
        "https://instagram.com/clinic",
        "Diwali",
    )
    assert "Dear Riya's Parent" in festival
    assert "this Diwali" in festival
    assert clinic_main.INSTAGRAM_INVITATION in festival
    assert festival.count("https://instagram.com/clinic") == 1

    recipient["instagram_links"] = False
    birthday = clinic_main.render_greeting_message(
        clinic_main.GREETING_TEMPLATES["Birthday Wishes"],
        recipient,
        "https://instagram.com/clinic",
    )
    assert "Wishing Riya a very happy birthday" in birthday
    assert "https://instagram.com/clinic" in birthday


def test_instagram_footer_in_general_messages_and_reminders(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    url = "https://instagram.com/clinic"
    con.execute("UPDATE settings SET value=? WHERE key='instagram_url'", (url,))
    con.execute("INSERT INTO patients(patient_id,full_name,mobile_number,registration_date) VALUES('PED-000001','Riya','+918125775323','2026-11-26')")
    con.commit()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))
    monkeypatch.setattr(clinic_main.QMessageBox, "information", lambda *args: None)
    opened = []
    monkeypatch.setattr(clinic_main, "launch_whatsapp_message", lambda phone, message: (opened.append(message) or True, "WhatsApp Desktop", ""))
    page = clinic_main.Communications(SimpleNamespace(current_user={"username": "admin"}))
    assert url in page.message.toPlainText()
    page.message.setPlainText("Custom message")
    page.open_whatsapp()
    assert opened[0].count(url) == 1
    assert clinic_main.INSTAGRAM_INVITATION in opened[0]
    con = database.connect(db_path)
    assert con.execute("SELECT content FROM communication_history").fetchone()[0] == opened[0]
    con.close()
    recipient = dict(patient_name="Riya", patient_title="", patient_id="PED-000001", guardian_name="Parent", vaccines=[])
    reminder = clinic_main.due_reminder_message("Reminder for {Patient Name}", recipient)
    assert url in reminder
    assert clinic_main.with_instagram_invitation(reminder) == reminder
    assert clinic_main.with_instagram_invitation("Message", "") == "Message"
    page.close()
    app.processEvents()


def test_whatsapp_launch_uses_desktop_protocol_with_web_fallback(monkeypatch):
    desktop_urls = []
    web_urls = []
    monkeypatch.setattr(clinic_main.sys, "platform", "win32")
    monkeypatch.setattr(
        clinic_main.os,"startfile",
        lambda url: desktop_urls.append(url),
        raising=False,
    )
    monkeypatch.setattr(
        clinic_main.webbrowser,"open",
        lambda url: web_urls.append(url) or True,
    )

    opened, mode, error = clinic_main.launch_whatsapp_message("919123456789", "Hello Riya")
    assert (opened,mode,error)==(True,"WhatsApp Desktop","")
    assert desktop_urls == [
        "whatsapp://send?phone=919123456789&text=Hello%20Riya"
    ]
    assert web_urls == []

    def desktop_unavailable(_url):
        raise OSError("WhatsApp Desktop is unavailable")

    monkeypatch.setattr(clinic_main.os,"startfile",desktop_unavailable,raising=False)
    opened, mode, error = clinic_main.launch_whatsapp_message("919123456789", "Hello Riya")
    assert (opened,mode,error)==(True,"WhatsApp Web","")
    assert web_urls == [
        "https://wa.me/919123456789?text=Hello%20Riya"
    ]


def test_grouped_navigation_routes_pages_to_tabs(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "clinic.db"
    con = init_db(db_path)
    admin = con.execute("SELECT * FROM users WHERE username='admin'").fetchone()
    reception = con.execute("SELECT * FROM users WHERE username='reception'").fetchone()
    con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db_path))

    window = clinic_main.ClinicMainWindow(admin)
    assert list(window.nav) == [
        "Dashboard", "Patients", "Billing & Pharmacy", "Vaccination Management",
        "Communications", "Reports", "Settings",
    ]
    for label, item in [
        ("Patient Registration", "Patients"), ("Patient Records", "Patients"),
        ("Consultation Billing", "Billing & Pharmacy"), ("Pharmacy Billing", "Billing & Pharmacy"),
        ("Medicine Inventory", "Billing & Pharmacy"), ("Backup and Restore", "Settings"),
    ]:
        window.navigate(label)
        section = window.sections[item]
        assert window.stack.currentWidget() is section
        assert section.currentWidget() is window.pages[label]
        assert window.nav[item].property("active") == "true"
    window.close()

    staff = clinic_main.ClinicMainWindow(reception)
    assert "Settings" not in staff.pages
    assert "Backup and Restore" in staff.nav["Settings"].text()
    staff.navigate("Backup and Restore")
    assert staff.sections["Settings"].currentWidget() is staff.pages["Backup and Restore"]
    staff.close(); app.processEvents()


def test_bulk_queue_marks_sent_and_opens_next_patient(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "clinic.db"
    init_db(db).close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db))
    monkeypatch.setattr(clinic_main.QMessageBox, "information", lambda *args: None)
    parent = QWidget()
    parent.main = SimpleNamespace(current_user={"username": "reception"})
    category = "Clinic Announcement"
    recipients = [
        dict(patient_id=f"PED-00000{i}", patient_name=f"Child {i}", patient_title="", guardian_name="Parent")
        for i in (1, 2, 3)
    ]
    opened_for = []

    def opened(recipient, category, message):
        opened_for.append(recipient["patient_id"])
        con = database.connect(db)
        con.execute(
            "INSERT INTO communication_history(patient_id,category,content,status) VALUES(?,?,?,'Opened in WhatsApp')",
            (recipient["patient_id"], category, message),
        )
        con.commit(); con.close()
        return True

    queue = clinic_main.GreetingQueueDialog(
        category, recipients, "", opened, template="Dear {Guardian Name}, clinic closed on Friday.", parent=parent,
    )
    assert not queue.sent_next_button.isEnabled()
    queue.open_current()
    queue.sent_and_next()
    assert opened_for == ["PED-000001", "PED-000002"]
    assert queue.current_index == 1
    queue.skip_recipient()
    assert queue.current_index == 2 and not queue.sent_next_button.isEnabled()
    con = database.connect(db)
    statuses = dict(con.execute("SELECT patient_id,status FROM communication_history").fetchall())
    con.close()
    assert statuses == {"PED-000001": "Sent", "PED-000002": "Opened in WhatsApp"}
    assert queue.sent_count == 1
    queue.close(); parent.close(); app.processEvents()


def test_bulk_selection_preselects_all_eligible_patients(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "clinic.db"
    con = init_db(db)
    con.executemany(
        "INSERT INTO patients(patient_id,full_name,mobile_number,active,registration_date) VALUES(?,?,?,?,?)",
        [("PED-1", "Asha", "9876543210", 1, "2026-01-01"), ("PED-2", "Ravi", "9876543211", 1, "2026-01-01"),
         ("PED-3", "No Mobile", "", 1, "2026-01-01"), ("PED-4", "Opted Out", "9876543212", 1, "2026-01-01")],
    )
    con.executemany(
        "INSERT INTO communication_preferences(patient_id,announcements) VALUES(?,?)",
        [("PED-1", 1), ("PED-2", 1), ("PED-3", 1), ("PED-4", 0)],
    )
    con.commit(); con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db))
    dialog = clinic_main.BulkGreetingSelectionDialog("Clinic Announcement")
    assert sorted(dialog.selected_patient_ids()) == ["PED-1", "PED-2"]
    assert dialog.summary.text().startswith("2 of 4 active registered patients")
    dialog.close(); app.processEvents()


def test_broadcast_contacts_export_splits_lists(tmp_path):
    contacts = [(f"PED-{i:06d}", f"Child {i}", "Parent, Name" if i == 0 else "-", f"+9198765{i:05d}") for i in range(5)]
    written = clinic_main.write_broadcast_contacts(tmp_path / "contacts.vcf", contacts, limit=2)
    assert [path.name for path in written] == ["contacts_list1.vcf", "contacts_list2.vcf", "contacts_list3.vcf"]
    first = written[0].read_text(encoding="utf-8")
    assert first.count("BEGIN:VCARD") == 2
    assert "FN:Parent\\, Name (Child 0) PED-000000" in first
    assert "TEL;TYPE=CELL:+919876500000" in first
    assert "FN:Parent (Child 1) PED-000001" in first
    single = clinic_main.write_broadcast_contacts(tmp_path / "one.vcf", contacts[:1])
    assert [path.name for path in single] == ["one.vcf"]


def test_consultation_bill_creates_or_reuses_todays_visit(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "clinic.db"
    con = init_db(db)
    con.execute("INSERT INTO patients(patient_id,full_name,registration_date) VALUES('PED-1','Asha','2026-01-01')")
    con.commit(); con.close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db))
    shown = []
    monkeypatch.setattr(clinic_main, "show_receipt_options", lambda parent, main, bill, kind: shown.append((bill, kind)))
    billing = clinic_main.ConsultationBilling(SimpleNamespace(current_user={"username": "reception"}))
    billing.set_patient("PED-1")
    assert billing.visit.currentData() == clinic_main.NEW_VISIT
    billing.save()
    con = database.connect(db)
    visit = con.execute("SELECT * FROM visits WHERE patient_id='PED-1'").fetchone()
    bill = con.execute("SELECT * FROM consultation_bills").fetchone()
    con.close()
    assert visit["visit_date"][:10] == date.today().isoformat()
    assert visit["payment_status"] == "Paid"
    assert bill["visit_id"] == visit["visit_id"]
    assert shown == [(bill["bill_number"], "consultation")]
    # A visit created today but not billed yet is reused instead of making another.
    con = database.connect(db)
    con.execute(
        "INSERT INTO visits(visit_id,patient_id,visit_date,visit_type,payment_status) "
        "VALUES('VIS-TODAY','PED-1',?, 'Follow-up','Not Paid')",
        (datetime.now().isoformat(timespec="seconds"),),
    )
    con.commit(); con.close()
    billing.refresh_visits()
    assert billing.visit.currentData() == "VIS-TODAY"
    billing.close(); app.processEvents()


def test_consent_panel_groups_control_individual_consents(tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "clinic.db"
    init_db(db).close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db))
    registration = clinic_main.PatientRegistration(SimpleNamespace(current_user={"username": "admin"}))
    updates, promotions = registration.consent_widget.consent_groups
    assert updates.checkState() == Qt.CheckState.Checked
    assert promotions.checkState() == Qt.CheckState.Unchecked
    updates.click()
    assert not any(box.isChecked() for box in [
        registration.whatsapp_receipts, registration.vaccination, registration.birthday,
        registration.festival, registration.announcements,
    ])
    promotions.click()
    assert registration.promotions.isChecked() and registration.instagram.isChecked()
    registration.birthday.setChecked(True)
    assert updates.checkState() == Qt.CheckState.PartiallyChecked
    updates.click()
    assert updates.checkState() == Qt.CheckState.Checked and registration.vaccination.isChecked()
    registration.close(); app.processEvents()


def test_registration_offers_to_bill_new_patient(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    db = tmp_path / "clinic.db"
    init_db(db).close()
    monkeypatch.setattr(clinic_main, "connect", lambda: database.connect(db))
    monkeypatch.setattr(clinic_main.QMessageBox, "information",
                        lambda *args: clinic_main.QMessageBox.StandardButton.Yes)
    opened = []
    main = SimpleNamespace(
        current_user={"username": "reception"},
        open_patient_billing=lambda label, patient_id, visit_id=None: opened.append((label, patient_id)),
    )
    registration = clinic_main.PatientRegistration(main)
    registration.name.setText("New Child")
    registration.mobile.setText("8125775323")
    registration.save()
    con = database.connect(db)
    patient_id = con.execute("SELECT patient_id FROM patients").fetchone()[0]
    con.close()
    assert opened == [("Consultation Billing", patient_id)]
    registration.close(); app.processEvents()


def test_daily_backup_is_verified_pruned_and_once_per_day(tmp_path, monkeypatch):
    import backup_service
    db = tmp_path / "clinic.db"
    con = init_db(db)
    con.execute("INSERT INTO patients(patient_id,full_name,registration_date) VALUES('PED-1','Asha','2026-01-01')")
    con.commit()  # keep this connection open: the backup must work while the app is using the database
    folder = tmp_path / "My Drive" / "DeepaClinic Backups"
    backup_service.set_backup_dir(folder, db)
    path, warning = backup_service.run_daily_backup(db, date(2026, 12, 16))
    assert warning == "" and path.parent == folder and path.name.startswith("ClinicBackup_")
    copy = sqlite3.connect(path)
    assert copy.execute("SELECT full_name FROM patients").fetchone()[0] == "Asha"
    copy.close()
    assert backup_service.run_daily_backup(db, date(2026, 12, 16)) == (None, "")
    assert backup_service.is_google_drive_path(folder)
    for index in range(35):
        (folder / f"ClinicBackup_old_{index:02d}.db").write_bytes(b"x")
    removed = backup_service.prune_backups(folder, keep=30)
    assert len(removed) == 6 and len(list(folder.glob("ClinicBackup_*.db"))) == 30
    con.close()


def test_backup_falls_back_to_local_folder_and_restore_is_safe(tmp_path, monkeypatch):
    import backup_service
    db = tmp_path / "clinic.db"
    con = init_db(db)
    con.execute("INSERT INTO patients(patient_id,full_name,registration_date) VALUES('PED-1','Asha','2026-01-01')")
    con.commit(); con.close()
    local = tmp_path / "Backups"
    monkeypatch.setattr(backup_service, "LOCAL_BACKUP_DIR", local)
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the folder should be")
    backup_service.set_backup_dir(blocked, db)
    path, warning = backup_service.make_backup(db)
    assert path.parent == local and "not available" in warning
    con = database.connect(db)
    con.execute("UPDATE patients SET full_name='Changed'")
    con.commit(); con.close()
    with pytest.raises(sqlite3.DatabaseError):
        bad = tmp_path / "bad.db"; bad.write_bytes(b"not a database")
        backup_service.restore_database(bad, db)
    safety = backup_service.restore_database(path, db)
    assert "pre_restore" in safety.name
    con = database.connect(db)
    assert con.execute("SELECT full_name FROM patients").fetchone()[0] == "Asha"
    con.close()
