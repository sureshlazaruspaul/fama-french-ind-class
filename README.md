# Fama-French Industry Classification and Factor Betas

*Last updated: December 24, 2026*

This repository builds three research datasets for US stocks:

1. Each SEC-registered ticker mapped to one of the **Fama-French 49 industries**, based on its SIC code
2. The monthly **Fama-French 3 factors**
3. **3-factor betas** for individual stocks, estimated from monthly returns

The data is refreshed once every three months.

## Data

| File | Contents | Built by |
|---|---|---|
| [ff49_sic_tickers.csv](https://raw.githubusercontent.com/sureshlazaruspaul/fama-french-ind-class/main/ff49_sic_tickers.csv) | Ticker to FF49 industry | `ff49_industries.py` |
| [3factors.csv](https://raw.githubusercontent.com/sureshlazaruspaul/fama-french-ind-class/main/3factors.csv) | Monthly factors, July 1926 onward | `3factors.py` |
| [monthly_beta.csv](https://raw.githubusercontent.com/sureshlazaruspaul/fama-french-ind-class/main/monthly_beta.csv) | One regression per stock | `monthly_beta.R` |

Snapshot as of the date above:

- `ff49_sic_tickers.csv`: 8,919 rows, of which 46 have no FF49 range
- `3factors.csv`: factors through October 2026
- `monthly_beta.csv`: 6,823 stocks

### ff49_sic_tickers.csv

| Column | Description |
|---|---|
| `class` | FF49 industry number (1 to 49); 0 means unmapped |
| `sic_start`, `sic_end` | SIC range that contains the company's code (for unmapped rows, both equal the code) |
| `desc` | Industry mnemonic |
| `details` | Industry name |
| `ind_def` | Industry definition (always 49) |
| `ticker` | Ticker symbol |
| `cik` | SEC company identifier |
| `sic` | SIC code reported by the SEC |
| `market_cap_rank` | Position in the SEC ticker list, used as a market-cap rank (1 = first) |

### 3factors.csv

| Column | Description |
|---|---|
| `date` | First day of the month the return belongs to |
| `mktpre` | Market return minus the risk-free rate |
| `smb` | Small minus big (size factor) |
| `hml` | High minus low (value factor) |
| `rf` | Risk-free rate |

All returns are decimals: `0.01` means 1%.

### monthly_beta.csv

For each stock, the model is:

$$
r_{i,t} - r_{f,t} = \alpha_i + \beta_{1,i}\,\mathit{MKT}_t + \beta_{2,i}\,\mathit{SMB}_t + \beta_{3,i}\,\mathit{HML}_t + \varepsilon_{i,t}
$$

It is estimated by OLS on the latest 60 monthly observations, with at least 36 required. Returns come from month-end adjusted prices on Yahoo Finance.

| Column | Description |
|---|---|
| `symbol` | Ticker symbol (join to `ticker` in `ff49_sic_tickers.csv`) |
| `date_start`, `date_end` | First and last month used (YYYYMM) |
| `alpha` | Intercept |
| `mktpre`, `smb`, `hml` | Factor betas |
| `*_se`, `*_t`, `*_p` | Standard error, t-statistic and p-value of each coefficient |
| `r.squared`, `adj.r2` | R-squared and adjusted R-squared |
| `nobs` | Number of monthly observations |

Tickers containing digits or hyphens are excluded. Stocks without price data or with too little history are left out.

## Running the scripts

### Requirements

- Python 3.13, with the packages in `requirements.txt`
- R with RStudio, and the packages `tidyverse`, `lubridate`, `tidyquant`, `data.table`, `httr`, `jsonlite` and `rstudioapi`

```
pip install -r requirements.txt
```

The SEC asks automated clients to identify themselves. Create a `.env` file in the project folder (git ignores it):

```
SEC_USER_AGENT=Your Name your.email@example.com
```

All scripts that call the SEC read this value. `monthly_beta.R` stops if it is not set.

### Quarterly refresh

1. From the project folder, build the industry map and the factors:

   ```
   python ff49_industries.py
   python 3factors.py
   ```

2. Open `monthly_beta.R` in RStudio and run it. It reads `3factors.csv`, so run it after step 1.

`monthly_beta.R` covers thousands of tickers and takes a while. It saves its progress in `reg_checkpoint.rds`, so if a run is interrupted, run it again within 7 days and it resumes. A completed run deletes the checkpoint, and the next run starts fresh. To force a fresh start after an interrupted run, delete `reg_checkpoint.rds`.

Tickers that were skipped are listed with the reason in `skip_diagnostics.csv`. To keep a log, save the R console output to `monthly_beta.log` (git ignores it).

## Sources

- SIC ranges and factors: [Kenneth R. French Data Library](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html)
- Tickers and SIC codes: [SEC EDGAR](https://www.sec.gov/search-filings)
- Stock prices: Yahoo Finance, through `tidyquant`

## License

[MIT](LICENSE)
