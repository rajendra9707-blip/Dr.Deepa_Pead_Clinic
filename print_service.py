from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.pdfgen import canvas
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.colors import HexColor
from xml.sax.saxutils import escape
from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QPainter
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPrintSupport import QPrintPreviewDialog, QPrinter

from database import connect, DB_PATH
from services import (
    pediatric_age, money, format_vaccine_window, format_vaccine_age,
    vaccination_due_status,
)


# Brand palette, sampled from the clinic's poster artwork.
NAVY = HexColor("#273367")
MAGENTA = HexColor("#CF207D")
PURPLE = HexColor("#883A9F")
PURPLE_TEXT = HexColor("#7D4C8E")
LAVENDER = HexColor("#E6D3F3")
LAVENDER_SOFT = HexColor("#F7F0FC")
LAVENDER_LINE = HexColor("#DCC8EA")
PINK = HexColor("#FB8BB3")
MUTED = HexColor("#6B6584")

ASSET_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "assets"
LOGO_PATH = ASSET_DIR / "clinic_logo.png"

# Printed pages reserve this space for the branded header and footer.
HEADER_SPACE = 56*mm
FOOTER_BAND = 19*mm
TAGLINE_SPACE = 13*mm


def _register_fonts() -> tuple[str, str, str | None]:
    """Use Segoe UI (has the ₹ glyph) when available; fall back to Helvetica."""
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    regular, bold = fonts_dir / "segoeui.ttf", fonts_dir / "segoeuib.ttf"
    symbol = fonts_dir / "seguisym.ttf"
    try:
        if regular.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont("ClinicSans", str(regular)))
            pdfmetrics.registerFont(TTFont("ClinicSans-Bold", str(bold)))
            pdfmetrics.registerFontFamily(
                "ClinicSans", normal="ClinicSans", bold="ClinicSans-Bold",
                italic="ClinicSans", boldItalic="ClinicSans-Bold",
            )
            symbol_font = None
            if symbol.exists():
                pdfmetrics.registerFont(TTFont("ClinicSymbol", str(symbol)))
                symbol_font = "ClinicSymbol"
            return "ClinicSans", "ClinicSans-Bold", symbol_font
    except (OSError, TTFError):
        pass
    return "Helvetica", "Helvetica-Bold", None


FONT, FONT_BOLD, FONT_SYMBOL = _register_fonts()


def settings_dict(db_path=DB_PATH) -> dict[str, str]:
    con = connect(db_path)
    return {row["key"]: row["value"] for row in con.execute("SELECT key,value FROM settings")}


def _pill(c: canvas.Canvas, cx: float, y: float, text: str, size: float = 11.5,
          fill=PURPLE, text_color=colors.white, height: float = 9*mm) -> None:
    width = c.stringWidth(text, FONT_BOLD, size) + 14*mm
    c.setFillColor(fill)
    c.roundRect(cx - width/2, y, width, height, height/2, fill=1, stroke=0)
    c.setFillColor(text_color)
    c.setFont(FONT_BOLD, size)
    c.drawCentredString(cx, y + height/2 - size*0.34, text)


