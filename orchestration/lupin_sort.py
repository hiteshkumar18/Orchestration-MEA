"""Lupin on one cleaned well, run with the Lupin software's own Python.

    python lupin_sort.py <cleaned recording folder> <work folder> <workers>

Reads the recording MEA-Analysis cleaned and writes <work folder>/spikes.npz
(samples, units: one entry per spike) and version.json. sort_well.py hands them
back to MEA-Analysis, which has an older SpikeInterface without Lupin. A well
with nothing to sort gives no spikes: Lupin itself stops with an error there.
"""
import json
import os
import shutil
import sys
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


def main() -> None:
    recording, work, workers = si.load(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
    folder = work / "lupin"
    lowest = ss.get_default_sorter_params("lupin")["min_firing_rate"]
    empty = stop_when_empty(lowest * recording.get_total_duration())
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
