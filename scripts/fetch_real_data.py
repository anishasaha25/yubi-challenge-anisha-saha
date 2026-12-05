"""Rebuild data/real/ from official public sources (needs network; the engine and tests do not).

Sources
-------
1. US Treasury auctions: TreasuryDirect securities API (documented public web API)
   https://www.treasurydirect.gov/TA_WS/securities/search?format=json&type=Note|Bond
   Kept: fixed-rate, semi-annual Notes and Bonds auctioned from 2004-09-29 (the
   first auction with a 6-decimal price), with a published high yield and price.
2. US Treasury daily par yield curve (CSV download from home.treasury.gov).
3. Reserve Bank of India press releases (public pages on rbi.org.in):
   "Auction of Government of India Dated Securities" (repayment and settlement
   dates) and "Government Stock - (Full) Auction Results" (cut-off and weighted
   average price / yield). The curated list of press-release ids is below; every
   number in data/real/rbi_gsec_auctions.json is parsed from those pages.

Usage:  uv run python scripts/fetch_real_data.py
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "data" / "real"
TD_API = "https://www.treasurydirect.gov/TA_WS/securities/search?format=json&type={t}"
PAR_CSV = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
    "{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv"
)
RBI_PR = "https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid={prid}"
RBI_ANNOUNCEMENTS = [60695, 60872, 63197, 63330, 63539, 63730, 64029, 64083]
RBI_RESULTS = [60899, 63227, 63368, 63775, 64055, 64056, 64121, 64122]
FIRST_SIX_DECIMAL_AUCTION = "2004-09-29"
MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2}, \d{4}"
SEC = r"(New GS \d{4}|\d+\.\d+% (?:GOI SGrB|GS) \d{4})"


def get(url: str) -> bytes:
    """HTTPS GET with certificate verification always on.

    Python's bundled CA store can miss certificates that the operating system
    trusts (e.g. a corporate TLS proxy). In that case fall back to curl, which
    verifies against the system trust store. Verification is never disabled.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "bondengine-data-fetch/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except urllib.error.URLError as exc:
        if "CERTIFICATE_VERIFY_FAILED" not in str(exc):
            raise
    import subprocess

    return subprocess.run(
        ["curl", "-sSfL", "--max-time", "120", "-A", "bondengine-data-fetch/1.0", url],
        check=True,
        capture_output=True,
    ).stdout


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def iso(s: str) -> str:
    s = s.replace(".", "")
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(s)


def page_text(raw: bytes) -> str:
    s = raw.decode("utf-8", "ignore")
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", s, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"[ \t\r\xa0]+", " ", t)
    i = t.find("Date :")
    j = t.find("Press Release:", i)
    return re.sub(r"\s+", " ", t[i : j + 40])


def fetch_treasury(now: str) -> dict:
    records, provenance = [], []
    for t in ("Note", "Bond"):
        url = TD_API.format(t=t)
        raw = get(url)
        provenance.append({"url": url, "sha256": sha(raw), "bytes": len(raw)})
        for r in json.loads(raw):
            if not (r.get("highYield") and r.get("highPrice")):
                continue
            if r.get("inflationProtected") == "Yes" or r.get("floatingRate") == "Yes":
                continue
            if r.get("frequencyOfInterestPayments") != "Semi-Annual":
                continue
            auction = r["competitiveAuctionCloseDate"][:10]
            if auction < FIRST_SIX_DECIMAL_AUCTION:
                continue
            records.append(
                {
                    "cusip": r["cusip"],
                    "security_type": r["securityType"],
                    "security_term": r["securityTerm"],
                    "auction_date": auction,
                    "issue_date": r["issueDate"][:10],
                    "dated_date": r["datedDate"][:10],
                    "maturity_date": r["maturityDate"][:10],
                    "interest_rate_pct": r["interestRate"],
                    "high_yield_pct": r["highYield"],
                    "high_price": r["highPrice"],
                    "first_interest_payment": r["firstInterestPaymentLength"] or "Normal",
                    "reopening": r["reopening"],
                }
            )
    records.sort(key=lambda x: (x["auction_date"], x["cusip"]))
    return {
        "source": "US Department of the Treasury, TreasuryDirect securities API",
        "retrieved_utc": now,
        "filter": f"fixed-rate semi-annual Notes and Bonds auctioned on or after {FIRST_SIX_DECIMAL_AUCTION}",
        "provenance": provenance,
        "records": records,
    }


def fetch_par_curve(year: int) -> tuple[bytes, dict]:
    url = PAR_CSV.format(y=year)
    raw = get(url)
    return raw, {"url": url, "sha256": sha(raw), "bytes": len(raw)}


