"""Generate the sample library: six fictional documents covering every supported kind of content.

Usage: python scripts/make_samples.py [output_dir]
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFilter, ImageFont

INK, MUTED, RULE = (0.10, 0.13, 0.20), (0.42, 0.47, 0.55), (0.80, 0.84, 0.89)
BLUE, TEAL, PALE = (0.16, 0.36, 0.72), (0.09, 0.50, 0.46), (0.93, 0.95, 0.98)
MARGIN = 62

CSS = """
* { font-family: sans-serif; color: #1a2133; }
p { font-size: 10pt; line-height: 1.5; margin: 0 0 8pt 0; }
h1 { font-size: 21pt; line-height: 1.2; margin: 0 0 5pt 0; }
h2 { font-size: 13pt; margin: 9pt 0 4pt 0; }
.sub { color: #64748b; font-size: 9.5pt; margin-bottom: 10pt; }
.caption { font-size: 8.8pt; color: #475569; margin: 0 0 4pt 0; }
"""


class Writer:
    """Places HTML, tables and vector charts down a PDF page."""

    def __init__(self, footer: str):
        self.doc = fitz.open()
        self.footer = footer
        self.new_page()

    def new_page(self) -> fitz.Page:
        self.page = self.doc.new_page(width=595, height=842)
        self.page.insert_text((MARGIN, 812), self.footer, fontsize=7.5, fontname="helv", color=MUTED)
        self.page.insert_text((595 - MARGIN - 8, 812), str(self.doc.page_count), fontsize=7.5, fontname="helv", color=MUTED)
        self.y = 58.0
        return self.page

    def html(self, html: str, x0: float = MARGIN, x1: float = 595 - MARGIN, gap: float = 0) -> None:
        rect = fitz.Rect(x0, self.y, x1, 800)
        spare, _ = self.page.insert_htmlbox(rect, html, css=CSS)
        if spare < 0:
            raise ValueError("Content does not fit on the page")
        self.y = rect.y1 - spare + gap

    def table(self, rows: list[list[str]], widths: list[float], x0: float = MARGIN, size: float = 9, row_h: float = 23) -> None:
        for r, row in enumerate(rows):
            x = x0
            for c, cell in enumerate(row):
                rect = fitz.Rect(x, self.y, x + widths[c], self.y + row_h)
                self.page.draw_rect(rect, color=RULE, fill=PALE if r == 0 else (1, 1, 1), width=0.6)
                font = "hebo" if r == 0 or c == 0 else "helv"
                self.page.insert_text((x + 7, self.y + row_h / 2 + size * 0.35), cell, fontsize=size, fontname=font, color=INK)
                x += widths[c]
            self.y += row_h
        self.y += 14

    def save(self, path: Path, title: str) -> None:
        self.doc.set_metadata({"title": title, "author": "DocuMind sample library"})
        self.doc.subset_fonts()
        self.doc.save(path, garbage=4, deflate=True, no_new_id=True)


def _centred(page: fitz.Page, x: float, y: float, text: str, size: float, font: str = "helv", color=INK) -> None:
    page.insert_text((x - fitz.get_text_length(text, font, size) / 2, y), text, fontsize=size, fontname=font, color=color)


def _bar_chart(page: fitz.Page, box: fitz.Rect, title: str, bars: list[tuple[str, float]], unit: str, top: float, color, step: float) -> None:
    page.draw_rect(box, color=RULE, fill=(1, 1, 1), width=0.6)
    _centred(page, (box.x0 + box.x1) / 2, box.y0 + 22, title, 10.5, "hebo")
    plot = fitz.Rect(box.x0 + 44, box.y0 + 44, box.x1 - 22, box.y1 - 34)
    value = 0.0
    while value <= top + 1e-9:
        y = plot.y1 - plot.height * value / top
        page.draw_line((plot.x0, y), (plot.x1, y), color=RULE if value else INK, width=0.5 if value else 0.9)
        label = f"{value:g}"
        page.insert_text((plot.x0 - 8 - fitz.get_text_length(label, "helv", 8), y + 3), label, fontsize=8, fontname="helv", color=MUTED)
        value += step
    slot = plot.width / len(bars)
    for i, (label, v) in enumerate(bars):
        x = plot.x0 + slot * (i + 0.5)
        h = plot.height * v / top
        shade = tuple(c + (1 - c) * (0.55 - 0.55 * i / max(len(bars) - 1, 1)) for c in color)
        page.draw_rect(fitz.Rect(x - slot * 0.27, plot.y1 - h, x + slot * 0.27, plot.y1), color=None, fill=shade)
        _centred(page, x, plot.y1 - h - 6, f"{v:g}{unit}", 9.5, "hebo")
        _centred(page, x, plot.y1 + 15, label, 8.5)


# ------------------------------------------------------------------ scanned page
SCANNED = """ADVERSE EVENTS SUMMARY

Appendix C, scanned from the signed site copy

Nausea was reported by 12% of patients on Glucora 20 mg
and 4% of patients on placebo.

Mild hypoglycaemia occurred in 3% of the 20 mg arm. No
severe episodes were seen in any arm.

Two patients discontinued because of headache.

No treatment related deaths were recorded.

Safety follow-up ended 14 days after the last dose.

Signed: Dr. L. Marchetti, Principal Investigator
Date: 18 September 2026"""


def scanned_page() -> bytes:
    """A typed page that looks like it went through an office scanner."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(fitz.Rect(56, 64, 539, 778), color=(0.55, 0.55, 0.55), width=0.7)
    y = 112.0
    for i, line in enumerate(SCANNED.split("\n")):
        page.insert_text((78, y), line, fontsize=15 if i == 0 else 11.4, fontname="cobo" if i == 0 else "cour", color=(0.13, 0.13, 0.16))
        y += 25 if line else 15
    page.draw_line((78, 122), (510, 122), color=(0.3, 0.3, 0.3), width=0.8)
    pix = page.get_pixmap(dpi=170, colorspace=fitz.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples).filter(ImageFilter.GaussianBlur(0.55))
    img = img.rotate(0.7, resample=Image.BICUBIC, fillcolor=252)

    rng = np.random.default_rng(7)
    a = np.asarray(img, dtype=np.float32)
    yy, xx = np.mgrid[0 : a.shape[0], 0 : a.shape[1]]
    paper = 247 - 9 * (xx / a.shape[1]) ** 6 - 7 * (1 - yy / a.shape[0]) ** 8  # shading near the lid and edge
    a = a / 255 * paper + rng.normal(0, 3.2, a.shape)
    specks = rng.random(a.shape) < 0.00004
    a[specks] -= 90
    tint = np.stack([a, a * 0.992, a * 0.965], axis=-1)  # slightly warm paper
    buf = io.BytesIO()
    Image.fromarray(np.clip(tint, 0, 255).astype(np.uint8)).save(buf, format="JPEG", quality=82)
    return buf.getvalue()


# ------------------------------------------------------------------ PDFs
def make_trial_report(out: Path) -> None:
    w = Writer("GLUCORA-2 clinical trial report. Fictional sample document.")
    w.html("<h1>GLUCORA-2 Phase III Clinical Trial Report</h1>"
           "<p class='sub'>Oral Glucora in adults with type 2 diabetes. Final analysis, October 2026</p>"
           "<h2>1. Background</h2>"
           "<p>Type 2 diabetes affects more than 500 million adults worldwide. Glucora is an oral, once-daily GLP-1 receptor "
           "agonist developed to lower blood glucose without injections. GLUCORA-2 evaluated its efficacy and safety over 24 weeks.</p>"
           "<h2>2. Study design</h2>"
           "<p>GLUCORA-2 was a randomised, double-blind, placebo-controlled trial run at 48 sites in six countries. A total of 912 "
           "adults with HbA1c between 7.0% and 10.5% were randomised 1:1:1 to placebo, Glucora 10 mg or Glucora 20 mg.</p>"
           "<p>The primary endpoint was the change in HbA1c from baseline to week 24. Secondary endpoints were body weight and the "
           "share of patients reaching HbA1c below 7%.</p>"
           "<h2>3. Results</h2>"
           "<p>Table 1 summarises the primary and key secondary endpoints by treatment arm.</p>", gap=6)
    w.table([["Endpoint at week 24", "Placebo", "Glucora 10 mg", "Glucora 20 mg"],
             ["HbA1c change (%)", "-0.3", "-1.1", "-1.6"],
             ["Body weight change (kg)", "-0.5", "-2.4", "-3.9"],
             ["Patients reaching HbA1c < 7%", "14%", "41%", "58%"]], [177, 84, 105, 105])
    w.html("<p>Glucora 20 mg produced the largest reduction in HbA1c, a mean of 1.6 percentage points, compared with 0.3 points for "
           "placebo (p &lt; 0.001). The effect was visible from week 4 and was sustained to week 24.</p>"
           "<p>Results were consistent across age groups and countries, and did not depend on whether patients also took metformin.</p>")
    page = w.new_page()
    w.html("<h2>3.1 Dose response</h2><p>Figure 1 shows the HbA1c reduction in each arm. The response increased with dose, and the "
           "difference between the 10 mg and 20 mg arms was statistically significant (p = 0.004).</p>", gap=6)
    _bar_chart(page, fitz.Rect(MARGIN, w.y, 595 - MARGIN, w.y + 262), "Figure 1. Mean HbA1c reduction at week 24",
               [("Placebo", 0.3), ("Glucora 10 mg", 1.1), ("Glucora 20 mg", 1.6)], "%", 2.0, BLUE, 0.5)
    w.y += 280
    w.html("<h2>4. Body weight</h2><p>Patients on Glucora 20 mg lost an average of 3.9 kg over 24 weeks, compared with 0.5 kg on "
           "placebo. Weight loss was still continuing when the study ended.</p>"
           "<h2>5. Conclusion</h2><p>Glucora 20 mg once daily significantly improved glycaemic control and reduced body weight, with a "
           "safety profile consistent with the GLP-1 class. The study sponsor plans to file for regulatory approval in 2027.</p>")
    page = w.doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=scanned_page())
    w.save(out / "clinical_trial_report.pdf", "GLUCORA-2 Clinical Trial Report")


def make_heat_study(out: Path) -> None:
    w = Writer("Street trees and urban heat. Fictional sample document.")
    w.html("<h1>Street Trees and Urban Heat</h1><p class='sub'>A summer of street-level measurements in three districts. "
           "R. Lindqvist, T. Osei and M. Farah, City Climate Lab, 2026</p>", gap=4)
    top, mid, col = w.y, 595 / 2, 11
    w.html("<h2>Abstract</h2><p>Cities are warmer than the land around them, and the hottest streets are often the least shaded. We "
           "measured air temperature on 120 streets in three districts every ten minutes from June to August 2025.</p>"
           "<p>Streets with more than 30% tree cover were on average 2.8 °C cooler at 3 pm than streets with less than 10% cover.</p>"
           "<h2>1. Methods</h2><p>Shielded sensors were mounted on lamp posts at a height of 2.5 metres. Tree cover was estimated from "
           "aerial images taken in July. Days with rain were removed, which left 74 days of data.</p>"
           "<p>We grouped streets by tree cover and compared the afternoon peak, the hour in which heat stress is most common.</p>",
           x1=mid - col)
    left_end, w.y = w.y, top
    w.html("<h2>2. Results</h2><p>Cooling grew steadily with tree cover. The effect was strongest between 2 pm and 5 pm and almost "
           "disappeared after midnight.</p>"
           "<p>Harbour was the hottest district, with a mean afternoon temperature of 33.9 °C. It also had the least tree cover, at 8%.</p>"
           "<p>Pavement colour explained a further 0.6 °C of the variation between streets. Building height had no clear effect once tree "
           "cover was taken into account.</p>", x0=mid + col)
    w.y = max(left_end, w.y) + 12
    w.html("<p class='caption'>Table 1. Conditions by district, June to August 2025</p>", gap=2)
    w.table([["District", "Tree cover", "Mean 3 pm temperature", "Streets measured"],
             ["Harbour", "8%", "33.9 °C", "38"],
             ["Old Town", "19%", "32.4 °C", "41"],
             ["Parkside", "34%", "31.0 °C", "41"]], [117, 100, 144, 110])
    page = w.new_page()
    _bar_chart(page, fitz.Rect(MARGIN, w.y, 595 - MARGIN, w.y + 240), "Figure 1. Afternoon cooling by tree cover (°C)",
               [("Under 10%", 0.0), ("10 to 20%", 1.1), ("20 to 30%", 1.9), ("Over 30%", 2.8)], " °C", 3.0, TEAL, 1.0)
    w.y += 258
    w.html("<h2>3. Discussion</h2><p>The results suggest that planting is most useful where cover is lowest. Raising cover in Harbour "
           "from 8% to 20% would be expected to lower afternoon temperatures by about 1.1 °C.</p>"
           "<h2>4. Limitations</h2><p>The study covers a single summer in one city, and sensors were placed only on public streets. "
           "Tree species and watering were not recorded, so their influence is unknown.</p>"
           "<h2>5. Conclusion</h2><p>Street trees are an effective way to reduce peak heat. We recommend a minimum of 20% tree cover on "
           "every residential street, starting with the hottest districts.</p>")
    w.save(out / "urban_heat_study.pdf", "Street Trees and Urban Heat")


# ------------------------------------------------------------------ Office files
def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(io.BytesIO(fitz.Font("hebo" if bold else "helv").buffer), size)


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def grade_chart_png() -> bytes:
    img = Image.new("RGB", (1000, 560), "white")
    d = ImageDraw.Draw(img)
    d.text((500, 36), "CS-340 grade distribution, 2025", fill="#1a2133", font=_font(30, True), anchor="mm")
    for pct in (0, 10, 20, 30):
        y = 480 - pct * 11
        d.line((90, y, 950, y), fill="#cbd5e1" if pct else "#1a2133", width=2)
        d.text((74, y), f"{pct}", fill="#64748b", font=_font(22), anchor="rm")
    for i, (grade, pct) in enumerate([("A", 22), ("B", 35), ("C", 28), ("D", 10), ("F", 5)]):
        x = 175 + i * 165
        d.rectangle((x - 48, 480 - pct * 11, x + 48, 479), fill="#2f6fd0")
        d.text((x, 480 - pct * 11 - 20), f"{pct}%", fill="#1a2133", font=_font(25, True), anchor="mm")
        d.text((x, 512), f"Grade {grade}", fill="#1a2133", font=_font(26), anchor="mm")
    return _png(img)


def make_handbook(out: Path) -> None:
    import docx
    from docx.shared import Inches

    d = docx.Document()
    d.add_heading("Introduction to Machine Learning: Course Handbook", 0)
    d.add_heading("Course overview", 1)
    d.add_paragraph("CS-340 introduces supervised and unsupervised learning, model evaluation and the ethics of automated decision "
                    "making. The course runs for 12 weeks in the autumn term and is taught by Dr. Amara Okafor.")
    d.add_paragraph("Lectures are on Tuesdays at 10:00 and lab sessions are on Thursdays at 14:00. All lectures are recorded.")
    d.add_heading("Assessment", 1)
    d.add_paragraph("Students are assessed through coursework and a final exam. Late coursework loses 10% of its mark per day, up to "
                    "a maximum of five days.")
    t = d.add_table(rows=4, cols=3)
    t.style = "Table Grid"
    for i, row in enumerate([["Component", "Weight", "Due"], ["Programming assignment", "30%", "Week 5"],
                             ["Group project", "30%", "Week 10"], ["Final exam", "40%", "Week 13"]]):
        for j, val in enumerate(row):
            t.cell(i, j).text = val
    d.add_heading("Learning outcomes", 1)
    for item in ["Explain the bias-variance trade-off.", "Implement gradient descent from scratch.",
                 "Evaluate classifiers with precision, recall and ROC curves.", "Discuss fairness and privacy in automated decisions."]:
        d.add_paragraph(item, style="List Bullet")
    d.add_heading("Extensions and support", 1)
    d.add_paragraph("Extensions are granted for illness or family emergencies and must be requested at least 24 hours before the "
                    "deadline. Drop-in help is available every Wednesday from 13:00 to 15:00 in room B204.")
    d.add_heading("Grade distribution last year", 1)
    d.add_picture(io.BytesIO(grade_chart_png()), width=Inches(5.5))
    d.core_properties.title = "CS-340 Course Handbook"
    d.save(out / "course_handbook.docx")


def make_review(out: Path) -> None:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "Acme Corp Q3 2026 Business Review"
    s.placeholders[1].text = "Prepared by the Finance team"

    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Highlights"
    body = s.placeholders[1].text_frame
    body.text = "Revenue grew 18% year over year to $42.5M"
    for line in ["Customer churn fell from 6.1% to 4.3%", "Opened a new office in Singapore", "Operating margin improved to 21%"]:
        body.add_paragraph().text = line
    s.notes_slide.notes_text_frame.text = "Emphasise that the churn improvement came from the new onboarding flow launched in May."

    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "Revenue by region"
    rows = [["Region", "Q3 2025", "Q3 2026", "Growth"], ["North America", "$20.1M", "$23.0M", "14%"],
            ["Europe", "$11.4M", "$12.9M", "13%"], ["Asia Pacific", "$4.5M", "$6.6M", "47%"]]
    tbl = s.shapes.add_table(4, 4, Inches(1), Inches(1.6), Inches(8), Inches(2)).table
    for i, row in enumerate(rows):
        for j, v in enumerate(row):
            tbl.cell(i, j).text = v

    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "Headcount trend"
    cd = CategoryChartData()
    cd.categories = ["Q4 2025", "Q1 2026", "Q2 2026", "Q3 2026"]
    cd.add_series("Employees", (310, 325, 342, 360))
    s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.6), Inches(8), Inches(4.5), cd)
    prs.core_properties.title = "Acme Q3 2026 Business Review"
    prs.save(out / "quarterly_review.pptx")


