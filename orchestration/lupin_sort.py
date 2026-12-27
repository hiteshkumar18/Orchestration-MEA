"""Lupin on one cleaned well, run with the Lupin software's own Python.

    python lupin_sort.py <cleaned recording folder> <work folder> <workers>

Reads the recording MEA-Analysis cleaned and writes <work folder>/spikes.npz
(samples, units: one entry per spike) and version.json. sort_well.py hands them
back to MEA-Analysis, which has an older SpikeInterface without Lupin. A well
with nothing to sort gives no spikes: Lupin itself stops with an error there.
<workers> is the most to use; matching gets as many as fit the job's memory.
"""
import json
import os
import shutil
import sys
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import numpy as np
import spikeinterface
import spikeinterface.core as si
import spikeinterface.sorters as ss


def settings(rate: float) -> dict:
    """Lupin as it was tested on the lab's recordings: its defaults, without
    motion correction (a culture does not drift), with fixed random choices
    (two runs still differ by about 1% of the units) and with the upper filter
    limit below half of MaxTwo's 10 kHz."""
    return {"apply_motion_correction": False, "seed": 42, "cache_preprocessing_mode": "folder",
            "freq_max": min(4500.0, 0.45 * rate)}


class NothingToSort(Exception):
    """A step of Lupin came back empty, so the well has no neurons for it."""


def stop_when_empty(fewest: float) -> list:
    """Have Lupin's steps say when they find nothing, where its next step would
    break on it. `fewest`: spikes below which no unit passes its firing-rate
    limit. The list it returns fills with what was empty."""
    from spikeinterface.sortingcomponents import peak_detection, tools
    from spikeinterface.sortingcomponents.clustering import main as clustering
    empty: list = []

    def watch(module, name, why):
        step = getattr(module, name)

        def watched(*a, **k):
            result = step(*a, **k)
            if why(result):
                empty.append(name)
                raise NothingToSort(name)
            return result
        setattr(module, name, watched)

    # Lupin measures the average spike first: without a dip there are no spikes.
    watch(tools, "get_prototype_and_waveforms_from_recording",
          lambda r: len(r[2]) == 0 or not np.nanmin(r[0]) < 0)
    watch(peak_detection, "detect_peaks", lambda peaks: len(peaks) < fewest)
    watch(clustering, "find_clusters_from_peaks", lambda r: len(r[0]) == 0)
    watch(tools, "clean_templates", lambda templates: len(templates.unit_ids) == 0)
    return empty


def measure_noise_on_signal(tries: int = 50) -> None:
    """Have Lupin set its spike thresholds on pieces of the recording that hold
    a signal. It takes five half-second pieces at random. Stimulation can leave
    the array flat for a moment (exactly zero once cleaned): one or two such
    pieces lower the thresholds, three make them zero and stop Lupin. The draw
    also gets a fixed start, so a second run measures the same pieces."""
    from spikeinterface.sortingcomponents.peak_detection import matched_filtering as detection
    draw, detector = detection.get_random_data_chunks, detection.MatchedFilteringPeakDetector
    prepare = detector.__init__

    def with_signal(recording, **k):
        best, least, chosen = None, 2.0, 0
        for seed in range(42, 42 + tries):
            pieces = draw(recording, **{**k, "seed": seed})
            flat = float((pieces == 0).mean())
            if flat < least:
                best, least, chosen = pieces, flat, seed - 41
            if least < 0.01:
                break
        if chosen > 1:
            print(f"Lupin measures the noise on draw {chosen} ({least:.0%} flat): the first had flat pieces", flush=True)
        return best

    def prepared(self, *a, **k):
        prepare(self, *a, **k)
        # An electrode without any signal has no spikes, and no zero to divide by.
        self.abs_thresholds[self.abs_thresholds == 0] = 1e30
    detection.get_random_data_chunks = with_signal
    detector.__init__ = prepared


def memory_left(reserve_mb: float = 4096) -> float:
    """MB this job may still use: what Slurm gave it (else what the computer
    has free), without this process and a reserve for MEA-Analysis, which waits."""
    def value(path, key):
        return next(int(line.split()[1]) / 1024 for line in Path(path).read_text().splitlines() if line.startswith(key))
    given = float(os.environ.get("SLURM_MEM_PER_NODE") or 0)
    left = given - value("/proc/self/status", "VmRSS:") if given else value("/proc/meminfo", "MemAvailable:")
    return left - reserve_mb


def workers_that_fit(left_mb: float, templates: int, samples: int, most: int) -> int:
    """How many matching workers fit in `left_mb`. Each compares every neuron
    with one piece of the recording; measured with 300 to 2500 neurons, that
    takes 31 times neurons x samples x 4 bytes."""
    each = 32 * templates * samples * 4 / 2**20 + 300
    return max(1, min(most, int(left_mb / each)))


def match_within_memory(seconds: float = 1.0) -> None:
    """Have Lupin match neurons to spikes with as many workers as the job's
    memory holds, and with half as many when some were stopped all the same.
    The number of workers makes it slower or faster, never different."""
    from spikeinterface.sortingcomponents.matching import main as matching
    run = matching.run_node_pipeline

    def fitted(recording, nodes, job_kwargs, *a, **k):
        node, most = nodes[0], int(job_kwargs["n_jobs"])
        samples = int(seconds * recording.get_sampling_frequency()) + 2 * node.get_margin() + node.templates.num_samples
        templates = len(node.templates.unit_ids)
        workers = workers_that_fit(memory_left(), templates, samples, most)
        while True:
            print(f"Lupin matches {templates} candidate neurons with {workers} of {most} workers", flush=True)
            try:
                return run(recording, nodes, {**job_kwargs, "n_jobs": workers}, *a, **k)
            except BrokenProcessPool:
                if workers == 1:
                    raise
                workers //= 2
                print("Lupin's workers were stopped, most likely for lack of memory", flush=True)
    matching.run_node_pipeline = fitted


def main() -> None:
    recording, work, workers = si.load(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
    folder = work / "lupin"
    lowest = ss.get_default_sorter_params("lupin")["min_firing_rate"]
    empty = stop_when_empty(lowest * recording.get_total_duration())
    measure_noise_on_signal()
    match_within_memory()
    try:
        sorting = ss.run_sorter("lupin", recording, folder=folder, remove_existing_folder=True, verbose=False,
                                raise_error=True, **settings(recording.get_sampling_frequency()),
                                job_kwargs={"n_jobs": workers, "chunk_duration": "1s", "progress_bar": False})
    except Exception:
        if not empty:
            raise
        print(f"Lupin found nothing to sort ({empty[-1]})", flush=True)
        sorting = si.NumpySorting.from_unit_dict([{}], recording.get_sampling_frequency())
    spikes = sorting.to_spike_vector()
    np.savez(work / "spikes.npz", samples=spikes["sample_index"].astype("int64"),
             units=np.asarray(spikes["unit_index"], dtype="int64"))
    (work / "version.json").write_text(json.dumps({"version": spikeinterface.__version__}))
    print(f"Lupin found {len(sorting.unit_ids)} units", flush=True)
    shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
