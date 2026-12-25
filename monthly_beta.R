library(tidyverse)
library(lubridate)
library(tidyquant)
library(data.table)
library(httr)
library(jsonlite)

# Set working directory to the project folder (RStudio)
setwd(dirname(rstudioapi::getActiveDocumentContext()$path))

# Toggle this to TRUE to re-test skipped tickers when resuming an interrupted run
retry_skipped <- FALSE
min_obs <- 36L
max_resume_days <- 7  # an older checkpoint is discarded and the run starts fresh

# Read SEC_USER_AGENT ("Your Name your.email@example.com") from the .env file
if (file.exists(".env")) readRenviron(".env")
sec_user_agent <- Sys.getenv("SEC_USER_AGENT")
if (!nzchar(sec_user_agent)) {
  stop("SEC_USER_AGENT is not set. Add it to the .env file in the project folder.")
}

# 1. Get Fama-French 3-factor data (unique mod_date = YYYYMM)
ff_factors <- fread(input = "3factors.csv", stringsAsFactors = FALSE) |>
  mutate(
    mod_date = year(date) * 100L + month(date)
  ) |>
  select(-date) |>
  distinct(mod_date, .keep_all = TRUE)

cat("FF factors range:", min(ff_factors$mod_date), "to", max(ff_factors$mod_date), "\n")

# 2. Get SEC tickers and filter out non-standard symbols
resp <- GET(
  "https://www.sec.gov/files/company_tickers.json",
  user_agent(sec_user_agent)
)
stop_for_status(resp)

sec <- fromJSON(content(resp, as = "text", encoding = "UTF-8"))
sec_df <- do.call(rbind, lapply(sec, as.data.frame))

# Optional S&P 500 universe filter (uncomment if you want only index constituents)
# sp500_syms <- tq_index("SP500") |> pull(symbol) |> unique()

tickers_list <- sec_df[["ticker"]]
skip_tickers <- c("2602335D")

keep <- !is.na(tickers_list) &
  nzchar(tickers_list) &
  str_detect(tickers_list, "[0123456789]", negate = TRUE) &
  !grepl("-", tickers_list, fixed = TRUE) &
  !(tickers_list %in% skip_tickers)

tickers_list <- unique(tickers_list[keep])
# if (exists("sp500_syms")) tickers_list <- intersect(tickers_list, sp500_syms)

# Checkpoint setup: an interrupted run resumes, a completed run deletes the
# checkpoint so the next one starts fresh
checkpoint_file <- "reg_checkpoint.rds"
diag_file <- "skip_diagnostics.csv"

state <- if (file.exists(checkpoint_file)) readRDS(checkpoint_file) else NULL

resume <- !is.null(state$started) &&
  difftime(Sys.time(), state$started, units = "days") <= max_resume_days

if (resume) {
  cat("Resuming the run started", format(state$started), "\n")
} else {
  # results and diagnostics are keyed by ticker, so list changes are harmless
  state <- list(started = Sys.time(), reg = list(), skipped = character(0), diag = list())
  cat("Starting a fresh run\n")
}

# Helper to safely extract a coefficient row
extract_coef <- function(ct, term) {
  if (term %in% rownames(ct)) {
    c(
      est = unname(ct[term, "Estimate"]),
      se  = unname(ct[term, "Std. Error"]),
      t   = unname(ct[term, "t value"]),
      p   = unname(ct[term, "Pr(>|t|)"])
    )
  } else {
    c(est = NA_real_, se = NA_real_, t = NA_real_, p = NA_real_)
  }
}

# Save progress and write the skip diagnostics collected so far
save_progress <- function() {
  saveRDS(state, checkpoint_file)
  if (length(state$diag) > 0) fwrite(rbindlist(state$diag), diag_file)
}

