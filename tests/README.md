# Tests

To run tests with local changes, run from project root directory:

```
docker run --rm -v $(pwd):$(pwd) -w $(pwd) admwscki/kicad-kbplacer-primary:10.0.4-noble \
  /bin/bash -c "pip3 install --no-cache-dir hatch && hatch run test:test"
```

or use [just](https://github.com/casey/just) `test` recipe.

## KiCad API used by tests

Tests prepare boards and check results with `tests/board_api`, which has two
implementations of the same interface:

- `swig`: the `pcbnew` module, used on KiCad 6-9 (and on Windows and macOS on KiCad 10)
- `ipc`: the IPC API, used on KiCad 11, which has nothing else, and on KiCad 10 on Linux.
  There is one KiCad for the whole test session: `kicad-cli api-server` on KiCad 11,
  `pcbnew` in a virtual display on KiCad 10.

`--board-api=swig` or `--board-api=ipc` overrides the choice. `test_board_api.py` checks
that both do the same.

kbplacer itself is called inside of `with board.kbplacer() as kb`, see any test of
`test_edge_generator.py` for an example. Do not import `pcbnew` in tests. When a test is
about `pcbnew` itself, mark it with `requires_pcbnew`.

kbplacer still uses `pcbnew`, so on KiCad 11 tests which need it end as expected failures
(xfail) in the place where it is used for the first time. The end of the test output shows
how many of them are left and which part of kbplacer they wait for.

## Reference boards

Example tests (`test_with_examples.py`) compare the produced board with a reference board
saved by KiCad 10, which can be opened in KiCad (10 or newer) to check it. Both boards are
reduced to a snapshot first (`board_snapshot.py`: footprints with value and absolute pad
positions and nets, tracks, vias and the Edge.Cuts outline), and the snapshots must match
exactly. The snapshot is read from the `.kicad_pcb` file without `pcbnew`, so the same
reference judges any KiCad version and backend. There is one reference per test function
(per parameter where results differ), in
`tests/data/examples-references/<example>/<variant>/<test name>.kicad_pcb`.

KiCad 8, 9 and 10 produce identical boards; on KiCad 6/7 the outline is not compared, and
a few rotation cases that end 1 nm away are skipped. Regenerate the references on KiCad 10
with the command below. Only boards whose snapshot changed are overwritten, since KiCad
writes new UUIDs on every save:

```
docker run --rm -v $(pwd):$(pwd) -w $(pwd) admwscki/kicad-kbplacer-primary:10.0.9-noble \
  /bin/bash -c "pip3 install --no-cache-dir hatch && \
    hatch run test:test --save-boards-as-reference tests/test_with_examples.py"
```

The snapshot of each run is saved in the test's `report` directory. When a test fails on
KiCad 10, the report also shows the rendered reference board (`expected.svg`) next to the
produced one. Passing tests show only the produced board, which equals the reference.
