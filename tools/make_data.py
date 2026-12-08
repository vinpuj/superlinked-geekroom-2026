"""Generate the synthetic company data and demo inbox for Koffee-with-Karan-hamper.

All names, GSTINs, phone numbers and amounts are fictional. GSTINs are generated with the real
checksum so the validator exercises real logic. Re-run to regenerate; replace any inbox file with a
real photo / recording and the pipeline treats it the same way.

    python tools/make_data.py
"""
from __future__ import annotations

import csv
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from koffee_with_karan_hamper.validators import gstin_checksum  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MAS = ROOT / "data" / "masters"
INB = ROOT / "data" / "inbox"
MAS.mkdir(parents=True, exist_ok=True)
INB.mkdir(parents=True, exist_ok=True)
random.seed(7)


def gstin(state: str, pan: str, entity: str = "1") -> str:
    base = f"{state}{pan}{entity}Z"
    return base + gstin_checksum(base)


# ------------------------------------------------------------------ masters
SUPPLIERS = [
    dict(id="SUP-238", name="TechMart Peripherals Pvt Ltd", aliases=["techmart", "logitech distributor", "keyboard supplier", "tech mart", "टेकमार्ट"],
         gstin=gstin("27", "AAKCT4821M"), phone="+91 98220 40238", upi="techmart@hdfcbank", city="Pune", category="electronics"),
    dict(id="SUP-117", name="Sai Phool Wala Bouquets", aliases=["flower wala", "phool wala", "florist", "sai phool wala", "फूल वाला", "bouquet supplier"],
         gstin=gstin("27", "BKLPS7733Q"), phone="+91 98900 11117", upi="saiphool@okaxis", city="Pune", category="flowers"),
    dict(id="SUP-122", name="Greenleaf Florist & Co", aliases=["greenleaf", "greenleaf florist"],
         gstin=gstin("27", "AAFCG9012K"), phone="+91 99210 22122", upi="greenleaf@ybl", city="Pune", category="flowers"),
    dict(id="SUP-310", name="Graffiti Walls Decor", aliases=["graffiti walls", "wall decor wala", "graffiti wala"],
         gstin=None, phone="+91 97650 33310", upi="gwalls310@okicici", city="Pune", category="decor"),
    dict(id="SUP-311", name="Grafitti Wall Art Studio", aliases=["grafitti art", "wall art studio", "grafitti wala"],
         gstin=gstin("27", "AAGFG3301R"), phone="+91 97630 44311", upi="grafittistudio@paytm", city="Pune", category="decor"),
    dict(id="SUP-101", name="Royal Packaging Co", aliases=["packaging wala", "box supplier", "royal packaging"],
         gstin=gstin("27", "AABCR5521L"), phone="+91 98500 10101", upi="royalpack@sbi", city="Pimpri", category="packaging"),
    dict(id="SUP-142", name="Karachi Dry Fruits & Sweets", aliases=["mithai wala", "dry fruit wala", "sweets supplier"],
         gstin=gstin("27", "AAHFK2287D"), phone="+91 98230 14142", upi="karachisweets@hdfcbank", city="Pune", category="food"),
    dict(id="SUP-150", name="Diya & Candle Works", aliases=["diya wala", "candle supplier"],
         gstin=gstin("27", "AAJCD6640B"), phone="+91 98810 15150", upi="diyacandle@okaxis", city="Pune", category="decor"),
    dict(id="SUP-163", name="Printwell Cards & Logo Printing", aliases=["card printing", "printing wala", "logo card"],
         gstin=gstin("27", "AAKCP1180G"), phone="+91 98600 16163", upi="printwell@ybl", city="Pune", category="printing"),
    dict(id="SUP-190", name="ChocoCraft Foods LLP", aliases=["chocolate supplier", "choco wala"],
         gstin=gstin("27", "AAGFC4402H"), phone="+91 98340 19190", upi="chococraft@icici", city="Mumbai", category="food"),
]

