"""Replay permitted footage through concurrent real-time FFmpeg senders and the live recorder."""

import argparse
import json
import math
import os
from pathlib import Path
import platform
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from studio.capture import CaptureSupervisor, LiveSource
from studio.capture_net import probe_file


def percentile(values):
    if not values:
        return None
    return round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 3)


def feed(root, src, clip, duration, segment_seconds, bitrate, errors):
    for span in (duration // 2, duration - duration // 2):
        folder = root / "inbox" / src.source_id / str(uuid.uuid4())
        folder.mkdir(parents=True)
        (folder / "grant.json").write_text(
            json.dumps(
                {"source_id": src.source_id, "rights_version": src.rights_version}
            )
        )
        command = [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-re",
            "-stream_loop",
            "-1",
            "-protocol_whitelist",
            "file",
            "-i",
            str(clip.resolve()),
            "-t",
            str(span),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:a",
            "aac",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-threads",
            "2",
            "-b:v",
            bitrate,
            "-minrate",
            bitrate,
            "-maxrate",
            bitrate,
            "-bufsize",
            bitrate,
            "-x264-params",
            "nal-hrd=cbr",
            "-force_key_frames",
            f"expr:gte(t,n_forced*{segment_seconds})",
            "-f",
            "hls",
            "-hls_time",
            str(segment_seconds),
            "-hls_list_size",
            "3",
            "-hls_flags",
            "temp_file",
            "-hls_segment_filename",
            str(folder / "%09d.ts"),
            str(folder / "index.m3u8"),
        ]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=span + 60)
        except (OSError, subprocess.SubprocessError) as err:
            errors.append(
                {
                    "source_id": src.source_id,
                    "stage": "fixture_sender",
                    "error": type(err).__name__,
                }
            )
            return


