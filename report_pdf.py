"""Render a one-page, print-friendly executive summary of dashboard data."""

from datetime import datetime, timezone
from io import BytesIO
from math import ceil

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas


WIDTH, HEIGHT = landscape(A4)
INK = colors.HexColor("#17223B")
MUTED = colors.HexColor("#64728B")
LINE = colors.HexColor("#E1E7F0")
PAPER = colors.HexColor("#F6F8FC")
GREEN = colors.HexColor("#169B78")
RED = colors.HexColor("#D85B73")


def number(value):
    return f"{value or 0:,.0f}"


def percent(value, total):
    return f"{100 * value / total:.1f}%" if total else "N/A"


def date(value):
    return datetime.fromtimestamp(value, timezone.utc).strftime("%d %b %Y") if value else "No reports"


def fit(canvas_, value, width, size=9, font="Helvetica"):
    text = str(value or "Unknown")
    while canvas_.stringWidth(text, font, size) > width and len(text) > 4:
        text = text[:-4] + "..."
    return text


def text(canvas_, x, y, value, size=9, color=INK, font="Helvetica"):
    canvas_.setFont(font, size)
    canvas_.setFillColor(color)
    canvas_.drawString(x, y, str(value))


def right(canvas_, x, y, value, size=9, color=INK, font="Helvetica"):
    canvas_.setFont(font, size)
    canvas_.setFillColor(color)
    canvas_.drawRightString(x, y, str(value))


def box(canvas_, x, y, w, h, fill=colors.white, radius=12, stroke=LINE):
    canvas_.setFillColor(fill)
    canvas_.setStrokeColor(stroke)
    canvas_.roundRect(x, y, w, h, radius, stroke=1, fill=1)


def metric(canvas_, x, y, w, label, value, note, accent):
    box(canvas_, x, y, w, 68)
    canvas_.setFillColor(accent)
    canvas_.roundRect(x + 14, y + 47, 5, 7, 2, stroke=0, fill=1)
    text(canvas_, x + 26, y + 48, label.upper(), 8, MUTED, "Helvetica-Bold")
    text(canvas_, x + 14, y + 21, value, 22, INK, "Helvetica-Bold")
    text(canvas_, x + 14, y + 10, fit(canvas_, note, w - 28, 7), 7, MUTED)


