"""Monthly portfolio disclosures straight from the fund houses (backup for the open archive).

SEBI requires every fund house to publish each scheme's month-end portfolio on its own website
within ~10 days. This module downloads those files from each fund house's public disclosure page
or the public endpoint that page uses, identifying itself honestly, and reads them with one
generic parser. Fund houses whose websites refuse automated requests are not fetched.

* ``SOURCES``       — how to find a month's files for each supported fund house
* ``month_files``   — download a fund house's files for one month-end
* ``parse_file``    — every holdings table in an .xlsx / .xls / .zip, as (title, DataFrame)
* ``match_blocks``  — pick the table of each tracked fund (by category: small / mid / flexi cap)

Rows come out in the same shape as ``mf.portfolio``: holding_type, instrument, isin, industry,
section, quantity, value_cr, pct_nav (percent).
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date
from urllib.parse import urljoin

import pandas as pd

from . import mf

TIMEOUT = 90
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]


# ----------------------------------------------------------------------------- fetching
def _get(url: str, data: dict | None = None) -> bytes | None:
    import urllib.parse
    import urllib.request
    try:
        body = urllib.parse.urlencode(data).encode() if data else None
        url = urllib.parse.quote(url, safe=":/?&=%#,+;@!$'()*~")     # links sometimes contain raw spaces
        req = urllib.request.Request(url, data=body, headers=mf._HEADERS)
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=mf.nse._ssl_context()) as r:
            return r.read()
    except Exception:
        return None


def _month_re(m: pd.Timestamp) -> re.Pattern:
    """Matches a file name / link for month-end `m` in the ways fund houses write it:
    november-2026, 30-Nov-26, November_30_2026, Nov 30 2026, 30th-november-2026, 30.11.2026."""
    full, abbr, yy, yyyy = MONTHS[m.month - 1], MONTHS[m.month - 1][:3], f"{m.year % 100:02d}", str(m.year)
    d, mm = m.day, f"{m.month:02d}"
    sep = r"(?:[\s_\-.,]|%20)*"
    pats = [rf"(?<![a-z])(?:{full}|{abbr}){sep}(?:{d}(?:st|nd|rd|th)?{sep})?(?:{yyyy}|{yy})(?!\d)",
            rf"(?<!\d){d}(?:st|nd|rd|th)?{sep}(?:{full}|{abbr}){sep}(?:{yyyy}|{yy})(?!\d)",
            rf"(?<!\d){d}{sep}{mm}{sep}(?:{yyyy}|{yy})(?!\d)", rf"(?<!\d){yyyy}{sep}{mm}{sep}{d}(?!\d)"]
    return re.compile("|".join(pats), re.I)


def _page_links(page: str, m: pd.Timestamp, include: str, exclude: str) -> list[str]:
    raw = _get(page)
    if not raw:
        return []
    html = raw.decode("utf-8", "ignore")
    links = re.findall(r'(?:href|src|data-href)\s*=\s*["\']([^"\']+\.(?:xlsx?|zip)(?:\?[^"\']*)?)["\']', html, re.I)
    month = _month_re(m)
    out = []
    for link in dict.fromkeys(links):
        name = re.sub(r"%20", " ", link.rsplit("/", 1)[-1].split("?")[0])
        if month.search(name) and re.search(include, name, re.I) and not re.search(exclude, name, re.I):
            out.append(urljoin(page, link.replace("&amp;", "&")))
    return out


def _sbi(m: pd.Timestamp) -> list[str]:
    raw = _get("https://www.sbimf.com/ajaxcall/CMS/GetSchemePortfolioSheets",
               {"FundId": "0", "PSYear": str(m.year), "PSMonth": MONTHS[m.month - 1].title(), "PSFrequency": "Monthly"})
    html = raw.decode("utf-8", "ignore") if raw else ""
    links = re.findall(r'href\s*=\s*["\']([^"\']+\.xlsx?(?:\?[^"\']*)?)["\']', html, re.I)
    return [urljoin("https://www.sbimf.com/", l.replace("&amp;", "&").replace("&#39;", "'")) for l in dict.fromkeys(links)]


def _uti(m: pd.Timestamp) -> list[str]:
    import json
    raw = _get(f"https://www.utimf.com/api/get-consolidate-portfolio-disclosure?year={m.year}&month={MONTHS[m.month - 1].title()}")
    try:
        rows = json.loads(raw).get("rows", []) if raw else []
    except ValueError:
        rows = []
    return [r.get("url") or r.get("doc") for r in rows if (r.get("url") or r.get("doc"))]


def _post_json(url: str, payload, headers: dict | None = None):
    """POST a JSON (or raw string) body; parsed JSON response, or None."""
    import json
    import urllib.request
    try:
        body = payload if isinstance(payload, str) else json.dumps(payload)
        req = urllib.request.Request(url, data=body.encode(), method="POST",
                                     headers={**mf._HEADERS, "Content-Type": "application/json",
                                              "Accept": "application/json", **(headers or {})})
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=mf.nse._ssl_context()) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _icici(m: pd.Timestamp) -> list[str]:
    import uuid
    month, urls = _month_re(m), []
    for page in range(1, 6):          # newest first; the month-end pack is on the first page or two
        d = _post_json("https://apps.digital.icicipruamc.com/nms/v1/downloads/files",
                       {"categoryId": "26a073d7-08d2-4a95-95fa-f83a4ee51e40", "schemeCategory": "", "userType": "Investor",
                        "fileType": "All", "page": str(page), "size": "50", "filter": [], "categoryName": "OTHERS"},
                       {"env": "api", "requestAPIId": str(uuid.uuid4())})
        data = ((d or {}).get("success") or {}).get("data") or {}
        for f in data.get("files") or []:
            t = f.get("title")
            title = (t.get("text") or t.get("code") or "") if isinstance(t, dict) else str(t or "")
            url = str(f.get("url") or "").strip()
            if url and re.search(r"monthly portfolio", title, re.I) and month.search(title):
                url = url if url.startswith("http") else urljoin("https://www.icicipruamc.com/", url.lstrip("/"))
                urls.append(url.replace("://www.icicipruamc.com/downloads/", "://www.icicipruamc.com/blob/downloads/").replace(" ", "%20"))
        if urls or not data.get("isNext"):
            break
    return urls


def _quant(m: pd.Timestamp) -> list[str]:
    d = _post_json("https://quantmutual.com/statutorydisclosures.aspx/displaydisclouser",
                   f"{{id:'{m.year}',cat:'MONTHLY PORTFOLIO'}}")
    html = (d or {}).get("d") or ""
    links = re.findall(r"href=['\"]([^'\"]+\.xlsx?)['\"]", html, re.I)
    # quant's file names are loose (e.g. October 2026 was published as "..._30102026"): match month + year
    full, abbr = MONTHS[m.month - 1], MONTHS[m.month - 1][:3]
    loose = re.compile(rf"(?<!\d)\d{{2}}{m.month:02d}{m.year}(?!\d)|(?<![a-z])(?:{full}|{abbr}|sept)[a-z]*[_\-\s]*(?:\d{{2}}[_\-\s]*)?"
                       rf"(?:\d{{2}}{m.month:02d})?(?:{m.year}|{m.year % 100:02d})(?!\d)", re.I)
    return [urljoin("https://quantmutual.com/", l) for l in dict.fromkeys(links) if loose.search(l.rsplit("/", 1)[-1])]


def _axis(m: pd.Timestamp) -> list[str]:
    import uuid
    bid = str(uuid.uuid4())
    tok = _post_json("https://www.axismf.com/cms/token", {}, {"browser-id": bid}) or {}
    token = (tok.get("data") or {}).get("token") or tok.get("token")
    if not token:
        return []
    token = token if str(token).lower().startswith("bearer") else f"Bearer {token}"
    d = _post_json("https://www.axismf.com/cms/get-scheme-documents",
                   {"sdType": "yearMonthSchemeDocs", "sdID": "sdMonthSchemePortfolio", "year": str(m.year),
                    "month": MONTHS[m.month - 1].title(), "schemeCode": "Consolidated"},
                   {"browser-id": bid, "authorization": token}) or {}
    out = []
    for doc in (d.get("data") or {}).get("documentList") or []:
        name = str(doc.get("documentName") or doc.get("docName") or "")
        url = doc.get("docuementURL") or doc.get("documentURL")
        if url and re.match(r"monthly portfolio", name, re.I) and _month_re(m).search(name):
            out.append(url)
    return out


def _get_json(url: str):
    import json
    raw = _get(url)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _franklin(m: pd.Timestamp) -> list[str]:
    d = _get_json("https://www.franklintempletonindia.com/api/literature/v1/responseLitJson?type=report") or {}
    for item in d.get("FirstDropDown") or []:
        if item.get("id") == "MONTHLY-PORTFOLIO-DSCLR":
            hrefs = [str(r.get("literatureHref") or "") for r in (item.get("dataRecords") or {}).get("linkdata") or []]
            return [h if h.startswith("http") else "https://www.franklintempletonindia.com/download/" + h.lstrip("/")
                    for h in hrefs if h]
    return []


def _invesco(m: pd.Timestamp) -> list[str]:
    rows = _get_json(f"https://invescomutualfund.com/api/CompleteMonthlyHoldings?year={m.year}&classification=equity") or []
    field = MONTHS[m.month - 1][:3].title() + "Url"
    return [r[field] for r in rows if isinstance(r, dict) and r.get(field)]


def _motilal(m: pd.Timestamp) -> list[str]:
    d = _get_json("https://www.motilaloswalmf.com/content/aem-cloud-dept-backend-motilal-oswal/api/search-documents.json"
                  "?year=&category=month%20end%20portfolio&month=&type=mf") or {}
    month = re.compile(rf"scheme portfolio details\s+{MONTHS[m.month - 1]}\s*{m.year}", re.I)   # Oct 2026 was "October 20261"
    return ["https://www.motilaloswalmf.com" + str(r.get("path")) for r in d.get("results") or []
            if month.search(str(r.get("path")))]


def _absl(m: pd.Timestamp) -> list[str]:
    from urllib.parse import urlencode
    q = urlencode({"id": "3ccab227-9de5-4494-b78d-2b4f7c0c054a", "month": "March", "year": str(m.year),
                   "ctype": "/sitecore/content/Root/BSL/Library/Lists/FAQ/Customer Types/Individual"})
    d = _get_json(f"https://mutualfund.adityabirlacapital.com/postlogin/CustomApi/Resources/FactsheetAccordionById?{q}") or {}
    # the CDN host behind the links often doesn't resolve; the main site serves the same path
    return [str(r.get("pdfUrl")).replace("://abcscprod.azureedge.net/", "://mutualfund.adityabirlacapital.com/")
            for r in d.get("AccordionList") or []
            if r.get("pdfUrl") and re.search(r"monthly", str(r.get("ResourceLink")), re.I)]


MONTHLY = r"month"
NOT_MONTHLY = r"fortnight|half|annual|risk|debt|factsheet|\bter\b|yield|potential"

# fund house (as AMFI / mfapi names it) → how to list a month's files.
# File names that clearly belong to one scheme are filtered by category keyword before download.
SOURCES: dict[str, dict] = {
    "sbi": {"match": r"^SBI ", "list": _sbi},
    "uti": {"match": r"^UTI ", "list": _uti},
    "icici": {"match": r"^ICICI", "list": _icici},
    "quant": {"match": r"^quant ", "list": _quant, "own_dates": True},
    "axis": {"match": r"^Axis ", "list": _axis},
    "franklin": {"match": r"^Franklin", "list": _franklin},
    "invesco": {"match": r"^Invesco", "list": _invesco, "own_dates": True},    # one link per month field
    "motilal": {"match": r"^Motilal", "list": _motilal, "own_dates": True},
    "absl": {"match": r"^Aditya Birla", "list": _absl},
    "dsp": {"match": r"^DSP ", "page": "https://www.dspim.com/about-us/mandatory-disclosure/portfolio-disclosures",
            "include": r"month-?end", "exclude": NOT_MONTHLY},
    "nippon": {"match": r"^Nippon", "page": "https://mf.nipponindiaim.com/investor-service/downloads/factsheet-portfolio-and-other-disclosures",
               "include": r"MONTHLY-PORTFOLIO", "exclude": NOT_MONTHLY},
    "ppfas": {"match": r"^PPFAS|Parag", "page": "https://amc.ppfas.com/downloads/portfolio-disclosure/",
              "include": r"PPFCF_.*Monthly_Portfolio", "exclude": NOT_MONTHLY},
    "helios": {"match": r"^Helios", "page": "https://www.heliosmf.in/portfolio-disclosure/",
               "include": MONTHLY, "exclude": NOT_MONTHLY},
    "groww": {"match": r"^Groww", "page": "https://growwmf.in/statutory-disclosure/portfolio",
              "include": r"Monthly", "exclude": NOT_MONTHLY},
}


def source_for(fund_house: str) -> str | None:
    for key, s in SOURCES.items():
        if re.search(s["match"], fund_house or "", re.I):
            return key
    return None


CATEGORY_RE = {"Small cap": r"small\s*-?\s*cap", "Mid cap": r"mid\s*-?\s*cap", "Flexi cap": r"flexi\s*-?\s*cap"}
NOT_ACTIVE = (r"index|\betf\b|\bfof\b|fund of funds?|nifty|\bbse\b|sensex|passive|large\s*(?:&|and)?\s*mid|"
              r"multi\s*-?\s*cap|momentum|quality|\bvalue\b|\b250\b|\b150\b|segregated")


def _wanted_file(url: str, categories: set[str]) -> bool:
    """Skip a scheme-specific file that obviously belongs to an untracked scheme. Consolidated packs pass."""
    name = re.sub(r"%20|[_\-.]", " ", url.rsplit("/", 1)[-1].split("?")[0]).lower()
    named = re.search(r"\b(fund|cap|etf|fof|index|plan|series|fmp)\b", name) and not re.search(r"\ball\b|schemes|consolidat", name)
    if not named:
        return True
    return any(re.search(CATEGORY_RE[c], name) for c in categories) and not re.search(NOT_ACTIVE, name)


def _wanted_member(name: str, categories: set[str]) -> bool:
    """Inside a zip, skip only files clearly named after one untracked scheme ('… Small Cap Fund.xlsx')."""
    n = re.sub(r"[_\-.]", " ", name.rsplit("/", 1)[-1]).lower()
    if not re.search(r"\bfund\b", n) or re.search(r"\ball\b|schemes|consolidat|portfolio", n):
        return True
    return any(re.search(CATEGORY_RE[c], n) for c in categories) and not re.search(NOT_ACTIVE, n)


def month_files(source: str, m: pd.Timestamp, categories: set[str]) -> list[tuple[str, bytes]]:
    """Download the month-end portfolio files of one fund house. Empty if not published yet."""
    s = SOURCES[source]
    urls = s["list"](m) if "list" in s else _page_links(s["page"], m, s["include"], s["exclude"])
    if "list" in s and not s.get("own_dates"):   # API listings may span months; keep this month's files
        urls = [u for u in urls if _month_re(m).search(re.sub(r"%20", " ", u.rsplit("/", 1)[-1].split("?")[0]))]
    out = []
    for u in dict.fromkeys(urls):
        if not _wanted_file(u, categories):
            continue
        raw = _get(u)
        if raw:
            out.append((u.rsplit("/", 1)[-1].split("?")[0], raw))
    return out


# ----------------------------------------------------------------------------- parsing
def _sheets(name: str, raw: bytes, keep=None):
    """Yield (sheet name, rows as lists) for every sheet of an .xlsx / .xls, recursing into .zip.
    keep(member name) → False skips a file inside a zip (fund houses that zip one file per scheme)."""
    if name.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                for info in z.infolist():
                    if (info.filename.lower().endswith((".xls", ".xlsx", ".xlsm")) and info.file_size < 60_000_000
                            and (keep is None or keep(info.filename))):
                        yield from ((f"{info.filename} › {s}", rows) for s, rows in _sheets(info.filename, z.read(info), keep))
        except zipfile.BadZipFile:
            pass
        return
    try:
        if raw[:4] == b"\xd0\xcf\x11\xe0":                      # legacy .xls (OLE2)
            import xlrd
            book = xlrd.open_workbook(file_contents=raw, on_demand=True)
            for sh in book.sheets():
                yield sh.name, [sh.row_values(i) for i in range(sh.nrows)]
        else:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            for ws in wb.worksheets:
                rows, blank = [], 0
                for r in ws.iter_rows(values_only=True):
                    blank = blank + 1 if all(v in (None, "") for v in r) else 0
                    if blank > 300:            # some files are padded with ~1M formatted empty rows
                        break
                    rows.append(list(r))
                yield ws.title, rows
    except Exception:
        return


ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")
SECTION_HEAD = re.compile(r"equity\s*(?:&|and)\s*equity|listed\s*/?\s*awaiting|awaiting listing|unlisted|^\(?[a-h]\)\s|"
                          r"debt instruments|money market instruments|privately placed|securiti[sz]ed|instruments$", re.I)
CASH_LINE = re.compile(r"treps|repo|net current|receivable|payable|cash|margin|cblo", re.I)
SECTION_TYPES = [  # first match wins; checked against section headings and instrument names
    (r"derivative|futures?\b|options?\b|margin", "derivative"),
    (r"treps|tri-?party|reverse repo|\brepo\b|cblo|money market|treasury bill|t-?bill|commercial paper|"
     r"certificate of deposit|\bcp\b|\bcd\b", "money_market"),
    (r"mutual fund units?|units of|investment in mutual|\betf\b|fund of fund", "fund_unit"),
    (r"debt|bond|debenture|\bncd\b|government securit|g-?sec|state development|\bsdl\b|corporate", "debt"),
    (r"gold|silver|commodit", "commodity"),
    (r"cash|net receivable|net current asset|current assets|receivables|payables", "cash"),
    (r"equity|shares|reit|invit|foreign securit|overseas|international|adr|gdr", "equity"),
]


def _text(v) -> str:
    return re.sub(r"\s+", " ", str(v)).strip() if v not in (None, "") else ""


def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("%", "").strip()
    if s in ("", "-", "--", "$", "NIL", "Nil"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    try:
        x = float(s.strip("()$#*^ "))
    except ValueError:
        return None
    return -x if neg else x


def _header(row: list) -> dict | None:
    """Column positions if this row is a holdings-table header (needs ISIN and a % of NAV column)."""
    cells = [_text(c).lower() for c in row]
    isin = [i for i, c in enumerate(cells) if c == "isin" or c.startswith("isin")]
    pct = [i for i, c in enumerate(cells) if "%" in c and re.search(r"nav|aum|net asset|net assets", c)
           or re.search(r"(?:% )?(?:to|of) (?:nav|net assets?|aum)", c)]
    if not isin or not pct:
        return None
    def find(pattern, exclude=None):
        for i, c in enumerate(cells):
            if re.search(pattern, c) and not (exclude and re.search(exclude, c)):
                return i
        return None
    value = find(r"market[\s\-/]*(?:fair[\s\-]*)?value|fair[\s\-]*value|value \(|value\s*rs|amount", exclude=r"%")
    unit_text = cells[value] if value is not None else ""
    scale = 1.0 if re.search(r"crore|\bcr\b", unit_text) else 1e-7 if re.search(r"\(rs\.?\)|in rs\b|rupees|\(inr\)", unit_text) \
        and not re.search(r"lakh|lac", unit_text) else 0.01
    name = find(r"name of (?:the )?instrument|instrument|name of (?:the )?(?:security|issuer)|security name|company|issuer|^name")
    return {"isin": isin[0], "pct": pct[0], "value": value, "scale": scale, "name": name,
            "industry": find(r"industry|rating"), "qty": find(r"quantity|qty|no\.? of shares|units")}


def _title_near(rows: list[list], start: int, stop: int) -> str:
    """Scheme name in the few rows above a header: 'Scheme Name : X', 'SCHEME: X' or a '… Fund' line."""
    texts = [" ".join(_text(c) for c in r if _text(c)) for r in rows[max(stop - 12, start):stop]]
    for t in texts:
        m = re.search(r"scheme(?:\s*name)?\s*[:\-–]\s*(.+)", t, re.I)
        if m and len(m.group(1)) > 3:
            return m.group(1)
    for t in texts:
        if re.search(r"\bfund\b|\bscheme\b|\bplan\b", t, re.I) and not re.search(r"mutual fund\)?$|^mutual fund", t.strip(), re.I):
            return t
    return ""


def _block(rows: list[list], h: dict, start: int, stop: int) -> pd.DataFrame:
    out, section = [], ""
    for r in rows[start:stop]:
        cells = list(r) + [None] * 4
        isin = _text(cells[h["isin"]]).upper().replace(" ", "")
        pct = _num(cells[h["pct"]])
        texts = [_text(c) for c in cells if isinstance(c, str) and _text(c) and not ISIN_RE.match(_text(c).upper())]
        label = (_text(cells[h["name"]]) if h["name"] is not None and isinstance(cells[h["name"]], str) else "") \
            or (texts[0] if texts else "")
        shifted = None
        if pct is None and not ISIN_RE.match(isin) and CASH_LINE.search(label) and not re.search(r"\btotal\b", label, re.I):
            nums = [_num(c) for c in cells if not isinstance(c, str) and _num(c) is not None]
            if len(nums) >= 2 and abs(nums[-1]) <= 100:  # e.g. Franklin: "Call, Cash & Other Assets" in merged cells
                pct, shifted = nums[-1], nums[-2]
        if pct is None:
            if texts and not any(_num(c) is not None for c in cells if not isinstance(c, str)):
                section = " ".join(texts)[:120]
            continue
        if re.search(r"grand total|^net assets|total net assets|net asset value", label, re.I) and out:
            break                                    # end of the portfolio; notes and other tables follow
        if re.search(r"\btotal\b|sub-?total", label, re.I) or not label or abs(pct) > 100:
            continue
        if not ISIN_RE.match(isin) and SECTION_HEAD.search(label) and not CASH_LINE.search(label):
            section = label[:120]                    # a section heading that also shows its subtotal
            continue
        kind = next((t for p, t in SECTION_TYPES if re.search(p, label, re.I)), None) if not ISIN_RE.match(isin) else None
        sec_kind = next((t for p, t in SECTION_TYPES if re.search(p, section, re.I)), None)
        if ISIN_RE.match(isin):
            if isin.startswith("INF"):
                kind = "fund_unit"
            elif re.search(r"futures?|options?", label, re.I):
                kind = "derivative"
            else:
                kind = sec_kind or "equity"
                if kind in ("cash",):
                    kind = "money_market"
        kind = kind or sec_kind or "cash"
        value = shifted if shifted is not None else (_num(cells[h["value"]]) if h["value"] is not None else None)
        out.append({"holding_type": kind, "instrument": label, "isin": isin if ISIN_RE.match(isin) else None,
                    "industry": _text(cells[h["industry"]]) if h["industry"] is not None else None or None,
                    "section": section, "quantity": _num(cells[h["qty"]]) if h["qty"] is not None else None,
                    "value_cr": value * h["scale"] if value is not None else None, "pct_nav": pct})
    df = pd.DataFrame(out, columns=["holding_type", "instrument", "isin", "industry", "section", "quantity", "value_cr", "pct_nav"])
    if not df.empty and df.loc[df["isin"].notna(), "pct_nav"].sum() <= 1.5 and df["pct_nav"].abs().max() <= 1.0:
        df["pct_nav"] = df["pct_nav"] * 100                   # file gives fractions, not percent
    df["industry"] = df["industry"].replace("", None)
    return df


def parse_file(name: str, raw: bytes, keep=None) -> list[tuple[str, pd.DataFrame]]:
    """Every holdings table in a disclosure file, as (context title, rows)."""
    out = []
    for sheet, rows in _sheets(name, raw, keep):
        heads = [(i, h) for i, r in enumerate(rows) if (h := _header(r))]
        for k, (i, h) in enumerate(heads):
            stop = heads[k + 1][0] - 1 if k + 1 < len(heads) else len(rows)
            prev_stop = heads[k - 1][0] + 1 if k else 0
            df = _block(rows, h, i + 1, stop)
            if df.empty or df["isin"].notna().sum() < 3:
                continue
            title = _title_near(rows, prev_stop, i)
            out.append((f"{title} | {sheet} | {name}", df))
    return out


def _scheme_name(text: str) -> str:
    """'RLMF200 NIPPON INDIA SMALL CAP FUND (An open-ended … small cap stocks) Index' → the bare scheme name:
    drops SEBI's category description in brackets and 'Index' / 'Back to Index' navigation links."""
    t = re.sub(r"\(.*?(?:\)|$)", " ", text)
    t = re.sub(r"\b(?:back to )?index\s*$", "", t.strip(), flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def match_blocks(blocks: list[tuple[str, pd.DataFrame]], wanted: dict[str, str]) -> dict[str, pd.DataFrame]:
    """wanted: amfi → category. Picks, per fund, the table whose title names that category (and is not an
    index / ETF / other-category scheme); several candidates → the one with the most equity rows."""
    found = {}
    for amfi, cat in wanted.items():
        pat = CATEGORY_RE.get(cat)
        if not pat:
            continue
        best = None
        for title, df in blocks:
            head = _scheme_name(title.split(" | ")[0])
            text = head if re.search(pat, head, re.I) else _scheme_name(title)
            if re.search(pat, text, re.I) and not re.search(NOT_ACTIVE, text, re.I):
                n = int((df["holding_type"] == "equity").sum())
                if best is None or n > best[0]:
                    best = (n, df)
        if best and best[0] >= 10 and 80 <= best[1]["pct_nav"].sum() <= 120:
            found[amfi] = best[1].reset_index(drop=True)
    return found


def fetch_month(source: str, m: pd.Timestamp, wanted: dict[str, str]) -> dict[str, pd.DataFrame]:
    """amfi → holdings for one fund house and month-end, for the funds in `wanted` (amfi → category)."""
    blocks, cats = [], set(wanted.values())
    for name, raw in month_files(source, m, cats):
        blocks += parse_file(name, raw, keep=lambda member: _wanted_member(member, cats))
    return match_blocks(blocks, wanted)


def due_month_ends(n: int, today: date | None = None, grace_days: int = 12) -> list[pd.Timestamp]:
    """The last n month-ends whose disclosures should be public by `today`, newest first."""
    t = pd.Timestamp(today or date.today())
    m = (t - pd.Timedelta(days=grace_days)) + pd.offsets.MonthEnd(0)
    if m + pd.Timedelta(days=grace_days) > t:
        m -= pd.offsets.MonthEnd(1)
    return [(m - pd.offsets.MonthEnd(k)).normalize() for k in range(n)]