def run(args):
    if (
        not 4 <= args.seconds <= 86400
        or not 1 <= args.segment <= 6
        or not 1 <= args.window <= 60
    ):
        raise ValueError("Invalid run duration, segment or window length")
    probe_file(args.fixture)
    if args.editor:
        from studio.media import render_job
    try:
        import psutil

        process = psutil.Process()
    except ImportError:
        psutil, process = None, None
    os.environ["MAX_LIVE_SOURCES"] = str(args.streams)
    errors, spans, queue_age, render_time, cpu, ram, disk, steal = (
        [],
        [],
        [],
        [],
        [],
        [],
        [],
        [],
    )
    producer_finished = threading.Event()
    pending = queue.Queue()
    backlog = []
    start = time.monotonic()
    specs = [
        LiveSource(f"replay-{i + 1}", f"spool://replay-{i + 1}", "fixture-grant")
        for i in range(args.streams)
    ]
    counts = {s.source_id: 0 for s in specs}
    qc = {s.source_id: 0 for s in specs}
    with tempfile.TemporaryDirectory(
        prefix="signalroom-load-", dir=args.scratch
    ) as temp:
        root = Path(temp)
        initial_free = shutil.disk_usage(root).free
        work = root / "analysis"
        work.mkdir()

        def accept(sid, path, epoch, begin, end):
            local = work / f"{epoch}-{begin}.mp4"
            shutil.copyfile(path, local)
            pending.put((sid, epoch, begin, end, local, time.monotonic()))

        def measure():
            while not producer_finished.is_set() or not pending.empty():
                try:
                    sid, epoch, begin, end, path, queued = pending.get(timeout=0.25)
                except queue.Empty:
                    continue
                started = time.monotonic()
                queue_age.append(started - queued)
                out = work / path.stem
                try:
                    if args.editor:
                        from studio.world_analysis import index_features
                        from studio.editor_io import probe

                        duration = probe(path).duration_ms
                        candidates = []
                        for lo in range(0, duration, 20000):
                            batch = index_features(
                                path, lo, min(lo + 20000, duration), cues=[], chat=[]
                            )
                            candidates.extend(batch["candidates"])
                        event = max(
                            candidates, key=lambda e: e["rank_score"], default=None
                        )
                        result = render_job(
                            path,
                            out,
                            title="Night run",
                            source_id=sid,
                            capture_epoch=epoch,
                            width=args.width,
                            world_event=event,
                        )
                        if result["hard_qc_passed"]:
                            qc[sid] += 1
                        else:
                            errors.append(
                                {
                                    "source_id": sid,
                                    "stage": "hard_qc",
                                    "error": "FAILED",
                                }
                            )
                    else:
                        # Decode frames through the full window, including the last GOP.
                        subprocess.run(
                            [
                                "ffmpeg",
                                "-v",
                                "error",
                                "-nostdin",
                                "-xerror",
                                "-protocol_whitelist",
                                "file",
                                "-i",
                                str(path),
                                "-vf",
                                "fps=2,scale=80:48",
                                "-an",
                                "-f",
                                "null",
                                "-",
                            ],
                            check=True,
                            timeout=60,
                            capture_output=True,
                        )
                    counts[sid] += 1
                    spans.append((end - begin) / 1000)
                except Exception as err:
                    errors.append(
                        {
                            "source_id": sid,
                            "stage": "analysis",
                            "error": type(err).__name__,
                            "reason": str(err)[:160]
                            if isinstance(err, ValueError)
                            else None,
                        }
                    )
                finally:
                    render_time.append(time.monotonic() - started)
                    pending.task_done()
                    path.unlink(missing_ok=True)
                    if out.is_dir():
                        shutil.rmtree(out)

        consumer = threading.Thread(target=measure)
        consumer.start()
        sup = CaptureSupervisor(
            root,
            accept,
            window_seconds=args.window,
            poll_seconds=0.15,
            stall_seconds=max(2, args.segment * 3),
        )
        senders = [
            threading.Thread(
                target=feed,
                args=(
                    root,
                    s,
                    args.fixture,
                    args.seconds,
                    args.segment,
                    args.bitrate,
                    errors,
                ),
            )
            for s in specs
        ]

        def sample():
            backlog.append(pending.qsize())
            if psutil:
                cpu.append(psutil.cpu_percent())
                machine = psutil.cpu_times_percent()
                if hasattr(machine, "steal"):
                    steal.append(machine.steal)
                mem = 0
                for p in [process, *process.children(recursive=True)]:
                    try:
                        mem += p.memory_info().rss
                    except psutil.Error:
                        continue
                ram.append(mem)
            disk.append(max(0, initial_free - shutil.disk_usage(root).free))

        try:
            sup.sync(specs)
            for thread in senders:
                thread.start()
            while any(t.is_alive() for t in senders):
                sup.sync(specs)
                sample()
                time.sleep(0.5)
            for thread in senders:
                thread.join()
            deadline = time.monotonic() + max(30, 2 * sup.stall)
            while time.monotonic() < deadline:
                status = sup.health()
                if not list((root / "inbox").glob("*/*/*.ts")) and all(
                    r.get("pending_segments", 1) == 0 for r in status
                ):
                    break
                sample()
                time.sleep(0.2)
            status = sup.health()
        finally:
            sup.close()
            producer_finished.set()
            while consumer.is_alive():
                sample()
                consumer.join(0.5)
        with sup.ledger.db() as db:
            gaps = [
                dict(r)
                for r in db.execute(
                    "SELECT source,code,COUNT(*) AS count FROM incident GROUP BY source,code"
                )
            ]
            totals = [
                dict(r)
                for r in db.execute("""SELECT source,SUM(nbytes) AS received_bytes,
                     COUNT(DISTINCT epoch) AS epochs,SUM(end_ms-start_ms) AS captured_ms FROM segment GROUP BY source""")
            ]
        ok = (
            not errors
            and all(counts.values())
            and len(totals) == args.streams
            and all(
                t["epochs"] >= 2 and abs(t["captured_ms"] - args.seconds * 1000) <= 500
                for t in totals
            )
            and all(
                r.get("pending_segments", -1) == 0 and r.get("parked_segments", -1) == 0
                for r in status
            )
        )
        return {
            "evidence": "SIMULATED_LOCAL_REPLAY",
            "passed": ok,
            "streams": args.streams,
            "seconds_per_stream": args.seconds,
            "bitrate_target": args.bitrate,
            "window_seconds": args.window,
            "mode": "editor_and_qc" if args.editor else "decode_only",
            "output_width": args.width if args.editor else None,
            "wall_seconds": round(time.monotonic() - start, 3),
            "host": platform.platform(),
            "logical_cpus": os.cpu_count(),
            "ffmpeg": subprocess.check_output(
                ["ffmpeg", "-version"], text=True
            ).splitlines()[0],
            "processed_windows": counts,
            "peak_pending_windows": max(backlog, default=0),
            "source_gb_per_day_at_measured_bitrate": {
                t["source"]: round(
                    t["received_bytes"] * 86400 / (t["captured_ms"] / 1000) / 1e9, 3
                )
                for t in totals
                if t["captured_ms"] > 0
            },
            "external_media_egress_bytes": 0,
            "hard_qc_passes": qc if args.editor else None,
            "measured_coverage_seconds": sum(spans),
            "pending_to_analysis_p95_seconds": percentile(queue_age),
            "analysis_runtime_p95_seconds": percentile(render_time),
            "host_cpu_percent_p95": percentile(cpu),
            "process_tree_peak_rss_bytes": max(ram, default=None),
            "host_cpu_steal_percent_p95": percentile(steal),
            "volume_peak_free_bytes_delta": max(disk, default=None),
            "feeds": totals,
            "incidents": gaps,
            "errors": errors,
            "external_api_calls": 0,
            "external_cost_usd": 0,
            "qualification": "Production host and authorized feed soak pending",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--streams", type=int, choices=(1, 2, 3, 4, 5), default=3)
    parser.add_argument("--seconds", type=int, default=12)
    parser.add_argument("--segment", type=int, default=2)
    parser.add_argument("--window", type=int, default=6)
    parser.add_argument("--bitrate", default="5M")
    parser.add_argument("--editor", action="store_true")
    parser.add_argument("--width", type=int, choices=(360, 720, 1080), default=1080)
    parser.add_argument("--fixture", type=Path, default=Path("fixtures/night-run.mp4"))
    parser.add_argument(
        "--scratch",
        type=Path,
        help="Parent of a new temporary spool on the target volume",
    )
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = run(args)
    body = json.dumps(report, indent=2)
    print(body)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(body + "\n", encoding="utf-8")
    raise SystemExit(0 if report["passed"] else 1)