def bar_chart(canvas_, points, x, y, w, h, accent):
    if not points:
        text(canvas_, x + 16, y + h / 2, "No reports for this selection", 10, MUTED)
        return
    step = max(1, ceil(len(points) / 28))
    groups = [points[i:i + step] for i in range(0, len(points), step)]
    series = [(g[0]["day"], sum(p["messages"] for p in g), sum(p["compliant"] for p in g)) for g in groups]
    maximum = max(1, *(row[1] for row in series))
    base = y + 18
    plot_height = h - 25
    canvas_.setStrokeColor(LINE)
    canvas_.line(x, base, x + w, base)
    slot = w / len(series)
    bw = min(13, slot * .66)
    for i, (day, total, aligned) in enumerate(series):
        bx = x + i * slot + (slot - bw) / 2
        aligned = max(0, min(total, aligned))
        good_h = plot_height * aligned / maximum
        fail_h = plot_height * (total - aligned) / maximum
        canvas_.setFillColor(accent)
        canvas_.rect(bx, base, bw, good_h, stroke=0, fill=1)
        canvas_.setFillColor(RED)
        canvas_.rect(bx, base + good_h, bw, fail_h, stroke=0, fill=1)
        if i in {0, len(series) // 2, len(series) - 1}:
            label = datetime.strptime(day, "%Y-%m-%d").strftime("%d %b")
            text(canvas_, max(x, min(bx - 7, x + w - 33)), y + 3, label, 7, MUTED)
    right(canvas_, x + w, y + h - 6, f"Peak {number(maximum)}", 7, MUTED)


def table(canvas_, x, y, w, title, headers, entries, accent):
    box(canvas_, x, y, w, 102)
    text(canvas_, x + 14, y + 81, title, 11, INK, "Helvetica-Bold")
    canvas_.setStrokeColor(LINE)
    canvas_.line(x + 14, y + 72, x + w - 14, y + 72)
    text(canvas_, x + 14, y + 60, headers[0].upper(), 7, MUTED, "Helvetica-Bold")
    right(canvas_, x + w - 91, y + 60, headers[1].upper(), 7, MUTED, "Helvetica-Bold")
    right(canvas_, x + w - 14, y + 60, headers[2].upper(), 7, MUTED, "Helvetica-Bold")
    if not entries:
        empty = "No failed sources in this period" if title == "Sources to review" else "No matching data in this period"
        text(canvas_, x + 14, y + 36, empty, 9, MUTED)
    for i, (name, count, rate) in enumerate(entries[:3]):
        row_y = y + 43 - i * 16
        canvas_.setFillColor(accent)
        canvas_.circle(x + 17, row_y + 2, 2.4, fill=1, stroke=0)
        text(canvas_, x + 24, row_y, fit(canvas_, name, w - 148, 8.5), 8.5, INK)
        right(canvas_, x + w - 91, row_y, number(count), 8.5, INK, "Helvetica-Bold")
        right(canvas_, x + w - 14, row_y, rate, 8.5, INK)


def build_report(data, brand, logo_path, dark=False):
    """Return PDF bytes for the exact domain and period already queried by the dashboard."""
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(WIDTH, HEIGHT), pageCompression=1)
    pdf.setTitle(f"{brand} DMARC executive report - {data['period_label']}")
    pdf.setAuthor(brand)
    accent = colors.HexColor("#7BAED7" if dark else "#3155C4")
    header = colors.HexColor("#171D25" if dark else "#153B7D")
    summary = data["summary"]
    messages = summary["messages"] or 0
    aligned = summary["compliant"] or 0
    failed = max(0, messages - aligned)
    domain = "All domains" if data["domain"] == "all" else data["domain"]
    observed = (f"{date(summary['observed_first'])} - {date(summary['observed_last'])} UTC"
                if summary["reports"] else "No report dates in this selection")

    pdf.setFillColor(PAPER)
    pdf.rect(0, 0, WIDTH, HEIGHT, stroke=0, fill=1)
    pdf.setFillColor(header)
    pdf.rect(0, HEIGHT - 105, WIDTH, 105, stroke=0, fill=1)
    pdf.setFillColor(colors.HexColor("#303A46") if dark else colors.white)
    pdf.roundRect(40, HEIGHT - 82, 53, 53, 10, stroke=0, fill=1)
    try:
        pdf.drawImage(ImageReader(str(logo_path)), 45, HEIGHT - 77, 43, 43, preserveAspectRatio=True, anchor="c", mask="auto")
    except (OSError, ValueError):
        pass
    text(pdf, 107, HEIGHT - 43, brand.upper(), 9.5, colors.white, "Helvetica-Bold")
    text(pdf, 107, HEIGHT - 71, "Executive DMARC report", 23, colors.white, "Helvetica-Bold")
    right(pdf, WIDTH - 40, HEIGHT - 45, data["period_label"], 11, colors.white, "Helvetica-Bold")
    right(pdf, WIDTH - 40, HEIGHT - 64, fit(pdf, domain, 220, 9), 9, colors.HexColor("#DCE7FB"))

    box(pdf, 40, 450, WIDTH - 80, 29, colors.white, 9)
    text(pdf, 54, 460, "SCOPE", 7.5, MUTED, "Helvetica-Bold")
    text(pdf, 91, 460, fit(pdf, domain, 210, 9), 9, INK, "Helvetica-Bold")
    right(pdf, WIDTH - 54, 460, f"Observed report dates: {observed}", 8, MUTED)

    gap = 12
    card_w = (WIDTH - 80 - 3 * gap) / 4
    metrics = [
        ("Messages observed", number(messages), "From received aggregate reports", accent),
        ("DMARC aligned", percent(aligned, messages), f"{number(aligned)} aligned messages", GREEN),
        ("Authentication failures", number(failed), percent(failed, messages) + " of reported messages" if messages else "No reports in scope", RED),
        ("Reports received", number(summary["reports"]), f"{len(data['domain_mix'])} domains / {summary['reporting_orgs']} receivers", accent),
    ]
    for i, (label, value, note, color) in enumerate(metrics):
        metric(pdf, 40 + i * (card_w + gap), 370, card_w, label, value, note, color)

    if messages:
        insight = f"{percent(aligned, messages)} of reported messages passed DMARC alignment. "
        if failed:
            hotspots = sorted(data["sources"], key=lambda row: row["messages"] - row["compliant"], reverse=True)
            top = hotspots[0]
            insight += f"{number(failed)} failed; {top['ip']} contributed {number(top['messages'] - top['compliant'])} of those failures."
        else:
            insight += "No authentication failures appear in the selected reports."
    else:
        insight = "No aggregate reports match this domain and period. This report contains no observed traffic."
    lines = simpleSplit(insight, "Helvetica", 9, WIDTH - 108)
    for i, line in enumerate(lines[:2]):
        text(pdf, 54, 349 - i * 12, line, 9, INK)

    box(pdf, 40, 156, 491, 168)
    text(pdf, 54, 303, "Reported traffic over time", 11, INK, "Helvetica-Bold")
    pdf.setFillColor(accent)
    pdf.circle(392, 306, 3, stroke=0, fill=1)
    text(pdf, 400, 303, "Aligned", 7, MUTED)
    pdf.setFillColor(RED)
    pdf.circle(458, 306, 3, stroke=0, fill=1)
    text(pdf, 466, 303, "Failed", 7, MUTED)
    text(pdf, 54, 288, "Message volume by report start date (UTC)", 8, MUTED)
    bar_chart(pdf, data["trend"], 55, 170, 459, 105, accent)
    box(pdf, 543, 156, WIDTH - 583, 168)
    text(pdf, 557, 303, "Alignment mix", 11, INK, "Helvetica-Bold")
    center_x, center_y, radius = 617, 226, 43
    pdf.setFillColor(RED if messages else LINE)
    pdf.circle(center_x, center_y, radius, stroke=0, fill=1)
    if messages and aligned:
        pdf.setFillColor(GREEN)
        if aligned >= messages:
            pdf.circle(center_x, center_y, radius, stroke=0, fill=1)
        else:
            pdf.wedge(center_x - radius, center_y - radius, center_x + radius, center_y + radius, 90, 360 * aligned / messages, stroke=0, fill=1)
    pdf.setFillColor(colors.white)
    pdf.circle(center_x, center_y, 28, stroke=0, fill=1)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.setFillColor(INK)
    pdf.drawCentredString(center_x, center_y - 5, percent(aligned, messages))
    text(pdf, 674, 242, f"Aligned  {number(aligned)}", 9, GREEN, "Helvetica-Bold")
    text(pdf, 674, 223, f"Failed  {number(failed)}", 9, RED, "Helvetica-Bold")
    text(pdf, 557, 175, f"{len(data['domain_mix'])} reported domains", 8, MUTED)

    if data["domain"] == "all":
        left = [(row["name"], row["messages"], percent(row["compliant"], row["messages"])) for row in data["domain_mix"][:3]]
        left_title, left_headers = "Domains in scope", ("Domain", "Messages", "Aligned")
    else:
        left = [(row["ip"], row["messages"], percent(row["compliant"], row["messages"])) for row in data["sources"][:3]]
        left_title, left_headers = "Top sending sources", ("Source IP", "Messages", "Aligned")
    table(pdf, 40, 43, 375, left_title, left_headers, left, accent)
    failures = sorted((row for row in data["sources"] if row["messages"] > row["compliant"]),
                      key=lambda row: row["messages"] - row["compliant"], reverse=True)
    right_rows = [(row["ip"], row["messages"] - row["compliant"], percent(row["messages"] - row["compliant"], failed)) for row in failures[:3]]
    table(pdf, 427, 43, WIDTH - 467, "Sources to review", ("Source IP", "Failures", "Share"), right_rows, RED)

    generated = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
    text(pdf, 40, 24, "Based on received DMARC aggregate reports; receiver coverage may be incomplete.", 7, MUTED)
    right(pdf, WIDTH - 40, 24, f"Generated {generated}  |  1 / 1", 7, MUTED)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
