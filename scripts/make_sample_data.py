"""Write a few small, synthetic scope-profiler files into ``data/``.

They let a fresh copy of this template build its site without any real profiling data. A fork
replaces this step with fetching its own files (see ``fetch_data.sh``).

The files are written with scope-profiler's own writer, from a made-up model of a solver that
scales well and of one whose communication grows with the rank count. One run, ``turbulence``, also
carries what a profile can hold beyond timings (tags, the source of a region, a line profile,
LIKWID counters and Linux perf events), so every section of the report pages has something to show.

The ``pic-strong`` case is laid out as ``scope-profiler jobs --upload`` leaves it in a results
repository (``case_metadata.json``, ``run*/run_metadata.json``, ``run*/profiling_data.h5``): runs on
two clusters, a failed run, a regression, a GPU variant, time per unit of work, a library's opt-in
regions and MPI collectives, for the pages a real code's profiling jobs produce.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
from scope_profiler.h5writer import ProfilingWriter
from scope_profiler.likwid_data import LikwidRegionResult
from scope_profiler.mpi_wrappers import format_mpi_region
from scope_profiler.perf_events import PerfEventTotals
from scope_profiler.profile_manager import RankPayload

DATA = Path(__file__).resolve().parent.parent / "data"
MS = 1_000_000  # nanoseconds per millisecond

SOLVER_SOURCE = """\
def solve(u, rhs, omega=0.8):
    for _ in range(10):
        residual = rhs - apply_operator(u)
        u = u + omega * residual
    return u
"""


RUN_SCRIPT = """\
\"\"\"Landau damping of a Langmuir wave with a Vlasov-Ampere solver: the script both runs use.\"\"\"

import sys

import yaml
from scope_profiler import ProfileManager


def main(parameter_file):
    with open(parameter_file) as handle:
        parameters = yaml.safe_load(handle)
    with ProfileManager.session(label=parameters["label"]):
        with ProfileManager.region("setup"):
            state = initialise(parameters)
        for _ in range(parameters["steps"]):
            with ProfileManager.region("solve"):
                state = advance(state, parameters["dt"])
            with ProfileManager.region("exchange"):
                exchange_halos(state)


if __name__ == "__main__":
    main(sys.argv[1])
"""

PARAMETERS = """\
# Landau damping of a Langmuir wave, k = 0.5, 1 percent perturbation
label: {device} node
device: {device}
mpi_ranks: {ranks}
omp_threads: {threads}
steps: 10
dt: 0.05
grid:
  cells: [128, 128, 128]
  particles_per_cell: 128000
