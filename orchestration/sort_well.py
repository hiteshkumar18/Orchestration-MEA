"""One well through MEA-Analysis with the spike sorter the bench asked for.

    python sort_well.py <spec.json> <MEA-Analysis folder> <recording> <results folder> <work folder>

Runs on the cluster computer with its own MEA-Analysis Python. Cleaning, the
measurements, the quality check, the bursts and the pictures are
MEA-Analysis's, untouched; only the step that finds the neurons is chosen here:

  kilosort: MEA-Analysis's own Kilosort step, once the graphics card has
            enough free memory. With "dup_fix_ms" set, a neuron's second count
            of the same spike is removed (Kilosort sometimes lists one twice).
  lupin:    Lupin (lupin_sort.py) in its own software folder, on the processor.
            It tends to list a strong neuron a second time as a small extra
            unit; with "repeat_share" set, the quality check turns those away.

Adds two files to the well's results: summary.json (what the comparison page
shows) and spikes.npz (the kept units' spike times). A well in which no neuron
was found has skipped.json instead. Exit codes: 0 done, 10 nothing found,
75 graphics card busy, 74 no Lupin software, anything else failed.
"""
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

NOTHING_FOUND, CARD_BUSY, NO_LUPIN = 10, 75, 74
LABEL = {"kilosort": "Kilosort", "lupin": "Lupin"}


def step(i: int, words: str) -> None:
    print(f"MEA-BENCH step {i} of 4 · {words}", flush=True)


def keep_apart(samples, gap: int):
    """Which of one unit's sorted spike times to keep: each at least `gap`
    samples after the last one kept."""
    import numpy as np
    keep = np.ones(len(samples), dtype=bool)
    last = None
    for i, t in enumerate(samples.tolist()):
        if last is not None and t - last < gap:
            keep[i] = False
        else:
            last = t
    return keep


def repeats(trains, places, rate: float, share: float, near_um: float = 60.0) -> dict:
    """Which units list a neighbour's spikes again: {unit: the unit it repeats},
    both as places in `trains` (sorted spike samples). A unit is a repeat when
    more than `share` of its spikes are within 0.5 ms of those of a unit with
    more spikes at most `near_um` away, beyond what chance gives: neurons that
    burst together are often close in time, so what is found 5 to 20 ms away
    is taken off."""
    import numpy as np
    places = np.asarray(places, dtype=float)[:, :2]
    ms, found = rate / 1000, []

    def within(a, b, lo, hi):
        """How many of b's spikes are lo to hi samples after one of a's."""
        return int((np.searchsorted(b, a + hi, "right") - np.searchsorted(b, a + lo, "left")).sum())

    for i in range(len(trains)):
        for j in i + 1 + np.flatnonzero(np.hypot(*(places[i + 1:] - places[i]).T) <= near_um):
            small, big = (i, j) if len(trains[i]) < len(trains[j]) else (j, i)
            a, b = trains[small], trains[big]
            close, lo, hi = int(0.5 * ms), int(5 * ms), int(20 * ms)
            if not len(a) or within(a, b, -close, close) <= share * len(a):
                continue
            around = (within(a, b, -hi, -lo) + within(a, b, lo, hi)) / (2 * (hi - lo + 1)) * (2 * close + 1)
            part = (within(a, b, -close, close) - around) / len(a)
            if part > share:
                found.append((part, int(small), int(big)))
    out: dict = {}
    for _, small, big in sorted(found, reverse=True):
        if small not in out and big not in out:         # a unit already turned away takes no other with it
            out[small] = big
    return out


def too_few_spikes(error: str) -> bool:
    """Whether Kilosort stopped because the well is (nearly) silent: no spikes
    at all, or too few to learn a spike's shape from."""
    return "No spikes detected" in error or (
        "extract_wPCA_wTEMP" in error and ("should be >= n_clusters" in error or "Found array with" in error))


def reasons(table) -> dict:
    """How many units each quality rule turned away ({rule: units}); a unit
    that broke two rules counts for both."""
    out: dict = {}
    for text in (table["reasons"] if "reasons" in table else []):
        for reason in str(text).split("; "):
            reason = next((r for r in ("Duplicate", "Repeat") if reason.startswith(r)), reason)
            out[reason] = out.get(reason, 0) + 1
    return out


def number(value):
    """A plain JSON number, or None for one that is missing."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return round(value, 5) if math.isfinite(value) else None


def bursts(folder: Path) -> dict | None:
    try:
        m = json.loads((folder / "network_results.json").read_text())["network_bursts"]["metrics"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    rate = number(m.get("burst_rate_hz"))
    return {"count": int(m.get("burst_count") or 0), "per_min": None if rate is None else round(rate * 60, 3),
            "duration_s": number((m.get("burst_duration_s") or {}).get("mean")),
            "participation": number((m.get("participation_fraction") or {}).get("mean"))}


def card_memory() -> int:
    """The graphics card's whole memory in MiB, 0 when there is none."""
    try:
        text = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=30).stdout
        return int(text.split()[0])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return 0


