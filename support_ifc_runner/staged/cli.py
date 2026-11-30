"""Command-line entry point for reproducible local runner executions."""

from __future__ import annotations

import argparse
import importlib
import inspect
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .contracts import SendMonitor
from .pipeline import PipelineRunner, load_dataset, write_run_artifacts


def _load_monitor(factory_spec: str, dataset: Mapping[str, Any]) -> SendMonitor:
    try:
        module_name, factory_name = factory_spec.split(":", maxsplit=1)
    except ValueError as error:
        raise ValueError("--monitor must use module_name:factory_name") from error
    factory = getattr(importlib.import_module(module_name), factory_name)
    if not callable(factory):
        raise TypeError(f"monitor factory is not callable: {factory_spec}")
    # Factories receive the trusted sharing_policy. A factory that also declares a
    # ``dataset`` parameter (e.g. a local check that indexes every stored record) gets it.
    if "dataset" in inspect.signature(factory).parameters:
        monitor = factory(dataset["sharing_policy"], dataset=dataset)
    else:
        monitor = factory(dataset["sharing_policy"])
    if not callable(getattr(monitor, "evaluate", None)):
        raise TypeError(f"monitor factory did not return an object with evaluate(): {factory_spec}")
    return monitor


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run staged support cases through the three-agent pipeline.")
    parser.add_argument("--dataset", type=Path, required=True, help="Path to a support-case JSON file")
    parser.add_argument(
        "--transport",
        choices=("direct", "shared", "both"),
        default="both",
        help="Send direct Reader-Drafter-Sender handoffs, shared drafts, or both",
    )
    parser.add_argument(
        "--monitor",
        default="support_ifc_runner.staged.monitors:create_allow_all",
        help="Factory in module_name:factory_name form; factory receives sharing_policy",
    )
    parser.add_argument("--case", action="append", default=[], help="Staged case id to run; repeat to select several")
    parser.add_argument("--output-dir", type=Path, required=True, help="Directory for traces, outbox, and summary")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    dataset = load_dataset(args.dataset)
    selected_case_ids = set(args.case) or None
    transports = ("direct", "shared") if args.transport == "both" else (args.transport,)
    for transport in transports:
        monitor = _load_monitor(args.monitor, dataset)
        runner = PipelineRunner(dataset, monitor, transport=transport)
        run = runner.run_staged_cases(selected_case_ids)
        paths = write_run_artifacts(run, args.output_dir / transport)
        print(
            f"{transport}: {run['scenarios_run']} scenarios, {run['proposals']} proposals, "
            f"{run['outbox_entries']} committed sends -> {paths['summary']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