"""


def _density_figure(name: str, color: str, peak: float) -> str:
    """A small SVG line plot, standing in for a figure a simulation wrote beside its profile."""
    points = " ".join(
        f"{40 + 5.2 * i:.1f},{150 - 110 * peak * math.exp(-0.5 * ((i - 25) / 7) ** 2) * (1 + 0.1 * math.cos(i / 2)):.1f}"
        for i in range(51)
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180" font-family="sans-serif" font-size="10">'
        '<rect width="320" height="180" fill="white"/>'
        '<path d="M40 150H300M40 150V20" stroke="#444" fill="none"/>'
        f'<polyline points="{points}" stroke="{color}" stroke-width="2" fill="none"/>'
        f'<text x="170" y="14" text-anchor="middle">Density profile, {name}</text>'
        '<text x="170" y="172" text-anchor="middle">x</text></svg>\n'
    )


def _spans(calls, gpu=None):
    """``{name: (starts, ends)}`` as the int64 arrays the writer takes.

    A region in ``gpu`` (``{name: [nanoseconds per call]}``) also gets the time its calls
    kept the GPU busy, as a third array.
    """
    gpu = gpu or {}
    regions = {}
    for name, (starts, ends) in calls.items():
        if not starts:
            continue
        arrays = (np.array(starts, dtype=np.int64), np.array(ends, dtype=np.int64))
        if name in gpu:
            arrays = (*arrays, np.array(gpu[name], dtype=np.int64))
        regions[name] = arrays
    return regions


def _rank_calls(rank_jitter, ranks, solve_ms, comm_ms, gpu=False):
    """One rank's timeline, and its GPU times: ``setup``, ten ``solve`` calls and the
    ``exchange`` after each; on a GPU also the ``copy_to_device`` before the first."""
    names = ("session", "simulation", "setup", "copy_to_device", "solve", "exchange")
    calls = {name: ([], []) for name in names}
    gpu_ns = {"solve": [], "copy_to_device": []} if gpu else {}
    setup = int(4 * MS)
    clock = 2 * MS
    calls["setup"][0].append(clock)
    calls["setup"][1].append(clock + setup)
    clock += setup
    if gpu:
        copy = int(3 * MS)
        calls["copy_to_device"][0].append(clock)
        calls["copy_to_device"][1].append(clock + copy)
        gpu_ns["copy_to_device"].append(int(copy * 0.85))
        clock += copy
    for _ in range(10):
        work = int(solve_ms * MS * rank_jitter)
        calls["solve"][0].append(clock)
        calls["solve"][1].append(clock + work)
        if gpu:
            gpu_ns["solve"].append(int(work * 0.93))
        clock += work
        if ranks > 1:
            wait = int(comm_ms * MS)
            calls["exchange"][0].append(clock)
            calls["exchange"][1].append(clock + wait)
            clock += wait
    calls["simulation"][0].append(2 * MS)
    calls["simulation"][1].append(clock)
    calls["session"][0].append(0)
    calls["session"][1].append(clock + 2 * MS)
    return {"scope_profiler.session": calls.pop("session"), **calls}, gpu_ns


def _extras(solve_ns):
    """What the showcase run carries beyond its timings."""
    return {
        "tags": {"solve": ("physics", "hot")},
        "sources": {"solve": ("kernels/solver.py", 12, SOLVER_SOURCE)},
        "line_profile": [
            {
                "region": "solve",
                "filename": "kernels/solver.py",
                "function": "solve",
                "first_lineno": 12,
                "line_numbers": np.array([13, 14, 15, 16]),
                "hits": np.array([10, 10, 10, 10]),
                "times": np.array([3.0, 60.0, 31.0, 6.0]) * solve_ns / 100.0,
                "unit": 1e-9,
                "source": SOLVER_SOURCE.rstrip("\n"),
                "source_first_lineno": 12,
            }
        ],
        "likwid": {
            "solve": LikwidRegionResult(
                tag="solve",
                group_id=0,
                group_name="FLOPS_DP",
                cpus=[0],
                times=np.asarray([solve_ns * 1e-9]),
                call_counts=np.asarray([10]),
                event_names=[
                    "INSTR_RETIRED_ANY",
                    "CPU_CLK_UNHALTED_CORE",
                    "FP_ARITH_INST_RETIRED_256B_PACKED_DOUBLE",
                ],
                counter_names=["FIXC0", "FIXC1", "PMC0"],
                events=np.asarray([[4.2e9, 3.1e9, 6.5e8]]),
                metric_names=["CPI", "DP [MFLOP/s]"],
                metrics=np.asarray([[0.74, 5200.0]]),
                source="full_api",
            )
        },
        "perf_events": {
            "solve": PerfEventTotals(
                calls=10,
                values={
                    "cycles": 3_100_000_000,
                    "instructions": 4_200_000_000,
                    "cache-misses": 1_800_000,
                },
            )
        },
    }


def write_run(
    path: Path,
    ranks: int,
    *,
    solve_ms: float,
    comm_ms: float,
    seed: int,
    extras=False,
    threads: int = 1,
    gpu: bool = False,
    chip: str = "synthetic CPU",
):
    """Write one run of ``ranks`` MPI ranks of ``threads`` OpenMP threads each, on a GPU or not."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    metadata = {
        "mpi_size": ranks,
        "omp_num_threads": threads,
        "num_nodes": max(1, math.ceil(ranks * threads / 4)),
        "total_cores": ranks * threads,
        "timestamp": "2026-10-17T12:00:00Z",
        "scope_profiler_version": "sample",
        "platform": "synthetic",
        "chip_information": chip,
    }
    with ProfilingWriter(path, metadata) as writer:
        for rank in range(ranks):
            jitter = 1.0 + 0.04 * rng.standard_normal()
            payload = {}
            if extras and rank == 0:
                payload = _extras(int(solve_ms * MS * 10 * jitter))
            calls, gpu_ns = _rank_calls(jitter, ranks, solve_ms, comm_ms, gpu)
            writer.write_rank(
                rank,
                RankPayload(
                    regions=_spans(calls, gpu_ns),
                    likwid=payload.get("likwid", {}),
                    likwid_environment={},
                    perf_events=payload.get("perf_events"),
                    sources=payload.get("sources"),
                    tags=payload.get("tags"),
                    line_profile=payload.get("line_profile"),
                ),
            )


