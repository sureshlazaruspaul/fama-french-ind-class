# file: 3factors.py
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

sys.path.append(
    os.path.abspath(os.path.join(os.path.dirname(__file__), 'code')))

import httpx
import pandas as pd
import pendulum

URL: str = (
    "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
    "F-F_Research_Data_Factors_CSV.zip"
)
TZ: str = "America/New_York"
FACTOR_HEADER: set[str] = {"Mkt-RF", "SMB", "HML", "RF"}
FACTOR_COLS: list[str] = ["mktpre", "smb", "hml", "rf"]
MONTHLY_DATE: re.Pattern[str] = re.compile(r"\d{6}")
PROCESSING_PREFIX: str = "⚙️  Processing message (File: 3factors.py): "
WARNING_PREFIX: str = "⚠️  Warning message (File: 3factors.py): "
ERROR_PREFIX: str = "❌  Error message (File: 3factors.py): "
SUCCESS_PREFIX: str = "✅  Success message (File: 3factors.py): "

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


async def download_csv_text(url: str = URL) -> str:
    """Download the Ken French ZIP and return the text of its CSV member."""
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        resp: httpx.Response = await client.get(url)
        resp.raise_for_status()

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        csv_name: str | None = next(
            (n for n in zf.namelist() if n.lower().endswith(".csv")), None
        )
        if csv_name is None:
            raise ValueError("no CSV file found inside the ZIP archive")
        return zf.read(csv_name).decode("utf-8", errors="replace")


def extract_monthly_block(text: str) -> str:
    """Return the factor header row and the YYYYMM rows of the monthly table."""
    lines: list[str] = text.splitlines()
    header_idx: int | None = next(
        (
            i for i, line in enumerate(lines)
            if FACTOR_HEADER <= {tok.strip() for tok in line.split(",")}
        ),
        None,
    )
    if header_idx is None:
        raise ValueError("factor header row (Mkt-RF, SMB, HML, RF) not found")

    block: list[str] = [lines[header_idx]]
    for line in lines[header_idx + 1:]:
        token: str = line.split(",", 1)[0].strip()
        if MONTHLY_DATE.fullmatch(token):
            block.append(line)
        elif len(block) > 1:
            break  # annual table or footer reached
    return "\n".join(block)


def build_factor_frame(block: str) -> pd.DataFrame:
    """Parse the monthly block into a cleaned factor DataFrame with decimal returns."""
    df: pd.DataFrame = pd.read_csv(io.StringIO(block))
    df.columns = ["date"] + [c.strip().lower().replace("-", "") for c in df.columns[1:]]
    df = df.rename(columns={"mktrf": "mktpre"})

    dates: list = [
        pendulum.from_format(str(v).strip(), "YYYYMM", tz=TZ).date()
        for v in df["date"]
    ]
    df["date"] = pd.to_datetime(dates)

    df[FACTOR_COLS] = df[FACTOR_COLS].apply(pd.to_numeric, errors="coerce") / 100.0
    return df[["date", *FACTOR_COLS]].dropna().sort_values("date").reset_index(drop=True)


async def fetch_ff3_monthly(out_path: str = "ff3_monthly.csv") -> pd.DataFrame:
    """Download, parse, and save the Fama-French 3-factor monthly data as CSV."""
    logger.info(f"{PROCESSING_PREFIX}Downloading {URL}")
    try:
        text: str = await download_csv_text()
        block: str = extract_monthly_block(text)
        df: pd.DataFrame = await asyncio.to_thread(build_factor_frame, block)
    except Exception as e:
        logger.error(f"{ERROR_PREFIX}{e}")
        raise

    if df.empty:
        logger.warning(f"{WARNING_PREFIX}No monthly factor rows were parsed; nothing written.")
        return df

    path: Path = Path(out_path)
    try:
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        # await asyncio.to_thread(df.to_csv, path, index=False)
        await asyncio.to_thread(df.to_csv, path, index=False, float_format="%.8f")
    except OSError as e:
        logger.error(f"{ERROR_PREFIX}could not write {out_path}: {e}")
        raise

    logger.log(IMPORTANT_INFO, f"{SUCCESS_PREFIX}Saved {len(df)} monthly rows to {out_path}")
    return df


async def main() -> None:
    """Run the FF3 download as a working example."""
    out: pd.DataFrame = await fetch_ff3_monthly("3factors.csv")
    if out.empty:
        return
    logger.log(IMPORTANT_INFO, f"{SUCCESS_PREFIX}First rows:\n{out.head()}\nLast rows:\n{out.tail()}")


if __name__ == "__main__":
    asyncio.run(main())