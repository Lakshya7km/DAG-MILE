import os
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy import stats
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score

# 1. Load & align datasets
df_pred = pd.read_csv(r"C:\Users\laksh\Downloads\DAG-MILE-main\DAG-MILE-main\messy datas_warehouse_messy_data_cleaned.csv")
df_true = pd.read_csv(r"C:\Users\laksh\Downloads\DAG-MILE-main\DAG-MILE-main\cleaned_warehouse_messy_data.csv")

common_cols = [c for c in df_true.columns if c in df_pred.columns]
min_rows = min(len(df_pred), len(df_true))
df_p = df_pred[common_cols].iloc[:min_rows].reset_index(drop=True)
df_t = df_true[common_cols].iloc[:min_rows].reset_index(drop=True)

os.makedirs("comparison_plots", exist_ok=True)

summary_rows = []

for col in common_cols:
    s_true = df_t[col]
    s_pred = df_p[col]

    if not pd.api.types.is_numeric_dtype(s_true):
        continue

    p_num = pd.to_numeric(s_pred, errors="coerce")
    valid = s_true.notna() & p_num.notna()
    yt = s_true[valid].to_numpy(dtype=float)
    yp = p_num[valid].to_numpy(dtype=float)

    if len(yt) < 3:
        continue

    # ── Core Error & Fit Metrics ─────────────────────────────────
    mse = mean_squared_error(yt, yp)
    rmse = np.sqrt(mse)
    mae = mean_absolute_error(yt, yp)
    r2 = r2_score(yt, yp) if np.unique(yt).size > 1 else np.nan
    pearson_r, _ = stats.pearsonr(yt, yp) if (np.std(yt) > 0 and np.std(yp) > 0) else (np.nan, np.nan)

    # ── Distribution & Normality Statistics ──────────────────────
    mu_t, std_t = np.mean(yt), np.std(yt, ddof=1)
    mu_p, std_p = np.mean(yp), np.std(yp, ddof=1)
    med_t, med_p = np.median(yt), np.median(yp)
    iqr_t = np.percentile(yt, 75) - np.percentile(yt, 25)
    iqr_p = np.percentile(yp, 75) - np.percentile(yp, 25)
    skew_t, skew_p = stats.skew(yt), stats.skew(yp)
    kurt_t, kurt_p = stats.kurtosis(yt), stats.kurtosis(yp)
    ks_stat, ks_pval = stats.ks_2samp(yt, yp)
    _, shapiro_p_true = stats.shapiro(yt[:5000])
    _, shapiro_p_pred = stats.shapiro(yp[:5000])

    summary_rows.append({
        "Column": col,
        "MSE": round(mse, 4),
        "RMSE": round(rmse, 4),
        "MAE": round(mae, 4),
        "R2": round(r2, 4) if not np.isnan(r2) else None,
        "Pearson_r": round(pearson_r, 4) if not np.isnan(pearson_r) else None,
        "Mean_True": round(mu_t, 3),
        "Mean_Yours": round(mu_p, 3),
        "Std_True": round(std_t, 3),
        "Std_Yours": round(std_p, 3),
        "Median_True": round(med_t, 3),
        "Median_Yours": round(med_p, 3),
        "IQR_True": round(iqr_t, 3),
        "IQR_Yours": round(iqr_p, 3),
        "Skew_True": round(skew_t, 3),
        "Skew_Yours": round(skew_p, 3),
        "Kurt_True": round(kurt_t, 3),
        "Kurt_Yours": round(kurt_p, 3),
        "KS_Stat": round(ks_stat, 4),
        "KS_p": round(ks_pval, 4),
        "Shapiro_p_True": round(shapiro_p_true, 4),
        "Shapiro_p_Yours": round(shapiro_p_pred, 4),
    })

    safe_col = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in col)

    # ── GRAPH 1: Normal Distribution Curve + Histogram Overlay ───
    plt.figure(figsize=(7, 4.5))
    plt.hist(yt, bins=25, density=True, alpha=0.35, color="steelblue", label="Ground Truth (Hist)")
    plt.hist(yp, bins=25, density=True, alpha=0.35, color="darkorange", label="Our Cleaned (Hist)")

    x_min = min(yt.min(), yp.min())
    x_max = max(yt.max(), yp.max())
    x_grid = np.linspace(x_min, x_max, 300)

    if std_t > 0:
        plt.plot(x_grid, stats.norm.pdf(x_grid, mu_t, std_t), color="navy", linewidth=2,
                 label=f"Truth Normal (μ={mu_t:.2f}, σ={std_t:.2f})")
    if std_p > 0:
        plt.plot(x_grid, stats.norm.pdf(x_grid, mu_p, std_p), color="crimson", linestyle="--", linewidth=2,
                 label=f"Our Cleaned Normal (μ={mu_p:.2f}, σ={std_p:.2f})")

    plt.title(f"{col} — Normal Distribution Comparison")
    plt.xlabel(col)
    plt.ylabel("Probability Density")
    plt.legend()
    plt.tight_layout()
    plt.savefig(f"comparison_plots/{safe_col}_1_normal_distribution.png", dpi=150)
    plt.show()
    plt.close()

    # ── GRAPH 2: Q-Q Normality Plot (Your Cleaned vs. Normal) ────
    plt.figure(figsize=(6, 4.5))
    stats.probplot(yp, dist="norm", plot=plt)
    plt.title(f"{col} — Q-Q Normality Check (Our Cleaned)")
    plt.tight_layout()
    plt.savefig(f"comparison_plots/{safe_col}_2_qq_normality.png", dpi=150)
    plt.show()
    plt.close()

    # ── GRAPH 3: Empirical CDF (ECDF) Comparison ─────────────────
    plt.figure(figsize=(7, 4.5))
    yt_sorted = np.sort(yt)
    yp_sorted = np.sort(yp)
    plt.step(yt_sorted, np.arange(1, len(yt_sorted) + 1) / len(yt_sorted),
             where="post", linewidth=2, color="navy", label="Ground Truth ECDF")
    plt.step(yp_sorted, np.arange(1, len(yp_sorted) + 1) / len(yp_sorted),
             where="post", linewidth=2, linestyle="--", color="darkorange", label="Our Cleaned ECDF")
    plt.title(f"{col} — ECDF Comparison (KS Stat={ks_stat:.4f}, p={ks_pval:.4f})")
    plt.xlabel(col)
    plt.ylabel("Cumulative Probability")
    plt.legend()
    plt.tight_layout()
    plt.savefig(f"comparison_plots/{safe_col}_3_ecdf.png", dpi=150)
    plt.show()
    plt.close()

    # ── GRAPH 4: Boxplot (Quartiles, Median & Outliers) ──────────
    plt.figure(figsize=(6, 4.5))
    plt.boxplot([yt, yp], labels=["Ground Truth", "Our Cleaned"], patch_artist=True,
                boxprops=dict(facecolor="lightblue", alpha=0.7))
    plt.title(f"{col} — Spread & Outliers Comparison")
    plt.ylabel(col)
    plt.tight_layout()
    plt.savefig(f"comparison_plots/{safe_col}_4_boxplot.png", dpi=150)
    plt.show()
    plt.close()

    # ── GRAPH 5: Bland-Altman Agreement Plot ─────────────────────
    plt.figure(figsize=(7, 4.5))
    means = (yt + yp) / 2.0
    diffs = yp - yt
    bias = np.mean(diffs)
    sd_diff = np.std(diffs, ddof=1)
    plt.scatter(means, diffs, alpha=0.5, s=18, color="teal")
    plt.axhline(bias, color="black", linestyle="-", linewidth=1.5, label=f"Mean Bias = {bias:.3f}")
    plt.axhline(bias + 1.96 * sd_diff, color="red", linestyle="--", label=f"+1.96 SD = {bias + 1.96*sd_diff:.3f}")
    plt.axhline(bias - 1.96 * sd_diff, color="red", linestyle="--", label=f"-1.96 SD = {bias - 1.96*sd_diff:.3f}")
    plt.title(f"{col} — Bland-Altman Agreement Plot")
    plt.xlabel("Average of Ground Truth & Cleaned")
    plt.ylabel("Difference (Cleaned - Truth)")
    plt.legend()
    plt.tight_layout()
    plt.savefig(f"comparison_plots/{safe_col}_5_bland_altman.png", dpi=150)
    plt.show()
    plt.close()

    # ── GRAPH 6: Residuals Histogram + Normal Bell Curve ─────────
    plt.figure(figsize=(7, 4.5))
    plt.hist(diffs, bins=25, density=True, alpha=0.6, color="coral", label="Residuals")
    if sd_diff > 0:
        r_grid = np.linspace(diffs.min(), diffs.max(), 300)
        plt.plot(r_grid, stats.norm.pdf(r_grid, bias, sd_diff), color="darkred", linewidth=2,
                 label=f"Normal Fit (μ={bias:.3f}, σ={sd_diff:.3f})")
    plt.axvline(0, color="black", linestyle="--", linewidth=1)
    plt.title(f"{col} — Residual Error Distribution (MSE={mse:.4f}, RMSE={rmse:.4f})")
    plt.xlabel("Error (Cleaned - Ground Truth)")
    plt.ylabel("Density")
    plt.legend()
    plt.tight_layout()
    plt.savefig(f"comparison_plots/{safe_col}_6_residuals_normal.png", dpi=150)
    plt.show()
    plt.close()

