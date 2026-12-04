# 0.6.0 golden baseline

- Source: commit 437165fc56f325ba8aab8371e4ddc61371fdb23d (organise_sra 0.6.0), `all _test_sra --runinfo tests/fixtures/golden/runinfo.csv` under fake eutils.
- Date pinned to 2026-01-01 by patching organise_sra.{paths,runinfo,table,brief,dist,result,genome}.TODAY.
- Generated once by `python3 tests/golden/gen_v060.py <worktree of 437165f>`. Never regenerate (refuses if v060/ exists).
- Self-check (0.6.0 vs itself, expect `DIFFS: 0`): `python3 tests/golden/gen_v060.py <worktree> --verify`.
- 21 files = 16 compared + 4 empty lists (must not exist in 0.7.0) + run.log (not compared). See `compare.py`.
- Longread fixtures: tests/fixtures/longread/ (4 real BioProjects + expected_*), all134.tsv and knap5.tsv exported 2026-12-04 (project, run, size_MiB).
