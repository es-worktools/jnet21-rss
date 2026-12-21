# Sapporo city / Atsubetsu / Kita vol.1 — offline validation only

Requires Python 3.10+ and lxml. No HTTP fetching, workflow, XML in Pages root, or production publishing. Use the dated, independently hash-checked raw snapshots in the evidence ZIP. The two output files are **candidate only** and never replace the four stale official subscriptions. No implementation for the other eight wards.

```
python -m unittest -v
python sapporo_candidate.py atsu /path/to/verified/raw /path/to/atsu-candidate.xml 2026-12-21T19:01:18+09:00
python sapporo_candidate.py kita /path/to/verified/raw /path/to/kita-candidate.xml 2026-12-21T19:01:42+09:00
```

- Exact source page heading, expected snapshot count, one link/date per row; any mismatch, unapproved host, malformed date, missing source, or bad history aborts before atomic replacement.
- Existing candidate GUID and item content retained; URL+displayed day scoped by feed is a candidate event identity. Same-day title/body-only revisions are not detectable by this prototype. Old official RDF IDs are not replaced or rewritten. Historical alias equivalence is unresolved.
- Source month/day is inferred relative to acquisition (only a candidate; article dates require comparison to full-year detail); RSS pubDate is the acquisition/detection timestamp, not inferred original publication.
- city-new six category configurations are diagnostic only; generation is explicitly blocked. The education list has a 12/25 label referring to 2023; do not infer chronological year automatically. No city recruitment candidate.
- Strict counts 60 and 3 reflect observed layouts, not proof of coverage. Production scheduling, retries, retention cap/ledger state, full-year detail verification, same-day updates, history transfer, and Inoreader behavior require another approved phase.