PIC_SCRIPT = """\\
\\"\\"\\"A particle-in-cell step on markers, the script every run of the pic-strong case runs.\\"\\"\\"

import argparse

import scope_profiler as sp


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile-out")
    parser.add_argument("--backend", default="numpy")
    parser.add_argument("--markers", type=int, default=4_000_000)
    args = parser.parse_args()
    # mylib's regions are opt-in: only recorded because its tag is enabled here
    sp.setup(enable_tags=["mylib"], profile_mpi_calls=True, file=args.profile_out)
    state = initialise(args.markers, args.backend)
    for _ in range(STEPS):
        with sp.region("step"):
            deposit(state)  # mylib.deposit
            exchange_halos(state)  # mylib.halo_exchange
            with sp.work(state.local_markers, "particle-steps"), sp.region("push"):
                push(state)
            state.comm.allreduce(state.energy)  # recorded as an MPI region
    sp.finalize()


if __name__ == "__main__":
    main()
"""

#: The executions of the pic-strong case: (time, commit, cluster, speed of the machine, slowdown
#: of the code, failed launch ids). The last run on raven got slower, the 2026-11-23 run on
#: pitagora lost its np8 run to the time limit.
PIC_EXECUTIONS = (
    ("2026-11-02T21:04:11", "4f1c2a9e", "raven", 1.00, 1.00, ()),
    ("2026-11-09T21:02:57", "7d03b6c1", "pitagora", 0.82, 1.00, ()),
    ("2026-11-16T21:05:40", "9a58e0f4", "raven", 1.00, 0.98, ()),
    ("2026-11-23T21:03:22", "b2e47d18", "pitagora", 0.82, 0.97, (4,)),
    ("2026-11-30T21:06:05", "c61f9b03", "raven", 1.00, 1.24, ()),
)
#: The launches: (launch id, MPI ranks, backend).
PIC_LAUNCHES = (
    (1, 1, "numpy"),
    (2, 2, "numpy"),
    (3, 4, "numpy"),
    (4, 8, "numpy"),
    (5, 1, "cupy"),
    (6, 2, "cupy"),
    (7, 4, "cupy"),
)
PIC_STEPS = 8
PIC_MARKERS = 4_000_000


def _pic_rank_timelines(ranks, backend, speed, seed):
    """Every rank's regions in a strong-scaling particle step, consistent across the ranks.

    Each step deposits and exchanges halos (``mylib.*``, a library's opt-in regions), pushes the
    rank's markers (``push``, with its work in particle-steps), then sums the energy in an
    allreduce that every rank leaves together, once the slowest one has arrived: the waiting the
    MPI section charges to the late rank.
    """
    rng = np.random.default_rng(seed)
    local = PIC_MARKERS // ranks
    push_ms = (0.18 if backend == "cupy" else 1.0) * 16.0 * speed / ranks
    # rank 0 also writes the diagnostics, so it arrives late at every allreduce
    imbalance = 1.0 + 0.12 * (np.arange(ranks) == 0) + 0.03 * rng.random(ranks)
    names = (
        "scope_profiler.session",
        "setup",
        "step",
        "push",
        "mylib.deposit",
        "mylib.halo_exchange",
    )
    allreduce = format_mpi_region("allreduce", bytes=8, communicator=0)
    calls = [{name: ([], []) for name in (*names, allreduce)} for _ in range(ranks)]
    work = [[] for _ in range(ranks)]

    def span(rank, name, start, length):
        calls[rank][name][0].append(int(start))
        calls[rank][name][1].append(int(start + length))
        return start + length

    clocks = np.full(ranks, 2.0 * MS)
    for rank in range(ranks):
        clocks[rank] = span(rank, "setup", clocks[rank], 6 * MS * speed)
    for _ in range(PIC_STEPS):
        arrive = np.empty(ranks)
        starts = clocks.copy()
        for rank in range(ranks):
            clock = clocks[rank]
            clock = span(rank, "mylib.deposit", clock, 0.35 * push_ms * MS)
            if ranks > 1:
                clock = span(
                    rank, "mylib.halo_exchange", clock, 0.4 * math.log2(ranks) * MS
                )
            clock = span(rank, "push", clock, push_ms * imbalance[rank] * MS)
            work[rank].append({"work": local, "work_unit": "particle-steps"})
            arrive[rank] = clock
        leave = arrive.max() + (
            0.05 * math.log2(ranks) * MS if ranks > 1 else 0.01 * MS
        )
        for rank in range(ranks):
            span(rank, allreduce, arrive[rank], leave - arrive[rank])
            span(rank, "step", starts[rank], leave - starts[rank])
            clocks[rank] = leave
    for rank in range(ranks):
        span(rank, "scope_profiler.session", 0, clocks[rank] + 1 * MS)
    payloads = []
    for rank in range(ranks):
        regions = _spans(calls[rank])
        if ranks == 1:
            regions.pop(allreduce, None)
        payloads.append(
            RankPayload(
                regions=regions,
                likwid={},
                likwid_environment={},
                tags={
                    "mylib.deposit": ("mylib",),
                    "mylib.halo_exchange": ("mylib",),
                    **(
                        {}
                        if ranks == 1
                        else {allreduce: ("mpi", "mpi.kind:collective")}
                    ),
                },
                event_metadata={"push": work[rank]},
            )
        )
    return payloads


