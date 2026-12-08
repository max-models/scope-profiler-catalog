# data

`scripts/fetch_data.sh` puts the profiling files that `catalogue.yaml` lists here. The files are
ignored by git. In the template they are synthetic samples from `scripts/make_sample_data.py`;
`mycode/pic_strong/` is laid out as `scope-profiler jobs --upload` leaves a code's runs in a
results repository (`<code>/<label>/<execution>/case_metadata.json`, `run*/run_metadata.json`,
`run*/profiling_data.h5`).
