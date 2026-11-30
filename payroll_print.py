"""Printable one-person payroll slips based on saved calculation values."""

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from domain import MONTHS, format_hours
from payroll import format_money
from payroll_registry import require_pay_slip
from printing import BOLD, INK, MUTED, NORMAL, RULE, _register_fonts, open_pdf


MARGIN = 42
PAGE_WIDTH, PAGE_HEIGHT = A4
BODY_WIDTH = PAGE_WIDTH - 2 * MARGIN
ACCENT = HexColor("#0C544D")
SUBTLE = HexColor("#EAF0F5")
STRIPE = HexColor("#F7F9FA")
TOTAL_FILL = HexColor("#E3F0EB")
ZERO = Decimal(0)
CENT = Decimal("0.01")
_preview_dir = None


def _text(value):
    return " ".join(str(value or "").split())


def _money(value):
    if value is None:
        raise ValueError("Для расчётного листка заполните начисления, НДФЛ, удержания и ранее выплаченные суммы.")
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount != amount.quantize(CENT):
            raise ValueError("Проверьте денежные суммы расчёта с точностью до копеек.")
    except InvalidOperation:
        raise ValueError("Проверьте денежные суммы расчёта.") from None
    return amount


def _slip_values(result):
    require_pay_slip(result)
    keys = ("gross", "tax", "advance", "withholding", "deductions", "take_home", "due")
    amounts = {key: _money(result.get(key)) for key in keys}
    if any(amount < ZERO for key, amount in amounts.items() if key != "due"):
        raise ValueError("Проверьте начисления, удержания и ранее выплаченные суммы.")
    lines = [(_text(name), _money(amount)) for name, amount in result.get("lines", [])]
    if any(not name for name, _ in lines):
        raise ValueError("Укажите название каждого начисления.")
    deductions = [("НДФЛ · налог на доходы физических лиц", amounts["tax"])]
    if amounts["withholding"]:
        basis = _text(result.get("withholding_basis"))
        deductions.append((f"Прочие удержания · {basis}", amounts["withholding"]))
    return amounts, lines, deductions


def _styles():
    body = ParagraphStyle("Slip body", fontName=NORMAL, fontSize=10, leading=14, textColor=INK)
    strong = ParagraphStyle("Slip bold", parent=body, fontName=BOLD)
    hint = ParagraphStyle("Slip hint", parent=body, fontSize=9, leading=12, textColor=MUTED)
    return {
        "body": body,
        "strong": strong,
        "hint": hint,
        "title": ParagraphStyle("Slip title", parent=strong, fontSize=26, leading=31, spaceAfter=3),
        "employee": ParagraphStyle("Slip employee", parent=strong, fontSize=15, leading=20),
        "amount": ParagraphStyle("Slip amount", parent=body, alignment=TA_RIGHT),
        "amount_bold": ParagraphStyle("Slip amount bold", parent=strong, alignment=TA_RIGHT),
        "due": ParagraphStyle("Slip amount due", parent=strong, alignment=TA_RIGHT, fontSize=22,
                             leading=29, textColor=ACCENT),
    }


def _p(value, style):
    return Paragraph(escape(_text(value)), style)


def _date_label(value):
    if not value:
        return ""
    try:
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        raise ValueError("Проверьте дату выплаты в расчёте.") from None


def _facts(sheet, employee, result, styles):
    organization = _text(sheet.get("organization")) or "Организация не указана"
    facts = [("Организация", organization)]
    for label, text in (("Подразделение", sheet.get("department")), ("Группа", employee.get("group_name")),
                        ("Должность", employee.get("position")), ("Табельный номер", employee.get("number")),
                        ("Дата расчёта НДФЛ", _date_label(result.get("payment_date")))):
        if _text(text):
            facts.append((label, text))
    hours = result.get("hours") or {}
    if "total" in hours:
        facts.append(("Рабочее время", f"{format_hours(hours['total'])} ч"))
    table = Table([[_p(label, styles["hint"]), _p(value, styles["body"])] for label, value in facts],
                  colWidths=[125, BODY_WIDTH - 125], hAlign="LEFT", splitInRow=1)
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return table


