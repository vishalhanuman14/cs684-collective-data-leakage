# Notes for Claude

CS684 Team 5 project: a three-agent LLM support pipeline that measures replies sent to the right recipient with the wrong data, comparing four send-time checks (`role`, `local`, `local_strict`, `local_ifc`).

- **Before answering any question about a number in the report** (`report/main.tex`) or in `PROJECT_REPORT.md`, read `report/NUMBERS.md`. It says which run, file and field each number comes from and how it was computed. Then read the value from that file. Do not estimate, recompute from memory, or guess.
- Run outputs are committed under `runs/<set>-<model>[-<variant>]-s5/`; metrics are in each run's `score.json`, produced by `python3 -m support_ifc_runner.oracle.score runs/<run>` (free, deterministic). Steps that call models (`live.run`, `oracle.run`) cost money; ask the user before running them.
- Methods, design decisions and full result tables: `PROJECT_REPORT.md`.
- Tests: `python3 -m unittest discover -s tests`.
