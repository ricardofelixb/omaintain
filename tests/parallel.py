#!/usr/bin/env python3
"""Run unittest suites in parallel worker processes with deterministic sharding."""

from __future__ import annotations

import argparse
import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from typing import Dict, List, Optional, Tuple


def parse_shard(spec: str) -> Tuple[int, int]:
    parts = spec.split("/")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise argparse.ArgumentTypeError(f"invalid shard {spec!r}; expected K/N")
    index, total = int(parts[0]), int(parts[1])
    if total < 1 or index < 1 or index > total:
        raise argparse.ArgumentTypeError(f"invalid shard {spec!r}; expected 1 <= K <= N")
    return index, total


def parse_jobs(raw: str) -> int:
    if not raw.isdigit() or int(raw) < 1:
        raise argparse.ArgumentTypeError(f"invalid worker count {raw!r}; expected integer >= 1")
    return int(raw)


def flatten(suite: unittest.TestSuite) -> List[unittest.TestCase]:
    tests: List[unittest.TestCase] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            tests.extend(flatten(item))
        else:
            tests.append(item)
    return tests


def discover(start_dir: str, patterns: List[str]) -> Tuple[List[str], List[unittest.TestCase]]:
    loader = unittest.TestLoader()
    seen: set[str] = set()
    test_ids: List[str] = []
    loader_failures: List[unittest.TestCase] = []
    for pattern in patterns:
        suite = loader.discover(start_dir, pattern=pattern)
        for test in flatten(suite):
            if test.__class__.__module__ == "unittest.loader":
                loader_failures.append(test)
                continue
            test_id = test.id()
            if test_id not in seen:
                seen.add(test_id)
                test_ids.append(test_id)
    test_ids.sort()
    return test_ids, loader_failures


def result_status(result: unittest.TestResult) -> str:
    if result.errors:
        return "ERROR"
    if result.failures:
        return "FAIL"
    if result.unexpectedSuccesses:
        return "unexpected success"
    if result.skipped:
        return f"skipped {result.skipped[0][1]!r}"
    if result.expectedFailures:
        return "expected failure"
    return "ok"


def format_result_blocks(result: unittest.TestResult) -> List[Tuple[str, str, str]]:
    blocks: List[Tuple[str, str, str]] = []
    for test, err in result.errors:
        blocks.append(("ERROR", str(test), err))
    for test, err in result.failures:
        blocks.append(("FAIL", str(test), err))
    for test in result.unexpectedSuccesses:
        blocks.append(("UNEXPECTED SUCCESS", str(test), ""))
    return blocks


def run_worker(start_dir: str, read_fd: int, write_fd: int) -> int:
    os.set_inheritable(read_fd, False)
    os.set_inheritable(write_fd, False)
    if os.environ.get("PYTHONDONTWRITEBYTECODE"):
        sys.dont_write_bytecode = True
    sys.path.insert(0, start_dir)
    loader = unittest.TestLoader()
    with os.fdopen(read_fd, "r", encoding="utf-8") as reader, os.fdopen(write_fd, "w", encoding="utf-8") as writer:
        for line in reader:
            test_id = json.loads(line)
            suite = loader.loadTestsFromNames([test_id])
            result = unittest.TestResult()
            suite.run(result)
            payload = {
                "ran": result.testsRun,
                "status": result_status(result),
                "blocks": format_result_blocks(result),
                "failures": len(result.failures),
                "errors": len(result.errors),
                "skipped": len(result.skipped),
                "expected_failures": len(result.expectedFailures),
                "unexpected_successes": len(result.unexpectedSuccesses),
            }
            writer.write(json.dumps(payload) + "\n")
            writer.flush()
    return 0


def read_capture(stream: tempfile._TemporaryFileWrapper) -> str:
    stream.flush()
    stream.seek(0)
    return stream.read().decode("utf-8", "replace")


def print_blocks(blocks: List[Tuple[str, str, str]], out: io.TextIOBase) -> None:
    sep = "=" * 70
    sub_sep = "-" * 70
    for flavour, desc, err in blocks:
        out.write(f"{sep}\n{flavour}: {desc}\n{sub_sep}\n")
        if err:
            out.write(err)
            if not err.endswith("\n"):
                out.write("\n")