# 3. Per-ticker pipeline: extract -> return -> merge FF -> OLS -> store row
for (i in seq_along(tickers_list)) {
  tk <- tickers_list[i]

  if (i %% 100 == 0) save_progress()

  if (!is.null(state$reg[[tk]])) next
  if (!retry_skipped && tk %in% state$skipped) next

  cat("Now processing:", i, "of", length(tickers_list), "| ticker:", tk, "\n")

  if (is.na(tk) || !nzchar(tk) || grepl("-", tk, fixed = TRUE) || tk %in% skip_tickers) {
    state$skipped <- unique(c(state$skipped, tk))
    next
  }

  # Extract daily prices safely against Yahoo Finance misses/rate limits
  px <- tryCatch(
    suppressWarnings(tq_get(tk, get = "stock.prices")),
    error = function(e) {
      message("  Skipping ", tk, " (tq_get error): ", conditionMessage(e))
      NULL
    }
  )

  if (!isTRUE(is.data.frame(px)) || nrow(px) == 0 || !"adjusted" %in% names(px)) {
    message("  Skipping ", tk, " (no valid price data)")
    state$skipped <- unique(c(state$skipped, tk))
    state$diag[[tk]] <- data.table(
      symbol = tk, reason = "no_price_data",
      px_months = 0L, ff_matched = 0L, final_obs = 0L,
      min_ym = NA_integer_, max_ym = NA_integer_
    )
    next
  }

  # Month-end prices and monthly returns
  m_px <- px |>
    filter(is.finite(adjusted), adjusted > 0) |>
    mutate(
      symbol = tk,
      mod_date = year(date) * 100L + month(date)
    ) |>
    group_by(mod_date) |>
    filter(date == max(date, na.rm = TRUE)) |>
    slice_tail(n = 1) |>
    ungroup() |>
    arrange(date) |>
    mutate(
      prev_price = lag(adjusted),
      monthly_ret = if_else(
        !is.na(prev_price) & prev_price > 0,
        (adjusted - prev_price) / prev_price,
        NA_real_
      )
    )

  joined_tk <- m_px |>
    left_join(ff_factors, by = "mod_date") |>
    mutate(stockpre = monthly_ret - rf)

  panel_tk <- joined_tk |>
    filter(if_all(c(monthly_ret, stockpre, rf, smb, hml, mktpre), is.finite)) |>
    slice_tail(n = 60)

  # Require at least min_obs valid monthly observations
  if (nrow(panel_tk) < min_obs) {
    n_ff_matched <- sum(!is.na(joined_tk$mktpre))
    min_ym <- if (nrow(m_px) > 0) min(m_px$mod_date) else NA_integer_
    max_ym <- if (nrow(m_px) > 0) max(m_px$mod_date) else NA_integer_

    message(
      "  Skipping ", tk, " (", nrow(panel_tk), " / ", min_obs,
      " obs | px_months=", nrow(m_px),
      " | ff_matched=", n_ff_matched,
      " | range=", min_ym, "-", max_ym, ")"
    )

    state$diag[[tk]] <- data.table(
      symbol = tk,
      reason = "insufficient_obs",
      px_months = nrow(m_px),
      ff_matched = n_ff_matched,
      final_obs = nrow(panel_tk),
      min_ym = min_ym,
      max_ym = max_ym
    )

    # Only permanently skip if history is genuinely short; retry later if FF join missed
    if (nrow(m_px) < min_obs) {
      state$skipped <- unique(c(state$skipped, tk))
    }
    next
  }

  # Estimation window bounds (YYYYMM) from the actual rows used in lm()
  date_start <- min(panel_tk$mod_date)
  date_end <- max(panel_tk$mod_date)

  # Run FF3 OLS regression safely
  fit_out <- tryCatch(
    {
      fit <- lm(stockpre ~ mktpre + smb + hml, data = panel_tk)
      sm <- summary(fit)
      ct <- sm$coefficients

      a_c <- extract_coef(ct, "(Intercept)")
      m_c <- extract_coef(ct, "mktpre")
      s_c <- extract_coef(ct, "smb")
      h_c <- extract_coef(ct, "hml")

      tibble(
        symbol     = tk,
        date_start = date_start,
        date_end   = date_end,
        alpha      = a_c["est"],
        alpha_se   = a_c["se"],
        alpha_t    = a_c["t"],
        alpha_p    = a_c["p"],
        mktpre     = m_c["est"],
        mktpre_se  = m_c["se"],
        mktpre_t   = m_c["t"],
        mktpre_p   = m_c["p"],
        smb        = s_c["est"],
        smb_se     = s_c["se"],
        smb_t      = s_c["t"],
        smb_p      = s_c["p"],
        hml        = h_c["est"],
        hml_se     = h_c["se"],
        hml_t      = h_c["t"],
        hml_p      = h_c["p"],
        r.squared  = sm$r.squared,
        adj.r2     = sm$adj.r.squared,
        nobs       = nobs(fit)
      )
    },
    error = function(e) {
      message("  Skipping ", tk, " (lm error): ", conditionMessage(e))
      NULL
    }
  )

  if (is.null(fit_out)) {
    state$diag[[tk]] <- data.table(
      symbol = tk, reason = "lm_error",
      px_months = nrow(m_px),
      ff_matched = sum(!is.na(joined_tk$mktpre)),
      final_obs = nrow(panel_tk),
      min_ym = min(m_px$mod_date), max_ym = max(m_px$mod_date)
    )
    next
  }

  state$reg[[tk]] <- fit_out
  state$diag[[tk]] <- NULL  # drop a diagnostic left by an earlier attempt
  Sys.sleep(0.25)
}

# 4. Final checkpoint + stack regression results (one row per ticker)
save_progress()
reg_results <- bind_rows(state$reg[tickers_list])

# 5. Write results to CSV
fwrite(reg_results, file = "monthly_beta.csv")

# 6. The run is complete: remove the checkpoint so the next run starts fresh
unlink(checkpoint_file)