def wait_for_card(spec: dict, work: Path) -> None:
    """Until the card has the free memory Kilosort needs (or 90% of a smaller
    card's), or stop with CARD_BUSY."""
    need, total = int(spec["need_mib"]), card_memory()
    if total:
        need = min(need, int(total * 0.9))
    log = work / "gpu.log"
    rc = subprocess.run(["bash", str(Path(__file__).with_name("gpu_wait.sh")), str(need), str(spec["wait_s"]),
                         str(log)]).returncode
    if log.is_file():
        print(log.read_text(), end="", flush=True)
    if rc:
        sys.exit(CARD_BUSY)


def lupin(spec: dict, recording_folder: Path, work: Path) -> tuple:
    """(spike samples, unit numbers, version) from Lupin's own Python, which
    must not see this one's settings."""
    python = Path(spec["lupin_root"]) / "venv" / "bin" / "python"
    if not os.access(python, os.X_OK):
        print(f"MEA-BENCH: no Lupin software in {spec['lupin_root']}", flush=True)
        sys.exit(NO_LUPIN)
    import numpy as np
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    env["PYTHONNOUSERSITE"] = "1"
    folder = work / "lupin-sort"
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(python), "-u", str(Path(__file__).with_name("lupin_sort.py")), str(recording_folder),
                    str(folder), str(int(spec["cpus"]))], env=env, check=True)
    with np.load(folder / "spikes.npz") as z:
        samples, units = z["samples"], z["units"]
    return samples, units, json.loads((folder / "version.json").read_text())["version"]


