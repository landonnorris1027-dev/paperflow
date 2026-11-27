# W1 broken-fence fixture

Two declared slots: `ok_slot` has one ordered fence pair and must remain
readable, while `broken_slot` has a start fence and no end fence. The whole
draft protected text is therefore impossible to compute; the API must report
`baseline.status = "unavailable"` without failing the readable slot.