def header(c: canvas.Canvas, width: float, height: float, title: str, db_path=DB_PATH,
           settings: dict[str, str] | None = None) -> None:
    """Logo header on a soft lavender wave with a purple title pill.

    Everything is drawn above ``height - HEADER_SPACE``.
    """
    s = settings if settings is not None else settings_dict(db_path)
    c.saveState()
    c.setFillColor(LAVENDER_SOFT)
    wave = c.beginPath()
    wave.moveTo(0, height)
    wave.lineTo(width, height)
    wave.lineTo(width, height - 41*mm)
    wave.curveTo(width*0.72, height - 50*mm, width*0.30, height - 36*mm, 0, height - 44*mm)
    wave.close()
    c.drawPath(wave, fill=1, stroke=0)
    c.setStrokeColor(PINK)
    c.setLineWidth(0.8)
    accent = c.beginPath()
    accent.moveTo(width*0.55, height - 47.5*mm)
    accent.curveTo(width*0.75, height - 52*mm, width*0.88, height - 42*mm, width, height - 43*mm)
    c.drawPath(accent, fill=0, stroke=1)

    top = height - 7*mm
    if LOGO_PATH.exists():
        logo = ImageReader(str(LOGO_PATH))
        image_width, image_height = logo.getSize()
        logo_width = 80*mm
        logo_height = logo_width * image_height / image_width
        c.drawImage(logo, (width - logo_width)/2, top - logo_height, logo_width, logo_height, mask="auto")
        y = top - logo_height - 5*mm
    else:
        c.setFillColor(NAVY)
        c.setFont(FONT_BOLD, 11)
        c.drawCentredString(width/2, top - 6*mm, s.get("doctor_name", "Dr. Deepa").upper())
        c.setFillColor(MAGENTA)
        c.setFont(FONT_BOLD, 20)
        c.drawCentredString(width/2, top - 15*mm, s.get("clinic_name", "Babies and Children's Clinic").upper())
        y = top - 22*mm
    registration = (s.get("doctor_registration") or "").strip()
    credentials = "   |   ".join(part for part in [
        (s.get("doctor_name") or "").strip(),
        (s.get("doctor_qualifications") or "").strip(),
        f"Reg. No. {registration}" if registration else "",
    ] if part)
    if credentials:
        c.setFillColor(NAVY)
        c.setFont(FONT, 8.5)
        c.drawCentredString(width/2, y, credentials)
    _pill(c, width/2, height - 50*mm, title)
    c.restoreState()


def _draw_pin(c: canvas.Canvas, x: float, y: float, radius: float) -> None:
    """Location pin whose tip is at (x, y)."""
    c.setFillColor(colors.white)
    c.circle(x, y + 1.55*radius, radius, fill=1, stroke=0)
    tip = c.beginPath()
    tip.moveTo(x - 0.86*radius, y + 1.05*radius)
    tip.lineTo(x + 0.86*radius, y + 1.05*radius)
    tip.lineTo(x, y)
    tip.close()
    c.drawPath(tip, fill=1, stroke=0)
    c.setFillColor(PINK)
    c.circle(x, y + 1.55*radius, 0.42*radius, fill=1, stroke=0)


def footer(c: canvas.Canvas, width: float, settings: dict[str, str]) -> None:
    """Pink contact band (phone | address) along the bottom of the page."""
    c.saveState()
    c.setFillColor(PINK)
    c.roundRect(0, -10*mm, width, FOOTER_BAND + 10*mm, 9*mm, fill=1, stroke=0)
    mid = FOOTER_BAND / 2
    c.setFillColor(colors.white)
    c.circle(15*mm, mid, 5.6*mm, fill=1, stroke=0)
    if FONT_SYMBOL:
        c.setFillColor(PINK)
        c.setFont(FONT_SYMBOL, 15)
        c.drawCentredString(15*mm, mid - 5.2, "\u260E")
    phone = (settings.get("clinic_phone") or "").strip()
    c.setFillColor(colors.white)
    c.setFont(FONT_BOLD, 15)
    c.drawString(24*mm, mid - 5.2, phone)
    divider = max(24*mm + c.stringWidth(phone, FONT_BOLD, 15) + 7*mm, 78*mm)
    c.setStrokeColor(colors.white)
    c.setLineWidth(1.2)
    c.line(divider, mid - 5.5*mm, divider, mid + 5.5*mm)
    _draw_pin(c, divider + 8*mm, mid - 4*mm, 2.6*mm)
    address = ", ".join(
        part.strip().rstrip(",") for part in (settings.get("clinic_address") or "").splitlines() if part.strip()
    )
    text_x = divider + 14*mm
    size, leading = 8.5, 10.5
    lines = simpleSplit(address, FONT_BOLD, size, width - text_x - 8*mm)[:3]
    c.setFillColor(colors.white)
    c.setFont(FONT_BOLD, size)
    first = mid + (len(lines) - 1) * leading / 2 - size*0.34
    for index, line in enumerate(lines):
        c.drawString(text_x, first - index*leading, line)
    c.restoreState()


