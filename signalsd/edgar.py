"""SEC EDGAR collectors: live 8-K feed and per-company backfill. Polite: <=8 req/s, identified User-Agent."""

import csv
import html
import io
import re
import threading
import time

import httpx

SP500_CSV = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
OVERFLOW = "https://data.sec.gov/submissions/{name}"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/"
CURRENT_8K = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb="
    "&owner=include&start=0&count=100&output=atom"
)
MAX_TEXT = 15_000


class Edgar:
    def __init__(self, user_agent: str, rate: float = 8.0):
        self.http = httpx.Client(
            timeout=30, follow_redirects=True, headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
        )
        self.gap, self.lock, self.last = 1.0 / rate, threading.Lock(), 0.0

    def get(self, url: str) -> httpx.Response:
        for attempt in range(5):
            with self.lock:  # global rate limit across threads
                wait = self.last + self.gap - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self.last = time.monotonic()
            r = self.http.get(url)
            if r.status_code in (429, 403, 503):
                time.sleep(2**attempt * 5)
                continue
            r.raise_for_status()
            return r
        r.raise_for_status()
        return r

    # ------------------------------------------------------------ universe

    def sp500(self) -> list[dict]:
        r = httpx.get(SP500_CSV, timeout=30)
        r.raise_for_status()  # an error page would otherwise parse as "no companies"
        rows = csv.DictReader(io.StringIO(r.text))
        out = [
            {"ticker": r["Symbol"].replace(".", "-"), "company": r["Security"], "cik": int(r["CIK"])}
            for r in rows
            if r.get("CIK")
        ]
        if not out:
            raise ValueError("S&P 500 list came back empty")
        return out

    # ------------------------------------------------------------ filings

    def company_8ks(self, cik: int, since: str) -> list[dict]:
        """8-K / 8-K/A filings for one company on or after `since` (YYYY-MM-DD).

        `recent` holds only the newest ~1,000 filings; insider Form 4s push older 8-Ks into overflow pages.
        """
        j = self.get(SUBMISSIONS.format(cik=cik)).json()
        pages = [j["filings"]["recent"]]
        for extra in j["filings"].get("files", []):
            if extra.get("filingTo", "") >= since:
                pages.append(self.get(OVERFLOW.format(name=extra["name"])).json())
        out = []
        for rec in pages:
            for i, form in enumerate(rec["form"]):
                if form not in ("8-K", "8-K/A") or rec["filingDate"][i] < since:
                    continue
                acc = rec["accessionNumber"][i]
                out.append(
                    {
                        "accession": acc,
                        "cik": cik,
                        "company": j.get("name", ""),
                        "form": form,
                        "items": rec["items"][i],
                        "accepted_at": rec["acceptanceDateTime"][i],
                        "url": ARCHIVE.format(cik=cik, acc=acc.replace("-", "")) + rec["primaryDocument"][i],
                    }
                )
        return out

    def current_8k_ciks(self) -> set[int]:
        """CIKs with an 8-K in EDGAR's 'latest filings' feed (last ~100)."""
        feed = self.get(CURRENT_8K).text
        return {int(c) for c in re.findall(r"/edgar/data/(\d+)/", feed)}

    def filing_text(self, f: dict) -> str:
        """Body of the primary document; if it is only a cover-page stub, the first EX-99 exhibit instead."""
        text = clean(self.get(f["url"]).text)
        if len(text) < 3000:
            base = f["url"].rsplit("/", 1)[0] + "/"
            try:
                items = self.get(base + "index.json").json()["directory"]["item"]
                ex = next(
                    (
                        i["name"]
                        for i in items
                        if re.search(r"(?:exhibit|ex|x)[-_]?99", i["name"], re.I)
                        and i["name"].lower().endswith((".htm", ".html", ".txt"))
                    ),
                    None,
                )
                if ex:
                    text = text + "\n\n[EX-99]\n" + clean(self.get(base + ex).text)
            except (httpx.HTTPError, KeyError, ValueError):
                pass
        return text[:MAX_TEXT]


TAGS = re.compile(r"<(script|style|head)[^>]*>.*?</\1>|<!--.*?-->", re.I | re.S)


def clean(raw: str) -> str:
    """HTML/iXBRL -> plain text, starting at the first 'Item N.NN' (skips the 8-K cover page)."""
    t = html.unescape(re.sub(r"<[^>]+>", " ", TAGS.sub(" ", raw)))
    t = re.sub(r"[ \t\xa0]+", " ", t)
    t = re.sub(r"\s*\n\s*", "\n", t).strip()
    m = re.search(r"\bItem\s+\d\.\d\d\b", t, re.I)
    return t[m.start() :] if m and m.start() < len(t) - 200 else t