def _money_table(title, lines, total_label, total, styles):
    rows = [[_p(title, styles["strong"]), _p("Сумма, ₽", styles["amount_bold"])]]
    rows.extend([_p(label, styles["body"]), _p(format_money(amount), styles["amount"])] for label, amount in lines)
    rows.append([_p(total_label, styles["strong"]), _p(format_money(total), styles["amount_bold"])])
    table = Table(rows, colWidths=[BODY_WIDTH - 112, 112], hAlign="LEFT", repeatRows=1, splitInRow=1)
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("ROWBACKGROUNDS", (0, 1), (-1, -2), [white, STRIPE]),
        ("BACKGROUND", (0, 0), (-1, 0), SUBTLE), ("BACKGROUND", (0, -1), (-1, -1), SUBTLE),
        ("LINEABOVE", (0, -1), (-1, -1), 0.4, RULE), ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def _settlement(amounts, styles):
    balance = amounts["due"]
    label = "Переплата по расчёту" if balance < ZERO else "К выплате"
    table = Table([
        [_p("После удержаний", styles["body"]), _p(f"{format_money(amounts['take_home'])} ₽", styles["amount"])],
        [_p("Ранее выплачено за период", styles["body"]),
         _p(f"{format_money(amounts['advance'])} ₽", styles["amount"])],
        [_p(label, styles["strong"]), _p(f"{format_money(abs(balance))} ₽", styles["due"])],
    ], colWidths=[BODY_WIDTH - 200, 200], hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, -1), (-1, -1), TOTAL_FILL), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return table


def _write_slip(sheet, employee, result, path):
    amounts, lines, deductions = _slip_values(result)
    name = _text(employee.get("name"))
    if not name:
        raise ValueError("Укажите ФИО сотрудника для расчётного листка.")
    _register_fonts()
    styles = _styles()
    period = f"{MONTHS[sheet['month']].capitalize()} {sheet['year']}"
    if not lines:
        lines = [("Начислений за период нет", ZERO)]
    payout = KeepTogether([
        _money_table("Удержания и основания", deductions, "Всего удержано", amounts["deductions"], styles),
        Spacer(1, 13), _settlement(amounts, styles),
    ])
    story = [
        _p("Расчётный листок", styles["title"]),
        _p(period, styles["hint"]),
        Spacer(1, 15), _p(name, styles["employee"]), Spacer(1, 4), _facts(sheet, employee, result, styles),
        Spacer(1, 13), _money_table("Начисления", lines, "Всего начислено", amounts["gross"], styles),
        Spacer(1, 13), payout,
    ]
    if payments := [(_text(name), _money(amount)) for name, amount in result.get("benefit_sfr", ())]:
        story.extend([
            Spacer(1, 13),
            _money_table("Пособие СФР · справочно, до НДФЛ", payments,
                         "Всего по расчёту СФР", sum(amount for _, amount in payments), styles),
        ])
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=MARGIN - 6, rightMargin=MARGIN - 6,
                            topMargin=35, bottomMargin=49, title=f"Расчётный листок · {period}",
                            author="", pageCompression=1)

    def page_footer(canvas, current_doc):
        if current_doc.page > 1:
            canvas.setFillColor(MUTED)
            canvas.setFont(BOLD, 9)
            canvas.drawString(MARGIN, PAGE_HEIGHT - 24, f"Расчётный листок · {period}")
            identity = name
            while pdfmetrics.stringWidth(identity, NORMAL, 8) > BODY_WIDTH / 2:
                identity = identity.rstrip("…")[:-1].rstrip() + "…"
            canvas.setFont(NORMAL, 8)
            canvas.drawRightString(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 24, identity)
        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.45)
        canvas.line(MARGIN, 41, PAGE_WIDTH - MARGIN, 41)
        canvas.setFillColor(MUTED)
        canvas.setFont(NORMAL, 8)
        canvas.drawString(MARGIN, 29, "Сформирован по данным сохранённого расчёта")
        canvas.drawRightString(PAGE_WIDTH - MARGIN, 29, f"Страница {current_doc.page}")

    doc.build(story, onFirstPage=page_footer, onLaterPages=page_footer)


def export_pay_slip(sheet, employee, result, destination):
    """Save an individual payroll PDF without accessing other employees."""
    target = Path(destination)
    with NamedTemporaryFile(dir=target.parent, prefix=".tabel-slip-", suffix=".pdf", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        _write_slip(sheet, employee, result, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def preview_pay_slip(sheet, employee, result):
    """Open an individual summary in the system PDF application for printing."""
    global _preview_dir
    if _preview_dir is None:
        _preview_dir = TemporaryDirectory(prefix="Tabel-slip-", ignore_cleanup_errors=True)
    with NamedTemporaryFile(dir=_preview_dir.name, prefix="Расчётный листок-", suffix=".pdf", delete=False) as handle:
        path = Path(handle.name)
    try:
        export_pay_slip(sheet, employee, result, path)
        open_pdf(path)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path