def tagline(c: canvas.Canvas, width: float, text: str) -> None:
    """Lavender message strip just above the footer."""
    c.saveState()
    y = FOOTER_BAND + 3*mm
    c.setFillColor(LAVENDER)
    c.roundRect(14*mm, y, width - 28*mm, 8.5*mm, 3*mm, fill=1, stroke=0)
    c.setFillColor(PURPLE_TEXT)
    c.setFont(FONT_BOLD, 10)
    c.drawCentredString(width/2, y + 8.5*mm/2 - 3.4, text)
    c.restoreState()


def _patient_name(p) -> str:
    return ((p["title"] + " ") if p["title"] else "") + p["full_name"]


def _patient_age(p) -> str:
    if p["date_of_birth"]:
        return pediatric_age(p["date_of_birth"])
    return p["manual_age"] or "-"


def _display_datetime(value: str | None) -> str:
    if not value:
        return "-"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if len(value) <= 10:
        return moment.strftime("%d %b %Y")
    return moment.strftime("%d %b %Y, %I:%M %p")


def _styles() -> dict[str, ParagraphStyle]:
    base = ParagraphStyle("ClinicBase", fontName=FONT, fontSize=9.5, leading=12.5, textColor=NAVY)
    return {
        "label": ParagraphStyle("ClinicLabel", parent=base, fontSize=7.5, leading=9.5, textColor=MUTED),
        "value": ParagraphStyle("ClinicValue", parent=base, fontName=FONT_BOLD),
        "body": base,
        "right": ParagraphStyle("ClinicRight", parent=base, alignment=TA_RIGHT),
        "head": ParagraphStyle("ClinicHead", parent=base, fontName=FONT_BOLD, textColor=colors.white),
        "head_right": ParagraphStyle("ClinicHeadRight", parent=base, fontName=FONT_BOLD,
                                     textColor=colors.white, alignment=TA_RIGHT),
        "section": ParagraphStyle("ClinicSection", parent=base, fontName=FONT_BOLD, fontSize=11,
                                  leading=14, textColor=MAGENTA, spaceAfter=2*mm),
        "total": ParagraphStyle("ClinicTotal", parent=base, fontName=FONT_BOLD, fontSize=12,
                                leading=15, textColor=colors.white),
        "total_right": ParagraphStyle("ClinicTotalRight", parent=base, fontName=FONT_BOLD, fontSize=12,
                                      leading=15, textColor=colors.white, alignment=TA_RIGHT),
        "center": ParagraphStyle("ClinicCenter", parent=base, alignment=TA_CENTER, textColor=MUTED,
                                 fontSize=8.5),
    }


def _field(label: str, value, st) -> list:
    return [Paragraph(escape(label), st["label"]),
            Paragraph(escape(str(value if value not in (None, "") else "-")), st["value"])]