def make_policy(out: Path) -> None:
    (out / "it_policy.md").write_text(
        "# Acme Remote Work IT Policy\n\n"
        "## Devices\n"
        "Employees working remotely must use a company-issued laptop with full-disk encryption enabled. "
        "Personal devices may only access email through the managed mobile app.\n\n"
        "## Passwords and MFA\n"
        "Passwords must be at least 14 characters long and are rotated every 180 days. "
        "Multi-factor authentication is mandatory for VPN, email and the HR portal.\n\n"
        "## Reporting incidents\n"
        "Lost or stolen laptops and phones must be reported to the IT service desk within 1 hour by calling extension 4357. "
        "The service desk will lock the device remotely and arrange a replacement within two working days.\n\n"
        "## Travel\n"
        "Use the company VPN on hotel and airport networks. Tell the security team at least five days before taking a "
        "company laptop outside the country.\n",
        encoding="utf-8")


def make_label(out: Path) -> None:
    img = Image.new("RGB", (1200, 760), "#e9edf2")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((60, 60, 1140, 700), 28, fill="white", outline="#c4ccd8", width=3)
    d.rounded_rectangle((60, 60, 1140, 170), 28, fill="#0f766e")
    d.rectangle((60, 130, 1140, 170), fill="#0f766e")
    d.text((110, 115), "RIVERSIDE PHARMACY", fill="white", font=_font(44, True), anchor="lm")
    lines = [("Patient: J. Rivera", 38, False), ("Amoxicillin 500 mg capsules", 50, True),
             ("Take one capsule three times daily for 7 days with food.", 36, False),
             ("Finish the full course even if you feel better.", 36, False), ("Quantity: 21     Refills: 0", 36, False)]
    y = 238
    for text, size, bold in lines:
        d.text((110, y), text, fill="#1a2133", font=_font(size, bold), anchor="lm")
        y += 88
    img.save(out / "prescription_label.png", optimize=True)


def main(out_dir: str = "samples") -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for make in (make_trial_report, make_heat_study, make_handbook, make_review, make_policy, make_label):
        make(out)
    return out


if __name__ == "__main__":
    folder = main(sys.argv[1] if len(sys.argv) > 1 else "samples")
    for f in sorted(folder.iterdir()):
        print(f"{f}  ({f.stat().st_size // 1024} KB)")
