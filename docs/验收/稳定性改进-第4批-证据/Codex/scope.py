exec(open(__file__.replace('scope.py','fix.py'),encoding='utf-8-sig').read().split("edit(root+")[0])
edit(root+'api/search.py',('        if requested is None:\n            applied = list(pool)','        if effective_scope == "selected" and requested is None:\n            requested = []\n        if requested is None:\n            applied = list(pool)'))
f='web/src/components/workbench/ReferenceSearch.tsx'
s=Path(f).read_text('utf8')
a=s.index('    const seqAtStart')
b=s.index('  if (loading',a)
edit(f,(s[a:b],s[a:b].replace('    const seqAtStart','    const generation = workspaceGeneration.current;\n    const current = () => mountedRef.current && generation === workspaceGeneration.current;\n    const seqAtStart').replace('if (!mountedRef.current)', 'if (!current())').replace('        onMaterialsChanged?.();','        if (!current()) return;\n        onMaterialsChanged?.();')),('  const searchSeqRef =','  const workspaceGeneration = useRef(0);\n  const searchSeqRef ='),('    ++searchSeqRef.current;\n    if (indexPollTimerRef','''    ++workspaceGeneration.current;
    ++searchSeqRef.current;
    setQuery("");
    setLimit(5);
    setSearchStatus(null);
    setStatusError(null);
    setSlotId("");
    setDocSectionId("");
    if (indexPollTimerRef'''),('  async function handleSubmit','''  function resetScope() {
    ++searchSeqRef.current;
    setSearching(false);
    setResult(null);
    setError(null);
    lastSubmittedRef.current = null;
  }

  async function handleSubmit'''),('  }, [selectedDocSectionId, docSections]);','  }, [selectedDocSectionId, docSections, workspaceKey]);'))
s=Path(f).read_text('utf8')
a=s.index('                    setSlotId(event')
edit(f,(s[a:],s[a:].replace('setResult(null);','resetScope();')))
edit('web/src/test/stabilityFourUi.test.tsx',('    // Switching workspace resets transient search results','    // Switching workspace resets transient search results'),('      expect(screen.queryByText(/Matched calibration sentence/)).not.toBeInTheDocument();','      expect(screen.queryByText(/Matched calibration sentence/)).not.toBeInTheDocument();\n      expect(screen.queryByDisplayValue("calibration second")).not.toBeInTheDocument();'))
f=root+'audit_async.py'
s=Path(f).read_text('utf8')
a=s.index('                            has_invalid_cell =')
b=s.index('                            reason: Literal',a)
edit(f,('set[tuple[str, int, str]] = set()', 'set[tuple[str, str, int, str]] = set()'),('            covered_spans.add((item.block_id, int(parts[3]), parts[4].casefold()))','''            covered_spans.add(
                (item.block_id, ":".join(parts[:2]), int(parts[3]), parts[4].casefold())
            )'''),('    skipped_invalid = 0\n','''    skipped_invalid = 0
    pending = 0
    snapshot = _metric_entries(manifest)
    entries = snapshot[1] if snapshot else []
'''),('                            span_id = (unit.block_id, match.start(), match[0].casefold())','''                            span_id = (
                                unit.block_id, unit.claim_key, match.start(), match[0].casefold()
                            )'''),(s[a:b],'''                            bound = None
                            if not unit_missing and not method_missing:
                                group = [
                                    e for e in entries if e.table_id == tid
                                    and e.metric_key == col_key
                                ]
                                if group:
                                    bound, _ = _bind_metric(text, group)
                                if bound is None or not bound.invalid_reason:
                                    pending += 1
                                    continue
'''),(s[s.index('                            if not unit_missing and not method_missing and has_invalid_cell:'):s.index('                            elif unit_missing and method_missing:')],'''                            if bound is not None and bound.invalid_reason:
                                reason = "invalid_value"
                                skipped_invalid += 1
                                detail = f"实验表 {tid} 行 {bound.row_id} 的 {col_key} 值无效。"
'''),('                                        row_id=None,\n                                        metric_key=col_key,','                                        row_id=bound.row_id if bound else None,\n                                        metric_key=col_key,'),('denominator_claims = len(metric_items) + skipped_missing_meta + skipped_invalid','denominator_claims = len(metric_items) + skipped_missing_meta + skipped_invalid + pending'),('    return AuditMetricCoverage(\n        denominator_claims=denominator_claims,','    if pending:\n        summary_msg += f" 另有 {pending} 处尚无核验结果。"\n    return AuditMetricCoverage(\n        denominator_claims=denominator_claims,'))
edit('tests/test_stability_four.py',('            # Selected refs scope narrows strictly','''            empty = client.post("/api/search", json={"scope":"selected","query":"calibration"})
            assert empty.json()["status_reason"] == "no_selected_refs"
            assert empty.json()["hits"] == []
            # Selected refs scope narrows strictly'''),('        assert cov_before["denominator_claims"] >= 5','        assert cov_before["denominator_claims"] == 7'),('        assert cov_after["skipped_invalid_value_count"] >= 1','''        assert cov_after["skipped_invalid_value_count"] == 1
        assert cov_after["skipped_items"][0]["row_id"] == body["table"]["rows"][1]["row_id"]
        assert cov_after["denominator_claims"] == 7
        assert cov_after["coverage_ratio"] == round(6 / 7, 4)
        assert cov_after["pass_rate"] == round(5 / 6, 4)'''))