def _bill_flowables(kind_label: str, b, p, line_items: list[tuple], st, show_subtotal: bool,
                    settings: dict[str, str]) -> list:
    """Story shared by consultation and pharmacy receipts.

    ``line_items`` rows are ``(description, qty, unit_price, amount)``; ``qty`` and
    ``unit_price`` may be ``None`` for a single-amount line.
    """
    usable = A4[0] - 28*mm
    story = []

    status = (b["payment_status"] or "-").upper()
    meta = Table([[
        _field("Bill No.", b["bill_number"], st),
        _field("Bill Date", _display_datetime(b["bill_date"]), st),
        _field("Payment", f"{b['payment_mode'] or '-'}  ·  {status}", st),
    ]], colWidths=[usable/3]*3)
    meta.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2*mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2*mm),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, LAVENDER_LINE),
    ]))
    story.extend([meta, Spacer(1, 5*mm)])

    story.append(Paragraph("Patient Details", st["section"]))
    patient_rows = [
        _field("Patient Name", _patient_name(p), st) + _field("Patient ID", p["patient_id"], st),
        _field("Age", _patient_age(p), st) + _field("Gender", p["gender"], st),
        _field("Parent / Guardian", p["guardian_name"], st) + _field("Mobile", p["mobile_number"], st),
        _field("Visit ID", b["visit_id"], st) + _field("Consulting Doctor", settings.get("doctor_name"), st),
    ]
    # Each row: label/value stacked in one cell for each of two columns.
    panel_data = [[[r[0], r[1]], [r[2], r[3]]] for r in patient_rows]
    panel = Table(panel_data, colWidths=[usable/2]*2)
    panel.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), LAVENDER_SOFT),
        ("ROUNDEDCORNERS", [4*mm, 4*mm, 4*mm, 4*mm]),
        ("BOX", (0, 0), (-1, -1), 0.6, LAVENDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5*mm),
        ("TOPPADDING", (0, 0), (-1, -1), 2.2*mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2*mm),
        ("TOPPADDING", (0, 0), (-1, 0), 4*mm),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 4*mm),
    ]))
    story.extend([panel, Spacer(1, 6*mm)])

    story.append(Paragraph(f"{kind_label} Details", st["section"]))
    itemised = any(qty is not None for _, qty, _, _ in line_items)
    heading = [Paragraph("Sl.", st["head"]), Paragraph("Description", st["head"])]
    if itemised:
        heading += [Paragraph("Qty", st["head_right"]), Paragraph("Unit Price", st["head_right"])]
    rows = [heading + [Paragraph("Amount", st["head_right"])]]
    for index, (description, qty, unit, amount) in enumerate(line_items, 1):
        row = [Paragraph(str(index), st["body"]), Paragraph(escape(description), st["body"])]
        if itemised:
            row += [
                Paragraph("" if qty is None else str(qty), st["right"]),
                Paragraph("" if unit is None else money(unit), st["right"]),
            ]
        rows.append(row + [Paragraph(money(amount), st["right"])])
    if itemised:
        widths = [12*mm, usable - 12*mm - 18*mm - 32*mm - 34*mm, 18*mm, 32*mm, 34*mm]
    else:
        widths = [12*mm, usable - 12*mm - 34*mm, 34*mm]
    items = Table(rows, colWidths=widths, repeatRows=1)
    item_style = [
        ("BACKGROUND", (0, 0), (-1, 0), PURPLE),
        ("ROUNDEDCORNERS", [3*mm, 3*mm, 3*mm, 3*mm]),
        ("BOX", (0, 0), (-1, -1), 0.6, LAVENDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, LAVENDER_LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.2*mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2*mm),
        ("LEFTPADDING", (0, 0), (-1, -1), 3*mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3*mm),
    ]
    for row in range(2, len(rows), 2):
        item_style.append(("BACKGROUND", (0, row), (-1, row), LAVENDER_SOFT))
    items.setStyle(TableStyle(item_style))
    story.extend([items, Spacer(1, 4*mm)])

    totals = []
    if show_subtotal or b["discount_cents"]:
        subtotal = b["subtotal_cents"] if "subtotal_cents" in b.keys() else b["fee_cents"]
        totals.append([Paragraph("Subtotal", st["body"]), Paragraph(money(subtotal), st["right"])])
    if b["discount_cents"]:
        totals.append([Paragraph("Discount", st["body"]),
                       Paragraph("- " + money(b["discount_cents"]), st["right"])])
    totals.append([Paragraph("Total Amount", st["total"]), Paragraph(money(b["total_cents"]), st["total_right"])])
    totals_table = Table(totals, colWidths=[42*mm, 38*mm])
    totals_table.setStyle(TableStyle([
        ("BACKGROUND", (0, -1), (-1, -1), MAGENTA),
        ("ROUNDEDCORNERS", [3*mm, 3*mm, 3*mm, 3*mm]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1.6*mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.6*mm),
        ("TOPPADDING", (0, -1), (-1, -1), 2.6*mm),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 2.6*mm),
        ("LEFTPADDING", (0, 0), (-1, -1), 4*mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4*mm),
    ]))
    signature = Table([
        [""],
        [Paragraph("Authorised Signatory", st["center"])],
    ], colWidths=[60*mm], rowHeights=[14*mm, None])
    signature.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (0, 0), 0.6, MUTED),
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
    ]))
    closing = Table([[signature, totals_table]], colWidths=[usable - 80*mm, 80*mm])
    closing.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("ALIGN", (0, 0), (0, 0), "LEFT"),
    ]))
    story.append(KeepTogether([closing]))
    return story