CATALOGUE = [
    dict(sku="GFT-1001", name="Premium Diwali Gift Box", aliases=["premium diwali box", "premium box", "प्रीमियम दिवाली बॉक्स"], price=2450, gst=12, stock=180, lead_days=3, supplier="SUP-142", desc="Dry fruits 400g, mithai 250g, silver-finish diya pair, logo card, premium rigid box"),
    dict(sku="GFT-1002", name="Classic Diwali Gift Box", aliases=["classic diwali box", "classic box", "क्लासिक दिवाली बॉक्स"], price=1450, gst=12, stock=400, lead_days=2, supplier="SUP-142", desc="Dry fruits 200g, kaju katli 200g, diya, logo card"),
    dict(sku="GFT-1003", name="Royal Diwali Hamper", aliases=["royal hamper", "royal diwali box", "shahi hamper", "रॉयल दिवाली हैम्पर"], price=4800, gst=12, stock=60, lead_days=5, supplier="SUP-142", desc="Cane basket, premium dry fruits 800g, chocolates, brass diya set, scented candles"),
    dict(sku="GFT-1004", name="Mithai Delight Box", aliases=["mithai box", "sweet box", "मिठाई डिलाइट बॉक्स"], price=1850, gst=5, stock=220, lead_days=2, supplier="SUP-142", desc="Assorted mithai 750g in wooden tray"),
    dict(sku="GFT-1005", name="Dry Fruit Treat Box 500g", aliases=["dry fruit box", "dryfruit box", "मेवा बॉक्स"], price=1250, gst=12, stock=300, lead_days=2, supplier="SUP-142", desc="Almond, cashew, raisin, pista 500g"),
    dict(sku="GFT-1006", name="Chocolate Truffle Gift Box", aliases=["chocolate box", "truffle box", "choco box"], price=980, gst=18, stock=150, lead_days=3, supplier="SUP-190", desc="12 assorted truffles"),
    dict(sku="GFT-1007", name="Diwali Diya Set of 6", aliases=["diya set", "diya", "दिया सेट"], price=450, gst=12, stock=500, lead_days=2, supplier="SUP-150", desc="Hand-painted clay diyas, set of six"),
    dict(sku="GFT-1008", name="Scented Candle Trio", aliases=["candle set", "candles", "मोमबत्ती"], price=690, gst=18, stock=260, lead_days=2, supplier="SUP-150", desc="Three soy scented candles"),
    dict(sku="GFT-2001", name="Logitech K380 Wireless Keyboard", aliases=["logitech keyboard", "wireless keyboard", "logitech k380", "k380", "लॉजिटेक कीबोर्ड", "keyboard"], price=3495, gst=18, stock=40, lead_days=4, supplier="SUP-238", desc="Bluetooth multi-device keyboard, graphite"),
    dict(sku="GFT-2003", name="Logitech M331 Silent Mouse", aliases=["logitech mouse", "silent mouse", "m331", "mouse", "लॉजिटेक माउस"], price=1295, gst=18, stock=55, lead_days=4, supplier="SUP-238", desc="Silent wireless mouse"),
    dict(sku="GFT-3001", name="Seasonal Flower Bouquet (Medium)", aliases=["flower bouquet", "bouquet", "phool bouquet", "फूलों का बुके", "gerbera bouquet"], price=650, gst=5, stock=100, lead_days=1, supplier="SUP-117", desc="Mixed seasonal flowers, medium wrap"),
    dict(sku="GFT-3002", name="Premium Rose Bouquet", aliases=["rose bouquet", "roses", "gulab bouquet", "गुलाब बुके"], price=1200, gst=5, stock=60, lead_days=1, supplier="SUP-117", desc="24 red roses, premium wrap"),
    dict(sku="GFT-4001", name="Graffiti Wall Decor Panel", aliases=["graffiti panel", "wall panel", "grafitti panel", "decor panel"], price=1500, gst=18, stock=30, lead_days=6, supplier="SUP-310", desc="Hand-painted graffiti MDF panel, 2x2 ft"),
    dict(sku="GFT-4002", name="Decorative Graffiti Canvas", aliases=["graffiti canvas", "canvas art"], price=2200, gst=18, stock=20, lead_days=7, supplier="SUP-311", desc="Stretched canvas graffiti art, 18x24 in"),
    dict(sku="GFT-5001", name="Custom Logo Greeting Card", aliases=["logo card", "greeting card", "printed card"], price=60, gst=12, stock=2000, lead_days=3, supplier="SUP-163", desc="Printed card with company logo"),
    dict(sku="GFT-5002", name="Gift Wrap & Ribbon Kit", aliases=["gift wrap", "ribbon"], price=120, gst=12, stock=900, lead_days=1, supplier="SUP-101", desc="Wrap sheet, ribbon, tag"),
    dict(sku="GFT-5003", name="Rigid Gift Box (Empty, Large)", aliases=["empty box", "rigid box", "large box"], price=210, gst=12, stock=700, lead_days=2, supplier="SUP-101", desc="Magnetic closure rigid box"),
]