def make_pipeline(base, si, stages, spec: dict, work: Path):
    """MEA-Analysis's pipeline class with the chosen sorter in place of its own."""
    import numpy as np
    import pandas as pd
    sorter = spec["sorter"]

    class ChosenSorter(base):
        _bench_seconds = None
        _bench_version = None

        def run_preprocessing(self, *a, **k):
            step(1, "Cleaning the recording")
            return super().run_preprocessing(*a, **k)

        def run_sorting(self, *a, **k):
            if sorter == "kilosort":
                wait_for_card(spec, work)
            step(2, f"Finding neurons with {LABEL[sorter]}")
            start = time.time()
            if sorter == "kilosort":
                try:
                    super().run_sorting(*a, **k)
                except Exception as e:
                    if too_few_spikes(str(e)):
                        self._bench_nothing(start)
                    raise
                import importlib.metadata
                self._bench_version = importlib.metadata.version("kilosort")
                if spec.get("dup_fix_ms"):
                    self._bench_dup_fix(float(spec["dup_fix_ms"]))
            else:
                self._save_checkpoint(stages.SORTING)
                samples, units, self._bench_version = lupin(spec, self.output_dir / "binary", work)
                sorting = si.NumpySorting.from_samples_and_labels(
                    [samples], [units], self.recording.get_sampling_frequency())
                self._bench_use(sorting)
                self._save_checkpoint(stages.SORTING_COMPLETE, failed_stage=None, error=None)
            self._bench_seconds = round(time.time() - start, 1)
            if len(self.sorting.unit_ids) == 0:
                self._bench_nothing(start)

        def _bench_use(self, sorting):
            """The same tidying MEA-Analysis does after Kilosort."""
            self.sorting = si.remove_excess_spikes(sorting, self.recording).remove_empty_units()
            self.sorting.register_recording(self.recording)

        def _bench_dup_fix(self, ms):
            gap = math.ceil(ms / 1000 * self.recording.get_sampling_frequency())
            trains, before = {}, 0
            for u in self.sorting.unit_ids:
                t = np.sort(self.sorting.get_unit_spike_train(u, segment_index=0))
                before += len(t)
                trains[u] = t[keep_apart(t, gap)]
            self._bench_use(si.NumpySorting.from_unit_dict([trains], self.recording.get_sampling_frequency()))
            kept = sum(len(t) for t in trains.values())
            print(f"MEA-BENCH {before - kept} of {before} spikes were counted twice and removed", flush=True)

        def _bench_nothing(self, start):
            (self.output_dir / "skipped.json").write_text(json.dumps(
                {"reason": f"{LABEL[sorter]} found no neurons in this well", "sorter": sorter,
                 "seconds": round(time.time() - start, 1)}))
            print(f"MEA-BENCH {LABEL[sorter]} found no neurons in this well", flush=True)
            self.cleanup()
            sys.exit(NOTHING_FOUND)

        def _remove_duplicate_units(self, metrics, *a, **k):
            """MEA-Analysis's own duplicate check, then the one for repeats."""
            metrics, log = super()._remove_duplicate_units(metrics, *a, **k)
            if not spec.get("repeat_share") or len(metrics) < 2:
                return metrics, log
            names = {str(u): i for i, u in enumerate(self.analyzer.unit_ids)}
            at = [names[str(u)] for u in metrics.index]
            places = self.analyzer.get_extension("unit_locations").get_data()[at]
            trains = [np.sort(self.analyzer.sorting.get_unit_spike_train(self.analyzer.unit_ids[i], segment_index=0))
                      for i in at]
            units = list(metrics.index)
            again = {units[a]: units[b] for a, b in repeats(
                trains, places, self.recording.get_sampling_frequency(), float(spec["repeat_share"])).items()}
            if again:
                log = pd.concat([log, pd.DataFrame([{"unit_id": u, "reasons": f"Repeat of unit {of}"}
                                                    for u, of in again.items()])], ignore_index=True)
            print(f"MEA-BENCH {len(again)} of {len(units)} units repeat a neighbour's spikes and are turned away", flush=True)
            return metrics.drop(index=list(again)), log

        def run_analyzer(self, *a, **k):
            step(3, "Measuring each neuron")
            return super().run_analyzer(*a, **k)

        def generate_reports(self, *a, **k):
            step(4, "Quality check, bursts and pictures")
            result = super().generate_reports(*a, **k)
            self._bench_summary()
            return result

        def _bench_summary(self):
            out, unit_ids = self.output_dir, list(self.analyzer.unit_ids)
            metrics = pd.read_excel(out / "qm_unfiltered.xlsx", index_col=0)
            kept, turned_away = unit_ids, {}
            if (out / "metrics_curated.xlsx").is_file():
                names = set(map(str, pd.read_excel(out / "metrics_curated.xlsx", index_col=0).index))
                kept = [u for u in unit_ids if str(u) in names]
                turned_away = reasons(pd.read_excel(out / "rejection_log.xlsx"))
            rate = self.recording.get_sampling_frequency()
            good = metrics[[str(i) in set(map(str, kept)) for i in metrics.index]]
            trains = [self.analyzer.sorting.get_unit_spike_train(u, segment_index=0) for u in kept]
            np.savez_compressed(
                out / "spikes.npz", sampling_frequency=rate, unit_ids=np.asarray([str(u) for u in kept]),
                samples=np.concatenate(trains).astype("int64") if trains else np.zeros(0, "int64"),
                units=np.repeat(np.arange(len(kept)), [len(t) for t in trains]).astype("int32"))

            def median(column):
                return number(good[column].median()) if column in good and len(good) else None
            summary = {"sorter": sorter, "label": LABEL[sorter], "version": self._bench_version,
                       "found": len(unit_ids), "kept": len(kept), "turned_away": turned_away,
                       "seconds": self._bench_seconds, "computer": os.uname().nodename,
                       "recording_s": number(self.recording.get_total_duration()),
                       "firing_rate_hz": median("firing_rate"), "amplitude_uv": median("amplitude_median"),
                       "contamination": median("rp_contamination"), "bursts": bursts(out),
                       "dup_fix_ms": spec.get("dup_fix_ms") if sorter == "kilosort" else None,
                       "repeat_share": spec.get("repeat_share"),
                       "limits": spec.get("limits") or None}
            (out / "summary.json").write_text(json.dumps(summary, indent=1))
            print(f"MEA-BENCH {LABEL[sorter]}: {len(unit_ids)} units found, {len(kept)} kept", flush=True)

    return ChosenSorter


def main() -> None:
    spec, repo, recording, out, work = json.loads(Path(sys.argv[1]).read_text()), *sys.argv[2:6]
    sys.path.insert(0, repo)
    # Last, so only for what this computer's own Python lacks (labtower2's has
    # no openpyxl, which writes MEA-Analysis's tables).
    sys.path.append(str(Path(spec["lupin_root"]) / "extra"))
    import mea_analysis_routine as routine
    import spikeinterface.full as si
    from mea_checkpoint import ProcessingStage
    routine.MEAPipeline = make_pipeline(routine.MEAPipeline, si, ProcessingStage, spec, Path(work))
    sys.argv = [str(Path(repo) / "mea_analysis_routine.py"), recording, "--rec", spec["rec"], "--well", spec["well"],
                "--output-dir", out, "--sorter", {"kilosort": "kilosort4"}.get(spec["sorter"], spec["sorter"]),
                *spec["args"]]
    routine.main()


if __name__ == "__main__":
    main()