def run_parallel(args: argparse.Namespace) -> int:
    start_dir = os.path.abspath(args.start_directory)
    sys.path.insert(0, start_dir)
    patterns = args.pattern or ["test_*.py"]
    started = time.monotonic()

    test_ids, loader_failures = discover(start_dir, patterns)
    if args.shard is not None:
        shard_index, shard_total = args.shard
        selected = test_ids[shard_index - 1 :: shard_total]
    else:
        selected = test_ids

    lock = threading.Lock()
    completed = 0
    totals: Dict[str, int] = {
        "ran": 0,
        "failures": 0,
        "errors": 0,
        "skipped": 0,
        "expected_failures": 0,
        "unexpected_successes": 0,
    }
    blocks: List[Tuple[str, str, str]] = []

    for test in loader_failures:
        res = unittest.TestResult()
        test.run(res)
        totals["ran"] += res.testsRun
        totals["failures"] += len(res.failures)
        totals["errors"] += len(res.errors)
        totals["skipped"] += len(res.skipped)
        totals["expected_failures"] += len(res.expectedFailures)
        totals["unexpected_successes"] += len(res.unexpectedSuccesses)
        blocks.extend(format_result_blocks(res))
        if args.verbose:
            sys.stderr.write(f"{test.id()} ... {result_status(res)}\n")
            sys.stderr.flush()

    work: "queue.Queue[str]" = queue.Queue()
    for test_id in selected:
        work.put(test_id)

    worker_count = min(args.jobs, len(selected))
    worker_cmd = [sys.executable, "-I"]
    if sys.dont_write_bytecode or os.environ.get("PYTHONDONTWRITEBYTECODE"):
        worker_cmd.append("-B")
    worker_cmd.extend([os.path.abspath(__file__), "--worker", start_dir])

    def record_error(name: str, detail: str, count_run: bool = False) -> None:
        with lock:
            if count_run:
                totals["ran"] += 1
            totals["errors"] += 1
            blocks.append(("ERROR", name, detail))
            if args.verbose:
                sys.stderr.write(f"{name} ... ERROR\n")
                sys.stderr.flush()

    def worker_loop() -> None:
        nonlocal completed
        if work.empty():
            return
        current: Optional[str] = None
        unowned_fds: List[int] = []
        try:
            with tempfile.TemporaryFile() as tmp_out, tempfile.TemporaryFile() as tmp_err:
                p2c_r, p2c_w = os.pipe()
                unowned_fds.extend((p2c_r, p2c_w))
                c2p_r, c2p_w = os.pipe()
                unowned_fds.extend((c2p_r, c2p_w))
                proc: Optional[subprocess.Popen[bytes]] = None
                try:
                    proc = subprocess.Popen(
                        [*worker_cmd, str(p2c_r), str(c2p_w)],
                        pass_fds=(p2c_r, c2p_w),
                        stdout=tmp_out,
                        stderr=tmp_err,
                    )
                finally:
                    for fd in (p2c_r, c2p_w):
                        unowned_fds.remove(fd)
                        os.close(fd)

                assert proc is not None
                crashed = False
                crash_note = ""
                writer = os.fdopen(p2c_w, "w", encoding="utf-8")
                unowned_fds.remove(p2c_w)
                try:
                    reader = os.fdopen(c2p_r, "r", encoding="utf-8")
                    unowned_fds.remove(c2p_r)
                    try:
                        while True:
                            try:
                                current = work.get_nowait()
                            except queue.Empty:
                                current = None
                                break
                            writer.write(json.dumps(current) + "\n")
                            writer.flush()
                            line = reader.readline()
                            if not line:
                                crashed = True
                                break
                            payload = json.loads(line)
                            with lock:
                                completed += 1
                                totals["ran"] += payload["ran"]
                                totals["failures"] += payload["failures"]
                                totals["errors"] += payload["errors"]
                                totals["skipped"] += payload["skipped"]
                                totals["expected_failures"] += payload["expected_failures"]
                                totals["unexpected_successes"] += payload["unexpected_successes"]
                                blocks.extend(tuple(block) for block in payload["blocks"])
                                if args.verbose:
                                    sys.stderr.write(f"{current} ... {payload['status']}\n")
                                    sys.stderr.flush()
                    finally:
                        reader.close()
                except (BrokenPipeError, OSError, ValueError) as exc:
                    crashed = True
                    crash_note = f"{type(exc).__name__}: {exc}"
                finally:
                    writer.close()

                try:
                    returncode = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    returncode = proc.wait()

                if crashed or returncode != 0:
                    captured = read_capture(tmp_out) + read_capture(tmp_err)
                    detail = f"worker exited with code {returncode}"
                    if crash_note:
                        detail += f" ({crash_note})"
                    if captured:
                        detail += f"\n{captured}"
                    if crashed and current is not None:
                        with lock:
                            completed += 1
                    record_error(current or "worker", detail + "\n", count_run=crashed)
        except Exception:
            if current is not None:
                with lock:
                    completed += 1
            record_error(current or "worker", traceback.format_exc(), count_run=False)
        finally:
            for fd in unowned_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass

    threads = [threading.Thread(target=worker_loop) for _ in range(worker_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    missing = len(selected) - completed
    if missing > 0 or not work.empty():
        record_error("runner", f"{max(missing, work.qsize())} assigned test(s) did not run\n")

    elapsed = time.monotonic() - started
    if blocks:
        sys.stderr.write("\n")
        print_blocks(blocks, sys.stderr)
    sys.stderr.write(f"\n{'-' * 70}\n")
    noun = "test" if totals["ran"] == 1 else "tests"
    sys.stderr.write(f"Ran {totals['ran']} {noun} in {elapsed:.3f}s\n\n")

    info: List[str] = []
    failed = bool(totals["failures"] or totals["errors"] or totals["unexpected_successes"])
    if totals["failures"]:
        info.append(f"failures={totals['failures']}")
    if totals["errors"]:
        info.append(f"errors={totals['errors']}")
    if totals["skipped"]:
        info.append(f"skipped={totals['skipped']}")
    if totals["expected_failures"]:
        info.append(f"expected failures={totals['expected_failures']}")
    if totals["unexpected_successes"]:
        info.append(f"unexpected successes={totals['unexpected_successes']}")

    if failed:
        sys.stderr.write(f"FAILED ({', '.join(info)})\n")
        return 1
    if info:
        sys.stderr.write(f"OK ({', '.join(info)})\n")
    else:
        sys.stderr.write("OK\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run unittest suites in parallel with deterministic sharding.")
    parser.add_argument("-s", "--start-directory", default="tests")
    parser.add_argument("-p", "--pattern", action="append")
    parser.add_argument("-j", "--jobs", type=parse_jobs, default=os.cpu_count() or 1)
    parser.add_argument("--shard", type=parse_shard)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--worker", nargs=3, metavar=("START_DIR", "READ_FD", "WRITE_FD"))
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.worker is not None:
        start_dir, read_fd, write_fd = args.worker
        return run_worker(start_dir, int(read_fd), int(write_fd))
    return run_parallel(args)


if __name__ == "__main__":
    raise SystemExit(main())