CUSTOMERS = [
    dict(id="CUST-001", name="Zenith Pharma Pvt Ltd", aliases=["zenith", "zenith pharma", "ज़ेनिथ फार्मा"], phones=["+91 98200 11111", "+91 98200 11112"], city="Pune",
         gstin=gstin("27", "AAECZ8890N"), credit_limit=500000, outstanding=120000, preferred_lang="hi", contact="Rohit"),
    dict(id="CUST-002", name="Aarav Fintech Solutions", aliases=["aarav", "aarav fintech"], phones=["+91 98190 22222"], city="Mumbai",
         gstin=gstin("27", "AAGCA1123P"), credit_limit=200000, outstanding=185000, preferred_lang="en", contact="Neha"),
    dict(id="CUST-003", name="Kaveri Textiles Ltd", aliases=["kaveri", "kaveri textiles"], phones=["+91 99870 33333"], city="Surat",
         gstin=gstin("24", "AAACK4411J"), credit_limit=300000, outstanding=0, preferred_lang="hi", contact="Mahesh"),
    dict(id="CUST-004", name="BluePeak Software Pvt Ltd", aliases=["bluepeak", "blue peak"], phones=["+91 98450 44444"], city="Bengaluru",
         gstin=gstin("29", "AABCB7712F"), credit_limit=400000, outstanding=60000, preferred_lang="en", contact="Anita"),
]

# Purchase orders raised by Koffee-with-Karan-hamper to its suppliers (the left side of the three-way match)
POS = [
    dict(po="PO-7741", supplier="SUP-238", date="2026-10-05", items=[dict(sku="GFT-2001", qty=20, rate=3495)], delivery="2026-10-14"),
    dict(po="PO-7752", supplier="SUP-117", date="2026-10-07", items=[dict(sku="GFT-3002", qty=25, rate=650), dict(sku="GFT-3001", qty=10, rate=420)], delivery="2026-10-12"),
]

COMPANY = dict(name="Sankalp Gifting Co Pvt Ltd", gstin=gstin("27", "AAKCS5560E"), city="Pune")

(MAS / "suppliers.json").write_text(json.dumps(SUPPLIERS, ensure_ascii=False, indent=2))
(MAS / "catalogue.json").write_text(json.dumps(CATALOGUE, ensure_ascii=False, indent=2))
(MAS / "customers.json").write_text(json.dumps(CUSTOMERS, ensure_ascii=False, indent=2))
(MAS / "purchase_orders.json").write_text(json.dumps(POS, ensure_ascii=False, indent=2))
(MAS / "company.json").write_text(json.dumps(COMPANY, indent=2))

