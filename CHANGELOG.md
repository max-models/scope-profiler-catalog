# Changelog

## Unreleased

- Template for profiling catalogue websites: `catalogue.yaml` lists the runs, `scope-profiler site`
  writes the pages and chart data, and the site is built with Astro and Starlight.
- A sample case laid out as `scope-profiler jobs --upload` leaves its runs, with executions on two
  clusters, a failed run, a regression, a GPU variant, time per unit of work, a library's opt-in
  regions and MPI collectives for the MPI waits and what-if section.
- The guide starts with "A section of your docs"; a site of its own is the alternative.
- scope-profiler 0.9.0 or newer from PyPI instead of its development branch.
- Removed `scripts/import_profiling_data.py`: `scope-profiler site` reads the folders of profiling
  jobs itself.
