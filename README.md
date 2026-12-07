# template_tools

Tools and dashboards for visualizing Rubin Observatory Alert Production
template coverage on the sky. 

Note that major portions of this repository are AI-coded.
It contains hard-coded paths, and is not intended to be portable.

There are two independent dashboards, each backed by a
Python data generator and an [Aladin Lite](https://aladin.cds.unistra.fr/AladinLite/doc/)
HTML viewer:

- **Deployed template coverage** (`web/template_coverage.html`) — which
  tracts/patches have templates deployed in the Butler for alert production,
  from LSSTCam (`LSSTCam/templates`) and DECam (`DECam/templates`) separately.
- **N-exposure coverage** (`web/nexp_coverage.html`) — Displays observation coverage from consdb using [decasu](https://github.com/erykoff/decasu) 
to determine input exposure depth (nexp) and identify candidate tracts to build templates in.

## Regenerate data

Requires the LSST Science Pipelines environment and USDF Butler and consdb access.  

### Deployed Template Coverage

```bash
python scripts/query_embargo_templates.py          # deployed-template JSON + maps
python scripts/template_area_history.py            # cumulative templated area vs. time (CSV)
./deploy/dev_sync.sh         			   # dev version
./deploy/sync.sh        			   # public version
```

`template_area_history.py` writes `web/template_area_history.csv`, which
feeds the "Cumulative templated area" panel below the sky plot. Each row is
one (source, band, template release) with the release date and the cumulative
sky area covered by at least one deployed patch. Release dates are the Butler
`ingest_date` of each release run; the 2025 LSSTCam releases were re-ingested
in November 2025 so their dates are hard-coded from the deployment
announcements (`date_source` = `announced`). Pass `--chain-only` to use only
runs currently in the template chains.

### Candidate Template Input Maps

First, generate the bad visits list:

```bash
python scripts/write_bad_visits.py -o config/bad_visits.ecsv
```

Run decasu first:

```bash
export OUTDIR=output_incremental_test
mkdir $OUTDIR
decasu_hpix_mapper.py -c config/decasu_incremental_templates_config.yaml -x config/bad_visits.ecsv -n 8 -i postgresql://usdf@usdf-summitdb-logical-replica-svc.sdf.slac.stanford.edu/exposurelog -o $OUTDIR -m >& $OUTDIR/log_decasu_incremental.txt
```

```bash
python scripts/generate_nexp_dashboard_data.py     # -> web/nexp_dashboard_data.json
./deploy/sync_nexp.sh   			   # nexp dashboard
```

Generate a csv file for analysis:

```bash
python scripts/healpix_to_tracts.py                # -> output/tract_nexp_fractions.csv
```

Select tracts to coadd:

```bash
python scripts/select_visible_tracts.py band threshold min_frac date min_hours
```

Generate the expected input visit list:

```bash
python scripts/get_visits_for_tracts.py
```

## Curate DECam templates

`scripts/template_curation/curate_decam_templates.py` adds a release of DECam templates to the
`DECam/templates_prep` collection in `main`, skipping any tract/band already
covered by LSSTCam templates and any patch already staged by an earlier DECam
release:

```bash
python scripts/template_curation/curate_decam_templates.py main DECam/templates/DM-57022/release_01/run --skymap lsst_cells_v2 --dry-run
python scripts/template_curation/curate_decam_templates.py main DECam/templates/DM-57022/release_01/run --skymap lsst_cells_v2
```

After new LSSTCam templates are deployed, `scripts/template_curation/prune_decam_templates.py`
drops the DECam templates they now cover:

```bash
python scripts/template_curation/prune_decam_templates.py main --skymap lsst_cells_v2 --dry-run
python scripts/template_curation/prune_decam_templates.py main --skymap lsst_cells_v2
```

See [docs/curate_decam_templates.md](docs/curate_decam_templates.md) for details.

## Tag accepted LSSTCam templates

`scripts/template_curation/tag_lsstcam_templates.py` tags the templates of
one band on the tracts accepted by curation (a CSV with a `tract` column)
into a new TAGGED collection. The input must be the CHAINED output of a
template-building run; the TAGGED collection is named after it with
`/release_<NN>` appended (`--release-version`, default 1), e.g.
`LSSTCam/runs/template/z/w_2026_48/DM-57356/release_01`. The band and
dataset type must be given (the skymap defaults to `lsst_cells_v2`); the
script stops if the band in the input collection name differs or the input
holds templates in any other band. It also lists every tract to be tagged
that already has a template in that band in `LSSTCam/templates_prep`, with
the collections that hold it, and then stops before writing anything; with
`--drop-conflicting-tracts` it leaves those tracts out instead.

```bash
python scripts/template_curation/tag_lsstcam_templates.py main LSSTCam/runs/template/z/w_2026_48/DM-57356 no_gap_z_tracts.csv --band z --dataset-type template_coadd --dry-run
```

It does not change any chain; it prints the `butler collection-chain`
command that prepends the new collection to `LSSTCam/templates_prep`.

`scripts/template_curation/tag_lsstcam_template_patches.py` takes the same
arguments and handles the tracts that `--drop-conflicting-tracts` leaves
out: it tags only the accepted tracts that already have templates in
`LSSTCam/templates_prep`, and on those only the patches the chain does not
have yet. It logs, per tract, the patches with a template in the input, the
patches kept and the patches dropped. The two scripts share release numbers,
so give the second one an unused `--release-version`:

```bash
python scripts/template_curation/tag_lsstcam_templates.py main LSSTCam/runs/template/z/w_2026_48/DM-57356 no_gap_z_tracts.csv --band z --dataset-type template_coadd --drop-conflicting-tracts
python scripts/template_curation/tag_lsstcam_template_patches.py main LSSTCam/runs/template/z/w_2026_48/DM-57356 no_gap_z_tracts.csv --band z --dataset-type template_coadd --release-version 2
```

## Link templates into embargo

`scripts/template_curation/link_templates.py` implements the
[RFC-1137](https://rubinobs.atlassian.net/browse/RFC-1137) storage plan,
keeping template files on Weka rather than embargo storage: it hard-links
`template_coadd` files from a `main` RUN or TAGGED collection into a curate folder
and direct-ingests them into `embargo` under the same collection name.

```bash
python scripts/template_curation/link_templates.py embargo LSSTCam/templates/DM-nnnnn/release_0n --dry-run
python scripts/template_curation/link_templates.py embargo LSSTCam/templates/DM-nnnnn/release_0n
```

See [docs/link_templates.md](docs/link_templates.md) for the full procedure.

## Template coverage reports

`scripts/template_curation/template_coverage_report.py` writes `template_coverage_report_<band>.csv`
for each band, with one row per tract: which collections have templates there,
patch counts and coverage percentage, chain members, and ingest dates.

```bash
python scripts/template_curation/template_coverage_report.py main LSSTCam/templates_prep DECam/templates_prep --skymap lsst_cells_v2
```

See [docs/template_coverage_report.md](docs/template_coverage_report.md) for the
columns.

## Aladin Lite source (CDS vs. mirror)

Both dashboards load the Aladin Lite library and the DSS2 background survey
through `web/aladin_config.js`. Set `ALADIN_SOURCE` there to:

- `'cds'` — the primary CDS host (`aladin.cds.unistra.fr`) and the
  `P/DSS2/color` HiPS ID.
- `'mirror'` — the jsDelivr npm build of Aladin Lite plus the DSS2 color HiPS
  from ESA's mirror; use this when the CDS host is unreachable.

Redeploy with the sync scripts after changing it. For a quick check without
redeploying, append `?aladin=cds` or `?aladin=mirror` to a dashboard URL.

## Layout

- `scripts/` — data generators and shared `common.py`.
- `scripts/template_curation/` — scripts that stage, prune, and report on
  template collections (see `docs/`).
- `web/` — the two dashboards (HTML) plus `aladin_config.js`. Generators
  write their JSON here (gitignored); the dashboards `fetch()` it by bare
  filename.
- `deploy/` — production + dev rsync scripts (one pair per dashboard).
- `config/` — the external decasu config that produces the `.hsp` nexp inputs.
- `output/` — generated FITS/PNG/CSV/logs (gitignored).
- `tests/` — unit tests for the pure helpers in `common.py`.

## Tests / lint

```bash
pytest tests/
ruff check scripts/ tests/
```

See `CLAUDE.md` for architecture details, the [decasu](https://github.com/erykoff/decasu) input pipeline, and
design notes.
