# C1 experiment facts fixture

`artifacts/results_manifest.json` is a small locked experiment manifest for C1:

- asset `tbl_threshold_metrics` points at `artifacts/threshold_summary.csv`;
- `temp_r2_monthly = 0.68` is dimensionless and was estimated with an OLS
  monthly composite;
- `precip_rmse_annual = 12 mg` uses an annual mean;
- `precip_mean_monthly = 12 mg` uses a monthly mean, matching the C1 regression
  scenario for a same-number claim with the wrong unit or aggregation;
- `bias_zero = 0 mm` exercises the zero-value exact-comparison rule.

`threshold_summary.csv` is the human-readable provenance file.  It is not parsed
by the verifier; the manifest is the locked contract.

Tests copy only the `artifacts/` directory into a temporary workspace, register
the manifest through the normal engine/CLI path, and then query it through the
real MCP stdio server.  Artifact cards compare the draft claim's declared value,
unit and statistical method with this manifest; a same-number claim with a
different unit or aggregation is rejected with `ERR_ARTIFACT_VALUE_CONFLICT`.
