# file: sic_ticker_map.py
# add emoticons to logging messages for quick diagnosis
# Example usage: success: ✅, warning: ⚠️, error: ❌, processing: ⚙️

import asyncio
import io
import logging
import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), 'code')))

import httpx
import pandas as pd
from dotenv import load_dotenv

SCRIPT_DIR: Path = Path(__file__).resolve().parent
load_dotenv(SCRIPT_DIR / ".env")  # reads SEC_USER_AGENT from the project's .env file

TICKERS_URL: str = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL: str = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
SIC_URL: str = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/Siccodes49.zip"
SEC_USER_AGENT: str = os.getenv("SEC_USER_AGENT", "Your Name your.email@example.com")
SEC_REQUEST_DELAY: float = 0.12  # keeps requests under the SEC limit of 10 per second
SEC_RETRY_LIMIT: int = 3         # attempts per CIK before giving up
SEC_BACKOFF_BASE: float = 2.0    # waits 2s, then 4s between attempts
IND_DEF: int = 49
UNMAPPED_CLASS: int = 0
OUTPUT_PATH: str = str(SCRIPT_DIR / "ff49_sic_tickers.csv")  # absolute path for scheduled runs
MAX_COMPANIES: int | None = None  # e.g. 100 for a quick test run; None = all companies
HEADER_PATTERN: re.Pattern[str] = re.compile(r"^\s*(\d{1,2})\s+(\S+)\s+(.+?)\s*$")
RANGE_PATTERN: re.Pattern[str] = re.compile(r"^\s+(\d{3,4})-(\d{3,4})\b")
OUTPUT_COLS: list[str] = [
    "class", "sic_start", "sic_end", "desc", "details", "ind_def",
    "ticker", "cik", "sic", "market_cap_rank",
]
PROCESSING_PREFIX: str = "⚙️ Processing message (File: sic_ticker_map.py): "
WARNING_PREFIX: str = "⚠️ Warning message (File: sic_ticker_map.py): "
ERROR_PREFIX: str = "❌ Error message (File: sic_ticker_map.py): "
SUCCESS_PREFIX: str = "✅ Success message (File: sic_ticker_map.py): "

IMPORTANT_INFO: int = 25  # between INFO (20) and WARNING (30)
logging.addLevelName(IMPORTANT_INFO, "IMPORTANT_INFO")


def init_logger() -> logging.Logger:
    """Configure logging for this script and return its logger."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return logging.getLogger(__name__)


logger: logging.Logger = init_logger()


async def download_company_tickers(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Download the SEC ticker list and set market_cap_rank from the JSON key (rank = key + 1)."""
    resp: httpx.Response = await client.get(TICKERS_URL)
    resp.raise_for_status()
    data: dict[str, dict[str, Any]] = resp.json()
    return [
        {**entry, "market_cap_rank": int(key) + 1}
        for key, entry in data.items()
    ]


async def download_siccodes_text(client: httpx.AsyncClient) -> str:
    """Download the Ken French SIC-code ZIP and return the text of its TXT member."""
    resp: httpx.Response = await client.get(SIC_URL)
    resp.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        txt_name: str | None = next(
            (n for n in zf.namelist() if n.lower().endswith(".txt")), None
        )
        if txt_name is None:
            raise ValueError(f"no .txt file found inside the ZIP; members: {zf.namelist()}")
        return zf.read(txt_name).decode("utf-8", errors="replace")


def parse_siccodes(text: str) -> list[tuple[int, int, int, str, str]]:
    """Return (industry, sic_start, sic_end, abbrev, name) for every SIC range in the file."""
    ranges: list[tuple[int, int, int, str, str]] = []
    current: tuple[int, str, str] | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        range_match = RANGE_PATTERN.match(line)
        if range_match is not None:
            if current is None:
                continue  # SIC range before any industry header
            ranges.append((
                current[0],
                int(range_match.group(1)),
                int(range_match.group(2)),
                current[1],
                current[2],
            ))
            continue
        header_match = HEADER_PATTERN.match(line)
        if header_match is not None:
            current = (
                int(header_match.group(1)),
                header_match.group(2),
                header_match.group(3).strip(),
            )
    if not ranges:
        raise ValueError("no SIC ranges parsed from the Siccodes49 text")
    return ranges


async def fetch_sic(client: httpx.AsyncClient, cik: int) -> int | None:
    """Return the SIC code for one CIK, retrying with exponential backoff on errors."""
    url: str = SUBMISSIONS_URL.format(cik=cik)
    for attempt in range(1, SEC_RETRY_LIMIT + 1):
        try:
            resp: httpx.Response = await client.get(url)
            resp.raise_for_status()  # raises on 429 and 5xx as well as 4xx
            sic_text: str = str(resp.json().get("sic") or "").strip()
            return int(sic_text) if sic_text.isdigit() else None
        except httpx.HTTPError as e:
            if attempt == SEC_RETRY_LIMIT:
                logger.warning(
                    f"{WARNING_PREFIX}SIC lookup failed for CIK {cik} after {attempt} attempts: {e}"
                )
                return None
            wait: float = SEC_BACKOFF_BASE ** attempt
            logger.warning(
                f"{WARNING_PREFIX}CIK {cik} attempt {attempt} failed ({e}); retrying in {wait:.0f}s"
            )
            await asyncio.sleep(wait)
    return None


