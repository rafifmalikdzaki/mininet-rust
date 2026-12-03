# Preview and convert a Canvas lab

## Sub-features

Inspect standalone v3 definitions with the upstream catalog. Convert the supported topology, addressing and router seeds. Refuse unsupported semantics before writing runnable output.

## How to get to it (user POV)

Run `python3 scripts/import_iplab.py inspect "$iplab/examples/definitions/ospf-lab.json" --catalog "$iplab/examples/labs.json"`. Use `convert` with `--asset-root "$iplab" -o scenario.json` for the runnable scenario and any generated router files.

## Driving it with the CLI

Run `"$verify" catalog --upstream "$iplab" --evidence "$session/catalog"`. Compare the catalog IDs with the original definition filenames and counts. Check that all endpoint names and numeric ports survive conversion. Read each unsupported lab's stderr and verify that its directory contains no generated scenario or FRR files.

## Gotchas

Catalog and layout files describe discovery and display. Only Canvas definitions are accepted as topology input. Missing seed assets, path escapes, unsupported commands and unsupported node roles must produce diagnostics. Eleven expected rejections count as coverage of the input contract; they provide no runtime coverage of those lessons.