def fetch_rbi(now: str) -> dict:
    pages, ann, results = [], {}, []
    for prid in RBI_ANNOUNCEMENTS + RBI_RESULTS:
        url = RBI_PR.format(prid=prid)
        raw = get(url)
        time.sleep(0.5)
        t = page_text(raw)
        pages.append({"prid": prid, "url": url, "sha256": sha(raw), "title": t[:110]})
        if prid in RBI_ANNOUNCEMENTS:
            body = re.search(r"Settlement Date(.*?)Total", t).group(1)
            d = re.search(r"(" + MON + r") \(\w+\) (" + MON + r") \(\w+\)", body)
            secs = re.findall(r"\d " + SEC + r"(?: [A-Z]+)? (" + MON + r") [\d,]+", body)
            ann[iso(d.group(1))] = {
                "prid": prid,
                "settlement": iso(d.group(2)),
                "securities": {s: iso(m) for s, m in secs},
            }
        else:
            results.append((prid, iso(re.search(r"Date : (" + MON + r")", t).group(1)), t))

    obs, seen = [], set()
    for prid, auction, t in results:
        a = ann[auction]
        secs = re.findall(SEC, t[: t.find("I. Notified")])

        def add(sec, kind, price, ypct, auction=auction, a=a, prid=prid):
            key = (sec, kind, auction)
            if key in seen:
                return
            seen.add(key)
            obs.append(
                {
                    "security_as_published": sec,
                    "kind": kind,
                    "price": price,
                    "yield_pct": ypct,
                    "auction_date": auction,
                    "settlement_date": a["settlement"],
                    "maturity_date": a["securities"][sec],
                    "result_url": RBI_PR.format(prid=prid),
                    "announcement_url": RBI_PR.format(prid=a["prid"]),
                }
            )

        if "Full Auction Results" in t[:120]:
            m = re.search(r"III\. Cut-off price[^0-9]*((?:\d+\.\d+ )+)((?:\(YTM: \d+\.\d+%\) ?)+)", t)
            prices, ys = m.group(1).split(), re.findall(r"YTM: (\d+\.\d+)%", m.group(2))
            w = re.search(r"VI\. Weighted Average Price/Yield ((?:\d+\.\d+ )+)((?:\(WAY: \d+\.\d+%\) ?)+)", t)
            wp = w.group(1).split() if w else []
            wy = re.findall(r"WAY: (\d+\.\d+)%", w.group(2)) if w else []
            for i, s in enumerate(secs):
                add(s, "cut-off", prices[i], ys[i])
                if i < len(wp):
                    add(s, "weighted-average", wp[i], wy[i])
        else:
            cells = re.search(r"Implicit Yield at cut-off (.*?) III\.", t).group(1).split()
            for s, cell in zip(secs, cells, strict=False):
                if "/" in cell:
                    p, y = cell.split("/")
                    add(s, "cut-off", p, y.rstrip("%"))
                else:
                    add(s, "new-issue coupon", None, cell.rstrip("%"))

    # Resolve each security: coupon from its name, or for a new issue from the cut-off yield.
    secs = {}
    for o in obs:
        mat = o["maturity_date"]
        m = re.match(r"(\d+\.\d+)%", o["security_as_published"])
        sec = secs.setdefault(mat, {"maturity_date": mat})
        if m:
            sec["coupon_pct"] = m.group(1)
            sec["name"] = o["security_as_published"]
        elif o["kind"] in ("new-issue coupon",) or (o["kind"] == "cut-off" and o["price"] == "100.00"):
            sec.setdefault("coupon_pct", o["yield_pct"])
    for a in ann.values():
        for s, mat in a["securities"].items():
            if s.startswith("New GS") and mat in secs:
                secs[mat]["issue_date"] = a["settlement"]
                secs[mat]["issue_source"] = RBI_PR.format(prid=a["prid"])
    for s in secs.values():
        s.setdefault("name", f"{float(s['coupon_pct']):.2f}% GS {s['maturity_date'][:4]}")
        s.setdefault("issue_date", None)
    for o in obs:
        o["security"] = secs[o["maturity_date"]]["name"]
    return {
        "source": "Reserve Bank of India press releases (auction announcements and results)",
        "retrieved_utc": now,
        "conventions": "Indian G-Sec: 30/360, semi-annual coupons on the maturity day, semi-annual yield",
        "securities": sorted(secs.values(), key=lambda s: s["maturity_date"]),
        "observations": obs,
        "pages": pages,
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    ust = fetch_treasury(now)
    (OUT / "us_treasury_auctions.json").write_text(json.dumps(ust, indent=1))
    raw, prov = fetch_par_curve(datetime.now(UTC).year)
    (OUT / "us_treasury_par_yield_curve.csv").write_bytes(raw)
    (OUT / "us_treasury_par_yield_curve.provenance.json").write_text(
        json.dumps({**prov, "retrieved_utc": now}, indent=1)
    )
    rbi = fetch_rbi(now)
    (OUT / "rbi_gsec_auctions.json").write_text(json.dumps(rbi, indent=1))
    print(f"treasury auctions: {len(ust['records'])}; rbi observations: {len(rbi['observations'])}; written to {OUT}")


if __name__ == "__main__":
    main()