# Payment ledger / UPI export (also dropped into the inbox as a bank export)
LEDGER = [
    ["2026-10-06", "UPI/CR/628100123456/ZENITH PHARMA PVT/HDFC", "628100123456", "", "100000.00"],
    ["2026-10-08", "UPI/DR/628277001122/TECHMART PERIPH/HDFC", "628277001122", "40000.00", ""],
    ["2026-10-09", "UPI/DR/628288334455/SAI PHOOL WALA/AXIS", "628288334455", "8000.00", ""],
    ["2026-10-10", "UPI/DR/628299556677/G DECOR PUNE/ICICI", "628299556677", "4800.00", ""],
    ["2026-10-10", "UPI/CR/628100998877/BLUEPEAK SOFTWARE/ICICI", "628100998877", "", "60000.00"],
    ["2026-10-11", "NEFT/CR/N284100123/KAVERI TEXTILES/SBI", "N284100123", "", "150000.00"],
]
with open(INB / "06_bank_upi_export.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["Date", "Narration", "Ref No", "Debit", "Credit"])
    w.writerows(LEDGER)
shutil.copy(INB / "06_bank_upi_export.csv", MAS / "payment_ledger.csv")

# ------------------------------------------------------------------ inbox: WhatsApp text
(INB / "01_zenith_text.txt").write_text(
    "[06/10/26, 10:14 am] +91 98200 11111: Namaste bhaiya, Zenith Pharma se Rohit bol raha hu. "
    "Diwali ke liye 50 Premium Diwali Box chahiye, 28 Oct tak Pune office me bhej dena. "
    "Logo wala card bhi lagana. Advance 1,00,000 UPI se bhej diya hai, UTR 628100123456.\n",
    encoding="utf-8")
(INB / "01_zenith_text.meta.json").write_text(json.dumps({"channel": "whatsapp", "note": "Hinglish text order with advance payment"}))

(INB / "07_aarav_text.txt").write_text(
    "[09/10/26, 04:41 pm] +91 98190 22222: Hi, this is Neha from Aarav Fintech. We need 200 Royal Diwali Hamper "
    "delivered to our Mumbai office by 20 Oct. Please bill on credit as usual.\n", encoding="utf-8")
(INB / "07_aarav_text.meta.json").write_text(json.dumps({"channel": "whatsapp", "note": "English order that breaches credit and stock"}))

# ------------------------------------------------------------------ inbox: Hindi voice note (espeak-ng; swap in a real recording)
VOICE_TEXT = "ज़ेनिथ फार्मा से रोहित बोल रहा हूँ। बीस लॉजिटेक कीबोर्ड और पाँच फूलों के बुके भी जोड़ दीजिए।"
if shutil.which("espeak-ng"):
    subprocess.run(["espeak-ng", "-v", "hi", "-s", "150", "-w", str(INB / "02_zenith_voice.wav"), VOICE_TEXT], check=True)
else:
    print("espeak-ng not found: drop a real Hindi voice note at data/inbox/02_zenith_voice.(wav|ogg|mp3)")
(INB / "02_zenith_voice.meta.json").write_text(json.dumps({"channel": "whatsapp-voice", "sender_phone": "+91 98200 11111", "note": "Hindi voice note adding items"}))

# ------------------------------------------------------------------ inbox: PDFs and handwritten bill
from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

sup = {s["id"]: s for s in SUPPLIERS}


def gst_invoice_pdf(path: Path) -> None:
    s = sup["SUP-238"]
    c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4
    c.setFont("Helvetica-Bold", 16); c.drawString(40, H - 50, "TAX INVOICE")
    c.setFont("Helvetica", 10)
    y = H - 75
    for line in [s["name"], "Plot 14, Hinjewadi Phase 2, Pune 411057", f"GSTIN: {s['gstin']}   |   State: 27 Maharashtra", f"Phone: {s['phone']}   UPI: {s['upi']}"]:
        c.drawString(40, y, line); y -= 14
    c.drawString(360, H - 75, "Invoice No: TM/26-27/0412"); c.drawString(360, H - 89, "Invoice Date: 09/10/2026")
    c.drawString(360, H - 103, "PO Ref: PO-7741"); c.drawString(360, H - 117, "Delivery Date: 14/10/2026")
    y -= 14
    c.setFont("Helvetica-Bold", 10); c.drawString(40, y, "Bill To / Ship To:"); y -= 14
    c.setFont("Helvetica", 10)
    for line in [COMPANY["name"], "Baner Road, Pune 411045", f"GSTIN: {COMPANY['gstin']}", "Attn: Receiving, Sankalp Gifting warehouse"]:
        c.drawString(40, y, line); y -= 14
    y -= 16
    hdr = ["#", "Item Code", "Description", "HSN", "Qty", "Rate", "Taxable", "GST%", "GST Amt"]
    xs = [40, 62, 130, 285, 340, 372, 425, 485, 525]
    c.setFont("Helvetica-Bold", 9)
    for x, h in zip(xs, hdr):
        c.drawString(x, y, h)
    c.line(40, y - 4, 570, y - 4); y -= 18
    c.setFont("Helvetica", 9)
    row = ["1", "LGT-K380-GR", "Logitech K380 Wireless Keyboard", "84716060", "20", "3495.00", "69900.00", "18", "12582.00"]
    for x, v in zip(xs, row):
        c.drawString(x, y, v)
    y -= 30
    c.line(40, y + 14, 570, y + 14)
    for label, val in [("Taxable value", "69,900.00"), ("CGST 9%", "6,291.00"), ("SGST 9%", "6,291.00"), ("Grand Total (INR)", "82,482.00")]:
        c.setFont("Helvetica-Bold" if "Total" in label else "Helvetica", 10)
        c.drawString(380, y, label); c.drawRightString(560, y, val); y -= 14
    y -= 10
    c.setFont("Helvetica", 9)
    c.drawString(40, y, "Payment terms: 15 days. Advance received: INR 40,000 via UPI, ref 628277001122."); y -= 12
    c.drawString(40, y, "Bank: HDFC Bank A/C 50200012345678 IFSC HDFC0000123. This is a computer generated invoice.")
    c.save()


def flower_bill_pdf(path: Path) -> None:
    """Unstructured: free-flowing lines, mixed Hindi-English, no table."""
    s = sup["SUP-117"]
    c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont("Deva", "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf"))
    c.setFont("Deva", 20); c.drawString(60, H - 70, "साई फूल वाला  |  Sai Phool Wala")
    c.setFont("Helvetica-Oblique", 11); c.drawString(60, H - 90, "Fresh flowers - bouquets - decoration   Shop 4, Laxmi Road, Pune")
    lines = [
        f"GSTIN {s['gstin']}    Ph {s['phone']}",
        "",
        "Bill no. 0087            dt 11/10/26",
        "To: Sankalp Gifting Co (Baner)",
        "",
        "Rose bouquet premium  25 pcs  @ 650  = 16,250",
        "Gerbera mix bouquet   10 pcs  @ 420  =  4,200",
        "Delivery / tempo charges             =    300",
        "",
        "Total 20,750  (GST 5% included, Rs 988)",
        "Delivered 12 Oct 2026 morning to Baner godown",
        "Paid 8,000 on UPI ref 628288334455, baki 12,750",
        "UPI: saiphool@okaxis       Dhanyavad!",
    ]
    c.setFont("Helvetica", 12)
    y = H - 130
    for ln in lines:
        c.drawString(60, y, ln); y -= 20
    c.save()


