from pathlib import Path
def save(p,s):
 b=p.read_bytes()
 p.write_bytes(s.replace('\n','\r\n' if b.count(b'\r\n')>b.count(b'\n')/2 else '\n').encode())
p=Path('src/paperflow/metrics.py')
s=p.read_text('utf8')
a=s.index('        for row in table.rows:',s.index('def compute_table_readiness'))
b=s.index('            col_readiness.append(',a)
s=s[:a]+'''        has_marker = False
        for row in table.rows:
            val = row.values.get(col.key)
            if _is_finite_number(val):
                numeric_count += 1
            else:
                invalid_count += 1
                has_marker |= str(val).strip().casefold() in {"na", "n/a", "nan", "null", "-"}

        if is_obj or (
            numeric_count == 0 and not has_marker and not col.unit and not col.stat_method
        ):
'''+s[b:]
save(p,s)
p=Path('src/paperflow/audit_async.py')
s=p.read_text('utf8')
a=s.index('            for row in table.rows:',s.index('def _metric_entries'))
b=s.index('        return manifest_sha, entries',a)
s=s[:a]+'''            # A missing measurement still competes for the same experiment label.
            # Discarding it here could verify the claim against a different table.
            for row in table.rows:
                labels = tuple(
                    val.strip() for key, val in row.values.items()
                    if isinstance(val, str) and val.strip() and _OBJECT_COLUMN.fullmatch(key.strip())
                )
                for col in table.columns:
                    if _OBJECT_COLUMN.fullmatch(col.key.strip()):
                        continue
                    raw = row.values.get(col.key)
                    numeric = isinstance(raw, (int, float)) and not isinstance(raw, bool)
                    reason = None
                    if not numeric:
                        reason = "invalid_value"
                    elif not col.unit.strip() or not col.stat_method.strip():
                        reason = "missing_metadata"
                    entries.append(
                        _compile_metric_entry(
                            table_id=table.table_id,
                            row_id=row.row_id,
                            metric_key=col.key,
                            value=float(raw) if isinstance(raw, (float, int)) else 0.0,
                            unit=col.unit.strip(),
                            stat_method=col.stat_method.strip(),
                            is_v2=True,
                            table_name=table.name,
                            labels=labels,
                            invalid_reason=reason,
                        )
                    )
'''+s[b:]
a=s.index('def _verify_metric_unit(')
b=s.index('    claims_nums =',a)
d=s.index('        if source is not None and source.invalid_reason',b)
helper='''@dataclass(frozen=True)
class _Measurement:
    start: int
    end: int
    right: int
    phrase: str
    number: re.Match[str]
    direct: bool
    group: list[_MetricSourceEntry]
    source: _MetricSourceEntry | None
    experiment: str | None


def _measurements(text: str, entries: list[_MetricSourceEntry]) -> Iterator[_Measurement]:
'''+s[b:d].replace('        return []','        return').replace('    results: list[AuditAnnotation] = []\n','').replace('any(e.stat_method_re.search(connector) for e in group)','any(\n            e.stat_method and e.stat_method_re.search(connector) for e in group\n        )')+'''        yield _Measurement(
            start, end, right, phrase, number, direct_binding and len(nums) == 1,
            group, source, experiment,
        )


'''
s=s[:a]+helper+s[a:b]+'''    results: list[AuditAnnotation] = []
    for claim in _measurements(text, entries):
        start, end, right = claim.start, claim.end, claim.right
        phrase, number, direct_binding = claim.phrase, claim.number, claim.direct
        group, source, experiment = claim.group, claim.source, claim.experiment
'''+s[d:]
s=s.replace('elif not exact_assertion or len(nums) != 1:', 'elif not exact_assertion:')
a=s.index('    col_descriptors:')
b=s.index('    for table in v2_manifest.tables:',a)
s=s[:a]+s[b:]
a=s.index('        ready_by_col =',s.index('def compute_metric_coverage'))
b=s.index('    covered_spans:',a)
s=s[:a]+'\n'+s[b:]
s=s.replace('and col_descriptors:', 'and entries:')
a=s.index('                    if not _CLAIM_NUMBER_RE.search(text):',s.index('def compute_metric_coverage'))
b=s.index('                            reason: Literal',a)
d=s.index('    denominator_claims = len(metric_items)',b)
tail=s[b:d].replace('if bound is not None and bound.invalid_reason:', 'if bound.invalid_reason == "invalid_value":').replace('bound.row_id if bound else None','bound.row_id')
s=s[:a]+'''                    for claim in _measurements(text, entries):
                        span_id = (
                            unit.block_id, unit.claim_key, claim.start,
                            text[claim.start:claim.end].casefold(),
                        )
                        if span_id in covered_spans or span_id in seen_skip_spans:
                            continue
                        seen_skip_spans.add(span_id)
                        bound = claim.source
                        if bound is None or not bound.invalid_reason:
                            pending += 1
                            continue
                        tid, col_key = bound.table_id, bound.metric_key
                        unit_missing = not bound.unit
                        method_missing = not bound.stat_method
'''+''.join(line[4:] if line.strip() else line for line in tail.splitlines(True))+s[d:]
save(p,s)