async def fetch_sic_by_cik(client: httpx.AsyncClient, ciks: list[int]) -> dict[int, int | None]:
    """Fetch SIC codes one CIK at a time, pausing between requests to respect SEC limits."""
    sic_by_cik: dict[int, int | None] = {}
    for i, cik in enumerate(ciks, start=1):
        await asyncio.sleep(SEC_REQUEST_DELAY)
        sic_by_cik[cik] = await fetch_sic(client, cik)
        if i % 500 == 0:
            logger.info(f"{PROCESSING_PREFIX}Fetched SIC for {i}/{len(ciks)} CIKs")
    return sic_by_cik


def find_industry(
    sic: int, ranges: list[tuple[int, int, int, str, str]]
) -> tuple[int, int, int, str, str] | None:
    """Return the first FF49 SIC range that contains the given SIC code, or None."""
    return next((r for r in ranges if r[1] <= sic <= r[2]), None)


def build_table(
    tickers: list[dict[str, Any]],
    sic_by_cik: dict[int, int | None],
    ranges: list[tuple[int, int, int, str, str]],
) -> pd.DataFrame:
    """Return one row per ticker with its FF49 classification, CIK, SIC, and market_cap_rank."""
    records: list[dict[str, Any]] = []
    missing_sic: int = 0
    for entry in tickers:
        cik: int = int(entry["cik_str"])
        sic: int | None = sic_by_cik.get(cik)
        if sic is None:
            missing_sic += 1
            continue
        cls, start, end, desc, details = find_industry(sic, ranges) or (
            UNMAPPED_CLASS, sic, sic, "Unmapped", "No FF49 range"
        )
        records.append({
            "class": cls,
            "sic_start": start,
            "sic_end": end,
            "desc": desc,
            "details": details,
            "ind_def": IND_DEF,
            "ticker": str(entry["ticker"]),
            "cik": cik,
            "sic": sic,
            "market_cap_rank": entry["market_cap_rank"],
        })

    if missing_sic:
        logger.warning(f"{WARNING_PREFIX}{missing_sic} tickers had no SIC code and were skipped.")
    if not records:
        raise ValueError("no tickers could be classified")

    df: pd.DataFrame = pd.DataFrame(records, columns=OUTPUT_COLS)
    return df.sort_values(["class", "sic_start", "market_cap_rank"]).reset_index(drop=True)


async def build_sic_ticker_table(
    max_companies: int | None = None,
    out_path: str = OUTPUT_PATH,
) -> pd.DataFrame:
    """Download SEC tickers and SIC codes, classify them by FF49, and save the long CSV."""
    headers: dict[str, str] = {"User-Agent": SEC_USER_AGENT}
    async with httpx.AsyncClient(headers=headers, timeout=30.0, follow_redirects=True) as client:
        logger.info(f"{PROCESSING_PREFIX}Downloading ticker list from {TICKERS_URL}")
        try:
            tickers: list[dict[str, Any]] = await download_company_tickers(client)
            ranges: list[tuple[int, int, int, str, str]] = parse_siccodes(
                await download_siccodes_text(client)
            )
            ciks: list[int] = list(dict.fromkeys(int(t["cik_str"]) for t in tickers))
            if max_companies is not None:
                ciks = ciks[:max_companies]
                keep: set[int] = set(ciks)
                tickers = [t for t in tickers if int(t["cik_str"]) in keep]
            logger.info(f"{PROCESSING_PREFIX}Fetching SIC codes for {len(ciks)} CIKs")
            sic_by_cik: dict[int, int | None] = await fetch_sic_by_cik(client, ciks)
        except Exception as e:
            logger.error(f"{ERROR_PREFIX}{e}")
            raise

    df: pd.DataFrame = build_table(tickers, sic_by_cik, ranges)

    path: Path = Path(out_path)
    try:
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(df.to_csv, path, index=False)
    except OSError as e:
        logger.error(f"{ERROR_PREFIX}could not write {out_path}: {e}")
        raise

    logger.log(
        IMPORTANT_INFO,
        f"{SUCCESS_PREFIX}Saved {len(df)} ticker rows to {out_path}",
    )
    return df


async def main() -> None:
    """Run the SIC-ticker build as a working example."""
    if "Your Name" in SEC_USER_AGENT:
        logger.warning(
            f"{WARNING_PREFIX}Set SEC_USER_AGENT to your name and email; "
            "the SEC may block the default value."
        )
    out: pd.DataFrame = await build_sic_ticker_table(MAX_COMPANIES, OUTPUT_PATH)
    if out.empty:
        return
    logger.info(f"{PROCESSING_PREFIX}First rows:\n{out.head()}")


if __name__ == "__main__":
    asyncio.run(main())