def _build_bill(output, title: str, story: list, settings: dict[str, str], message: str) -> None:
    def decorate(c, _doc):
        header(c, A4[0], A4[1], title, settings=settings)
        tagline(c, A4[0], message)
        footer(c, A4[0], settings)

    doc = SimpleDocTemplate(
        str(output), pagesize=A4, leftMargin=14*mm, rightMargin=14*mm,
        topMargin=HEADER_SPACE + 2*mm, bottomMargin=FOOTER_BAND + TAGLINE_SPACE + 4*mm,
        title=title, author=settings.get("clinic_name", ""),
    )
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)


def save_case_paper(patient_id: str, visit_id: str, output: str | Path, db_path=DB_PATH) -> str:
    con = connect(db_path)
    p = con.execute("SELECT * FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    v = con.execute("SELECT * FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    settings = settings_dict(db_path)
    c = canvas.Canvas(str(output), pagesize=A4)
    w, h = A4
    header(c, w, h, "PATIENT CASE PAPER", settings=settings)
    fields = [
        ("Patient ID", p["patient_id"], "Visit ID", visit_id),
        ("Date", _display_datetime(v["visit_date"]), "Name", _patient_name(p)),
        ("Age", _patient_age(p), "Gender", p["gender"] or "-"),
        ("Parent / Guardian", p["guardian_name"] or "-", "Mobile", p["mobile_number"] or "-"),
        ("Weight", f"{v['weight']} kg" if v["weight"] is not None else "-", "Height", f"{v['height']} cm" if v["height"] is not None else "-"),
        ("Temperature", f"{v['temperature']} \u00b0F" if v["temperature"] is not None else "-", "", ""),
    ]
    panel_top = h - 58*mm
    row_height = 6.8*mm
    panel_height = len(fields) * row_height + 4*mm
    c.setFillColor(LAVENDER_SOFT)
    c.setStrokeColor(LAVENDER)
    c.roundRect(14*mm, panel_top - panel_height, w - 28*mm, panel_height, 4*mm, fill=1, stroke=1)
    y = panel_top - 6.5*mm
    for left_label, left, right_label, right in fields:
        c.setFillColor(MUTED); c.setFont(FONT, 8)
        c.drawString(20*mm, y, left_label + ":")
        c.setFillColor(NAVY); c.setFont(FONT_BOLD, 9.5)
        c.drawString(48*mm, y, str(left))
        if right_label:
            c.setFillColor(MUTED); c.setFont(FONT, 8)
            c.drawString(112*mm, y, right_label + ":")
            c.setFillColor(NAVY); c.setFont(FONT_BOLD, 9.5)
            c.drawString(134*mm, y, str(right))
        y -= row_height
    y = panel_top - panel_height - 9*mm
    c.setStrokeColor(LAVENDER_LINE)
    for label, height_mm in [
        ("Chief Complaints / Clinical Findings", 36),
        ("Diagnosis / Advice", 30),
        ("Rx - Prescription", 64),
    ]:
        c.setFillColor(MAGENTA); c.setFont(FONT_BOLD, 10)
        c.drawString(16*mm, y + 2*mm, label)
        c.roundRect(14*mm, y - height_mm*mm, w - 28*mm, height_mm*mm, 3*mm, fill=0, stroke=1)
        y -= (height_mm + 8)*mm
    c.setFillColor(NAVY); c.setFont(FONT_BOLD, 9.5)
    signature_y = FOOTER_BAND + 7*mm
    c.drawString(16*mm, signature_y, "Next Visit:")
    c.drawString(w - 72*mm, signature_y, "Doctor's Signature:")
    footer(c, w, settings)
    c.save()
    con.close()
    return str(output)


def save_consultation_receipt(bill_number: str, output: str | Path, db_path=DB_PATH) -> str:
    con = connect(db_path)
    b = con.execute("SELECT * FROM consultation_bills WHERE bill_number=?", (bill_number,)).fetchone()
    p = con.execute("SELECT * FROM patients WHERE patient_id=?", (b["patient_id"],)).fetchone()
    con.close()
    settings = settings_dict(db_path)
    st = _styles()
    story = _bill_flowables(
        "Consultation", b, p,
        [("Doctor Consultation Fee", None, None, b["fee_cents"])],
        st, show_subtotal=False, settings=settings,
    )
    _build_bill(output, "CONSULTATION BILL / RECEIPT", story, settings,
                "Thank you for visiting! Wishing your child a speedy recovery.")
    return str(output)


def save_pharmacy_receipt(bill_number: str, output: str | Path, db_path=DB_PATH) -> str:
    con = connect(db_path)
    b = con.execute("SELECT * FROM pharmacy_bills WHERE bill_number=?", (bill_number,)).fetchone()
    p = con.execute("SELECT * FROM patients WHERE patient_id=?", (b["patient_id"],)).fetchone()
    items = con.execute(
        "SELECT * FROM pharmacy_bill_items WHERE bill_number=? ORDER BY item_id", (bill_number,)
    ).fetchall()
    con.close()
    settings = settings_dict(db_path)
    st = _styles()
    story = _bill_flowables(
        "Medicine", b, p,
        [(i["medicine_name"], i["quantity"], i["unit_price_cents"], i["amount_cents"]) for i in items],
        st, show_subtotal=True, settings=settings,
    )
    _build_bill(output, "PHARMACY BILL / RECEIPT", story, settings,
                "Get well soon! Please follow the dosage advised by the doctor.")
    return str(output)


def save_vaccination_chart(
    patient_id: str | None,
    output: str | Path,
    db_path=DB_PATH,
) -> str:
    con = connect(db_path)
    if patient_id:
        patient = con.execute(
            "SELECT * FROM patients WHERE patient_id=?",
            (patient_id,),
        ).fetchone()
        if not patient:
            con.close()
            raise ValueError(f"Patient not found: {patient_id}")
        rows = con.execute(
            "SELECT pv.*,vm.recommended_age,vm.recommended_age_max,vm.age_unit "
            "FROM patient_vaccinations pv "
            "LEFT JOIN vaccine_master vm ON vm.vaccine_id=pv.vaccine_id "
            "WHERE pv.patient_id=? "
            "ORDER BY COALESCE(pv.approved_due_date,pv.proposed_due_date),pv.vaccine_name,pv.dose_number",
            (patient_id,),
        ).fetchall()
    else:
        patient = None
        rows = con.execute(
            "SELECT vaccine_name,dose_number,NULL AS proposed_due_date,NULL AS proposed_due_end_date,"
            "NULL AS approved_due_date,NULL AS actual_date,'Upcoming' AS status,NULL AS remarks,"
            "recommended_age,recommended_age_max,age_unit "
            "FROM vaccine_master WHERE active_status=1 "
            "ORDER BY CASE age_unit WHEN 'Days' THEN 0 WHEN 'Weeks' THEN 1 "
            "WHEN 'Months' THEN 2 WHEN 'Years' THEN 3 ELSE 4 END,"
            "COALESCE(recommended_age_max,recommended_age),display_order,"
            "recommended_age,vaccine_name,dose_number"
        ).fetchall()
    con.close()

    styles = getSampleStyleSheet()
    small = ParagraphStyle(
        "VaccinationSmall",
        parent=styles["BodyText"],
        fontName=FONT,
        fontSize=7,
        leading=9,
        alignment=TA_LEFT,
    )
    heading = ParagraphStyle(
        "VaccinationHeading",
        parent=small,
        fontName=FONT_BOLD,
        textColor=NAVY,
    )
    blank_small = ParagraphStyle(
        "BlankVaccinationSmall",
        parent=small,
        fontSize=6.5,
        leading=7,
        spaceAfter=2,
    )
    story = []
    if patient:
        patient_name = ((patient["title"] + " ") if patient["title"] else "") + patient["full_name"]
        details = [
            [Paragraph("<b>Patient</b>", small), Paragraph(escape(patient_name), small),
             Paragraph("<b>Patient ID</b>", small), Paragraph(escape(patient["patient_id"]), small)],
            [Paragraph("<b>Date of Birth</b>", small), Paragraph(escape(patient["date_of_birth"] or "Not recorded"), small),
             Paragraph("<b>Age</b>", small), Paragraph(escape(
                 pediatric_age(patient["date_of_birth"]) if patient["date_of_birth"] else (patient["manual_age"] or "Not recorded")
             ), small)],
            [Paragraph("<b>Guardian</b>", small), Paragraph(escape(patient["guardian_name"] or "-"), small),
             Paragraph("<b>Mobile</b>", small), Paragraph(escape(patient["mobile_number"] or "-"), small)],
        ]
    else:
        details = [
            [Paragraph("<b>Child's name</b>", small), Paragraph("________________________", small),
             Paragraph("<b>Date of birth</b>", small), Paragraph("______________________", small)],
            [Paragraph("<b>Birth weight</b>", small), Paragraph("________________________", small),
             Paragraph("<b>Blood group</b>", small), Paragraph("______________________", small)],
        ]
    details_table = Table(details, colWidths=[22*mm, 66*mm, 22*mm, 80*mm])
    details_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3 if patient is None else 5),
        ("LINEBELOW", (0, -1), (-1, -1), 0.5, LAVENDER_LINE),
    ]))
    story.extend([details_table, Spacer(1, 1*mm if patient is None else 5*mm)])

    if patient is None:
        data = [[
            Paragraph("Age", heading),
            Paragraph("Vaccine", heading),
            Paragraph("Dose no.", heading),
            Paragraph("Due on", heading),
            Paragraph("Given no.", heading),
            Paragraph("Batch no.", heading),
        ]]
        for row in rows:
            dose_number = int(row["dose_number"])
            suffix = "th" if 10 <= dose_number % 100 <= 20 else {
                1: "st", 2: "nd", 3: "rd",
            }.get(dose_number % 10, "th")
            dose_label = f"{dose_number}{suffix}" if dose_number else "0 Dose"
            data.append([
                Paragraph(f"<b>{escape(format_vaccine_age(row['recommended_age'], row['recommended_age_max'], row['age_unit']))}</b>", blank_small),
                Paragraph(escape(row["vaccine_name"]), blank_small),
                Paragraph(dose_label, blank_small),
                "", "", "",
            ])
        chart = Table(
            data,
            colWidths=[25*mm, 59*mm, 18*mm, 31*mm, 27*mm, 30*mm],
            rowHeights=[13] * len(data),
            repeatRows=1,
        )
        chart_style = [
            ("BACKGROUND", (0, 0), (-1, 0), LAVENDER),
            ("TEXTCOLOR", (0, 0), (-1, 0), NAVY),
            ("GRID", (0, 0), (-1, -1), 0.35, LAVENDER_LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]
        group_start = 1
        while group_start < len(data):
            age = format_vaccine_age(
                rows[group_start - 1]["recommended_age"],
                rows[group_start - 1]["recommended_age_max"],
                rows[group_start - 1]["age_unit"],
            )
            group_end = group_start
            while group_end + 1 < len(data):
                next_row = rows[group_end]
                next_age = format_vaccine_age(
                    next_row["recommended_age"],
                    next_row["recommended_age_max"],
                    next_row["age_unit"],
                )
                if next_age != age:
                    break
                group_end += 1
            chart_style.extend([
                ("SPAN", (0, group_start), (0, group_end)),
                ("BACKGROUND", (0, group_start), (0, group_end), LAVENDER_SOFT),
                ("VALIGN", (0, group_start), (0, group_end), "MIDDLE"),
                ("LINEABOVE", (0, group_start), (-1, group_start), 0.6, HexColor("#B79BCB")),
            ])
            group_start = group_end + 1
        chart.setStyle(TableStyle(chart_style))
    else:
        data = [[
            Paragraph("Recommended<br/>Age", heading),
            Paragraph("Vaccine / Dose", heading),
            Paragraph("Scheduled Date", heading),
            Paragraph("Actual Date", heading),
            Paragraph("Status", heading),
            Paragraph("Remarks", heading),
        ]]
        for row in rows:
            age = format_vaccine_age(
                row["recommended_age"], row["recommended_age_max"], row["age_unit"]
            )
            scheduled = format_vaccine_window(
                row["approved_due_date"] or row["proposed_due_date"],
                None if row["approved_due_date"] else row["proposed_due_end_date"],
            )
            values = [
                age,
                f"{row['vaccine_name']} / Dose {row['dose_number']}",
                scheduled,
                row["actual_date"] or "",
                row["status"] or "",
                row["remarks"] or "",
            ]
            due = row["approved_due_date"] or row["proposed_due_date"]
            if due and row["status"] in ("Upcoming", "Due", "Overdue", "Past"):
                due_end = None if row["approved_due_date"] else row["proposed_due_end_date"]
                registration_date = (
                    date.fromisoformat(patient["registration_date"][:10])
                    if patient["registration_date"] else None
                )
                values[4] = vaccination_due_status(
                    date.fromisoformat(due),
                    due_end=date.fromisoformat(due_end) if due_end else None,
                    registration_date=registration_date,
                )
            data.append([Paragraph(escape(str(value)), small) for value in values])
        chart = Table(data, colWidths=[22*mm, 52*mm, 29*mm, 25*mm, 22*mm, 40*mm], repeatRows=1)
        chart.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), LAVENDER),
            ("TEXTCOLOR", (0, 0), (-1, 0), NAVY),
            ("GRID", (0, 0), (-1, -1), 0.35, LAVENDER_LINE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
    story.append(chart)
    doc = SimpleDocTemplate(
        str(output),
        pagesize=A4,
        leftMargin=10*mm,
        rightMargin=10*mm,
        topMargin=HEADER_SPACE + (1 if patient is None else 4)*mm,
        bottomMargin=FOOTER_BAND + (3 if patient is None else 6)*mm,
    )
    title = "VACCINATION RECORD / IMMUNIZATION CHART" if patient else "BLANK VACCINATION SCHEDULE"
    settings = settings_dict(db_path)

    def decorate(c, _doc):
        header(c, A4[0], A4[1], title, settings=settings)
        footer(c, A4[0], settings)

    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    return str(output)



def open_pdf(path: str | Path) -> None:
    os.startfile(str(path))  # Windows


def print_pdf(path: str | Path) -> None:
    document = _load_pdf(path)
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setResolution(300)
    printer.setDocName(Path(path).stem)
    if not printer.isValid():
        raise RuntimeError("No valid default printer is configured in Windows.")
    render_pdf_to_printer(document, printer)


def preview_pdf(path: str | Path, parent=None) -> None:
    document = _load_pdf(path, parent)
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setResolution(300)
    printer.setDocName(Path(path).stem)
    preview = QPrintPreviewDialog(printer, parent)
    preview.setWindowTitle(f"Print Preview - {Path(path).stem}")
    render_errors: list[Exception] = []

    def render(printer: QPrinter) -> None:
        try:
            render_pdf_to_printer(document, printer)
        except (OSError, RuntimeError) as exc:
            render_errors.append(exc)

    preview.paintRequested.connect(render)
    preview.exec()
    if render_errors:
        raise render_errors[0]


def _load_pdf(path: str | Path, parent=None) -> QPdfDocument:
    document = QPdfDocument(parent)
    load_error = document.load(str(path))
    if load_error != QPdfDocument.Error.None_ or document.pageCount() < 1:
        raise RuntimeError(f"Could not load receipt PDF: {load_error}")
    return document


def render_pdf_to_printer(document: QPdfDocument, printer: QPrinter) -> None:
    painter = QPainter()
    if not painter.begin(printer):
        raise RuntimeError("Could not start the printer job.")
    try:
        for page in range(document.pageCount()):
            if page and not printer.newPage():
                raise RuntimeError(f"Could not create printer page {page + 1}.")
            page_rect = printer.pageRect(QPrinter.Unit.DevicePixel)
            page_size = document.pagePointSize(page)
            scale = min(
                page_rect.width() / page_size.width(),
                page_rect.height() / page_size.height(),
            )
            width = max(1, round(page_size.width() * scale))
            height = max(1, round(page_size.height() * scale))
            image = document.render(page, QSize(width, height))
            if image.isNull():
                raise RuntimeError(f"Could not render PDF page {page + 1}.")
            target = QRectF(
                page_rect.x() + (page_rect.width() - width) / 2,
                page_rect.y() + (page_rect.height() - height) / 2,
                width,
                height,
            )
            painter.drawImage(target, image)
    finally:
        painter.end()
