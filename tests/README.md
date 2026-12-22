# Tests

To run tests with local changes, run from project root directory:

```
docker run --rm -v $(pwd):$(pwd) -w $(pwd) admwscki/kicad-kbplacer-primary:10.0.4-noble \
  /bin/bash -c "pip3 install --no-cache-dir hatch && hatch run test:test"
```

or use [just](https://github.com/casey/just) `test` recipe.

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