def kachha_bill_png(path: Path) -> None:
    import font_amatic_sc  # pip install font-amatic-sc

    fdir = Path(font_amatic_sc.__file__).parent / "files"
    ttf = next(fdir.glob("*Bold*.ttf"), None) or next(fdir.glob("*.ttf"))
    base = Image.new("RGB", (900, 1100), (244, 238, 220))
    d = ImageDraw.Draw(base)
    for yy in range(120, 1100, 54):  # ruled paper
        d.line([(30, yy), (870, yy)], fill=(190, 205, 225), width=1)
    d.line([(90, 0), (90, 1100)], fill=(220, 150, 150), width=2)
    f = ImageFont.truetype(str(ttf), 46)
    lines = [
        (110, 70, "Graffiti vendor - kachha bill"),
        (110, 130, "Date 10-10-26"),
        (110, 200, "Sankalp Gifting Pune"),
        (110, 290, "Wall panel (graffiti) 4 x 1200 = 4800"),
        (110, 360, "Delivery  -  0"),
        (110, 450, "Total  4800/-"),
        (110, 520, "Cash / UPI mil gaya"),
        (600, 600, "- sign"),
    ]
    for x, y, t in lines:
        layer = Image.new("RGBA", (900, 90), (0, 0, 0, 0))
        ImageDraw.Draw(layer).text((6, 8), t, font=f, fill=(25, 35, 120, 255))
        layer = layer.rotate(random.uniform(-2.0, 2.0), resample=Image.BICUBIC, expand=False)
        base.paste(layer, (x + random.randint(-4, 4), y), layer)
    base = base.filter(ImageFilter.GaussianBlur(0.8))
    base.save(path)


gst_invoice_pdf(INB / "03_techmart_gst_invoice.pdf")
flower_bill_pdf(INB / "04_flower_wala_bill.pdf")
kachha_bill_png(INB / "05_graffiti_kachha_bill.png")
(INB / "04_flower_wala_bill.meta.json").write_text(json.dumps({"channel": "whatsapp-pdf", "forwarded_note": "flower wala bill forward kar raha hu, check kar lo"}))
(INB / "05_graffiti_kachha_bill.meta.json").write_text(json.dumps({"channel": "whatsapp-photo", "forwarded_note": "grafitti vendor ne ye bill diya hai"}))
(INB / "03_techmart_gst_invoice.meta.json").write_text(json.dumps({"channel": "email-pdf"}))
(INB / "06_bank_upi_export.meta.json").write_text(json.dumps({"channel": "bank-export"}))
print("masters:", len(SUPPLIERS), "suppliers,", len(CATALOGUE), "SKUs,", len(CUSTOMERS), "customers")
print("inbox:", *sorted(p.name for p in INB.glob("*") if not p.name.endswith(".meta.json")), sep="\n  ")
