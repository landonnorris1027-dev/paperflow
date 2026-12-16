

def test_missing_metadata_cannot_hide_competing_table(tmp_path: Path) -> None:
    claim = "Alpha Accuracy (mean) 为92%。"
    _setup_pure_v2_workspace(
        tmp_path,
        f"<!-- pf:sec=sec-res -->\n# Results\n{claim}\n\nSecond: {claim}\n\nFirst: {claim}\n",
    )
    with TestClient(create_app(tmp_path, offline=True), base_url="http://127.0.0.1:8765") as client:
        for name, value in (("First", 92), ("Second", 71)):
            data = f"Model,Accuracy\nAlpha,{value}\n".encode()
            table = client.post(
                "/api/metrics/import", data={"table_id": name},
                files={"file": (name + ".csv", data, "text/csv")},
            ).json()
            if name == "First":
                row = table["table"]["rows"][0]
                patch = client.patch("/api/metrics/tables/First", json={
                    "expected_manifest_sha256": table["manifest_sha256"],
                    "updates": [{"row_id": row["row_id"], "column": "Accuracy", "value": 92,
                                 "unit": "%", "stat_method": "mean"}],
                })
                assert patch.status_code == 200
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            audit = client.get("/api/audit/annotations").json()
            hits = {a["target_text"]: a for a in audit["annotations"] if a["kind"] == "metric"}
            if len(hits) >= 2:
                break
            time.sleep(0.05)
        assert hits[claim]["status"] == "warning"
        assert hits[claim]["metric_ref"]["candidate_count"] == 2
        assert "Second: " + claim not in hits
        assert hits["First: " + claim]["status"] == "verified"
        cov = audit["metric_coverage"]
        assert (cov["denominator_claims"], cov["numerator_compared"]) == (3, 1)
        assert cov["skipped_items"][0]["table_id"] == "Second"
        assert cov["skipped_items"][0]["reason"] == "missing_metadata"