# ── SUMMARY TABLE & GLOBAL PERFORMANCE BAR CHARTS ────────────────
summary_df = pd.DataFrame(summary_rows)
print("=== COMPLETE STATISTICAL & PERFORMANCE REPORT ===")
print(summary_df.to_string(index=False))
summary_df.to_csv("comparison_plots/statistical_report.csv", index=False)

if not summary_df.empty:
    cols = summary_df["Column"].tolist()
    x = np.arange(len(cols))

    # ── PERFORMANCE GRAPH A: MSE, RMSE & MAE Across Columns ──────
    plt.figure(figsize=(8, 4.5))
    w = 0.25
    plt.bar(x - w, summary_df["MSE"], width=w, label="MSE")
    plt.bar(x, summary_df["RMSE"], width=w, label="RMSE")
    plt.bar(x + w, summary_df["MAE"], width=w, label="MAE")
    plt.xticks(x, cols, rotation=25, ha="right")
    plt.ylabel("Error Value (Lower is Better)")
    plt.title("Performance Comparison — MSE, RMSE & MAE by Feature")
    plt.legend()
    plt.tight_layout()
    plt.savefig("comparison_plots/performance_error_metrics.png", dpi=150)
    plt.show()
    plt.close()

    # ── PERFORMANCE GRAPH B: R² Score Across Columns ─────────────
    plt.figure(figsize=(8, 4.5))
    r2_vals = summary_df["R2"].fillna(0)
    plt.bar(cols, r2_vals, color="seagreen", width=0.5)
    plt.axhline(1.0, color="black", linestyle="--", linewidth=1, label="Ideal R² = 1.0")
    plt.xticks(rotation=25, ha="right")
    plt.ylabel("R² Score (Higher is Better)")
    plt.title("Goodness of Fit — R² Score by Feature")
    plt.legend()
    plt.tight_layout()
    plt.savefig("comparison_plots/performance_r2_score.png", dpi=150)
    plt.show()
    plt.close()

    # ── PERFORMANCE GRAPH C: KS Distribution Drift Statistic ─────
    plt.figure(figsize=(8, 4.5))
    plt.bar(cols, summary_df["KS_Stat"], color="slateblue", width=0.5)
    plt.xticks(rotation=25, ha="right")
    plt.ylabel("KS Statistic (0 = Identical Distribution)")
    plt.title("Distribution Shift — Two-Sample KS Statistic by Feature")
    plt.tight_layout()
    plt.savefig("comparison_plots/performance_ks_drift.png", dpi=150)
    plt.show()
    plt.close()