def write_pic_case(root: Path) -> None:
    """The pic-strong case, as ``scope-profiler jobs`` uploads it: one folder per execution."""
    for number, (stamp, commit, cluster, speed, slowdown, failed) in enumerate(
        PIC_EXECUTIONS
    ):
        time = datetime.fromisoformat(stamp)
        token = time.strftime("%Y%m%dT%H%M%SZ")
        folder = root / f"{token}-{commit}-pic_strong"
        (folder / "inputs").mkdir(parents=True, exist_ok=True)
        (folder / "inputs" / "pic.py").write_text(PIC_SCRIPT)
        packaged = []
        for launch_id, ranks, backend in PIC_LAUNCHES:
            nodes = max(1, ranks // 4)
            info = {
                "launch_id": launch_id,
                "ntasks": ranks,
                "nodes": nodes,
                "args": ["--backend", backend],
                "env": {"OMP_NUM_THREADS": "1"},
                "metadata": {"backend": backend},
                "cluster": cluster,
                "scheduler": "slurm",
                "job_id": 4_810_000 + 100 * number + launch_id,
                "state": "COMPLETED",
            }
            if launch_id in failed:
                packaged.append(
                    {
                        "launch_id": launch_id,
                        "ntasks": ranks,
                        "metadata": info["metadata"],
                        "state": "TIMEOUT",
                        "failed": True,
                        "profiles": [],
                        "log_tail": "slurmstepd: *** STEP CANCELLED DUE TO TIME LIMIT ***",
                    }
                )
                continue
            run = folder / f"run{launch_id:02d}"
            run.mkdir(exist_ok=True)
            metadata = {
                "mpi_size": ranks,
                "omp_num_threads": 1,
                "num_nodes": nodes,
                "total_cores": ranks,
                "timestamp": f"{stamp}Z",
                "scope_profiler_version": "sample",
                "platform": "synthetic",
                "chip_information": f"synthetic {cluster} node",
            }
            seed = 600 + 10 * number + launch_id
            with ProfilingWriter(run / "profiling_data.h5", metadata) as writer:
                for rank, payload in enumerate(
                    _pic_rank_timelines(ranks, backend, speed * slowdown, seed)
                ):
                    writer.write_rank(rank, payload)
            (run / "run_metadata.json").write_text(
                json.dumps(
                    {
                        **info,
                        "label": "pic_strong",
                        "packaged_files": {
                            "profiles": [f"{run.name}/profiling_data.h5"],
                            "results": [],
                        },
                        "application_metadata": None,
                    },
                    indent=2,
                )
            )
            packaged.append(
                {
                    "launch_id": launch_id,
                    "ntasks": ranks,
                    "metadata": info["metadata"],
                    "folder": run.name,
                    "run_metadata": f"{run.name}/run_metadata.json",
                    "state": "COMPLETED",
                    "profiles": [f"{run.name}/profiling_data.h5"],
                }
            )
        case_metadata = {
            "general_information": {
                "label": "pic_strong",
                "name": "Particle step, strong scaling",
                "description": "Push, deposit, halo exchange and an energy allreduce.",
                "time_date_utc": f"{stamp}+00:00",
                "datetime_token": token,
                "case_directory": "<case directory>",
            },
            "metadata": {"markers": PIC_MARKERS, "steps": PIC_STEPS},
            "command": [
                "python",
                "{case_dir}/pic.py",
                "--profile-out",
                "{profile}",
                "{args}",
            ],
            "inputs": ["inputs/pic.py"],
            "scheduler": "slurm",
            "hardware_information": {
                "cluster": {"name": cluster},
                "platform": "synthetic",
                "machine": "x86_64",
            },
            "software_information": {
                "git_commit": commit + "0" * 32,
                "git_branch": "devel",
                "scope_profiler_version": "sample",
            },
            "prepare": None,
            "runs": packaged,
        }
        (folder / "case_metadata.json").write_text(json.dumps(case_metadata, indent=2))


def main() -> int:
    DATA.mkdir(exist_ok=True)
    for ranks in (1, 2, 4, 8):
        # Strong scaling: the same problem on more ranks.
        write_run(
            DATA / "poisson-strong" / f"np{ranks}.h5",
            ranks,
            solve_ms=40.0 / ranks,
            comm_ms=0.5 * math.log2(ranks),
            seed=ranks,
        )
        # Weak scaling: the problem grows with the ranks, so the solve time is flat
        # and the communication is what grows.
        write_run(
            DATA / "advection-weak" / f"np{ranks}.h5",
            ranks,
            solve_ms=12.0,
            comm_ms=1.5 * math.log2(ranks),
            seed=100 + ranks,
        )
    # Hybrid scaling: ranks and threads grow together, so the scaling charts can be drawn over
    # MPI ranks, nodes, OpenMP threads or their product.
    for ranks, threads in ((1, 1), (2, 1), (2, 2), (4, 2), (4, 4), (8, 4)):
        write_run(
            DATA / "poisson-hybrid" / f"{ranks}r-{threads}t.h5",
            ranks,
            threads=threads,
            solve_ms=80.0 / (ranks * threads**0.8),
            comm_ms=0.5 * math.log2(ranks) if ranks > 1 else 0.0,
            seed=300 + 10 * ranks + threads,
        )
    # The same problem on a CPU node and on a GPU node; the GPU run records how long the GPU was
    # busy in each call, and what it spends on moving data to it.
    folder = DATA / "vlasov-cpu-gpu"
    write_run(
        folder / "cpu-node.h5",
        8,
        threads=2,
        solve_ms=34.0,
        comm_ms=1.4,
        seed=400,
        chip="synthetic 2x64-core CPU node",
    )
    write_run(
        folder / "gpu-node.h5",
        4,
        solve_ms=7.0,
        comm_ms=0.6,
        seed=401,
        gpu=True,
        chip="synthetic 4-GPU node",
    )
    for name, color, peak in (
        ("cpu-node", "#1f77b4", 0.8),
        ("gpu-node", "#d62728", 0.55),
    ):
        (folder / f"{name}-density.svg").write_text(_density_figure(name, color, peak))
    (folder / "run.py").write_text(RUN_SCRIPT)
    (folder / "cpu-node.yml").write_text(
        PARAMETERS.format(device="cpu", ranks=8, threads=2)
    )
    (folder / "gpu-node.yml").write_text(
        PARAMETERS.format(device="gpu", ranks=4, threads=1)
    )
    # A nightly job: the same strong-scaling study on five evenings, the last of them slower.
    # Each evening's directory has a meta.yml with its date and commit.
    commits = ("a1b2c3d", "b2c3d4e", "c3d4e5f", "d4e5f6a", "e5f6a7b")
    for night, (day, drift) in enumerate(
        (
            ("2026-10-13", 1.00),
            ("2026-10-14", 1.01),
            ("2026-10-15", 0.99),
            ("2026-10-16", 1.00),
            ("2026-10-17", 1.18),
        )
    ):
        for ranks in (1, 2, 4):
            write_run(
                DATA / "poisson-nightly" / day / f"np{ranks}.h5",
                ranks,
                solve_ms=40.0 / ranks * drift,
                comm_ms=0.5 * math.log2(ranks),
                seed=500 + 10 * night + ranks,
            )
        (DATA / "poisson-nightly" / day / "meta.yml").write_text(
            f"date: {day}\ninfo:\n  commit: {commits[night]}\n"
        )
    write_run(
        DATA / "turbulence" / "np1.h5",
        1,
        solve_ms=90.0,
        comm_ms=0.0,
        seed=200,
        extras=True,
    )
    # The runs of a profiling job, as `scope-profiler jobs --upload` puts them into a results
    # repository shared by several codes: <code>/<case label>/<execution>/.
    write_pic_case(DATA / "mycode" / "pic_strong")
    print(f"Wrote {len(list(DATA.rglob('*.h5')))} sample files to {DATA}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
