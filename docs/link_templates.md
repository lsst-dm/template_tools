# Linking templates from main into embargo

`scripts/template_curation/link_templates.py` implements the template storage
plan from [RFC-1137](https://rubinobs.atlassian.net/browse/RFC-1137): template
files live on Weka under `/sdf/data/rubin` instead of the embargo storage,
while staying accessible through the `embargo` repo. It queries template datasets
from a RUN or TAGGED collection in the `main` repo, hard-links the files into a curated
folder on Weka, and direct-ingests them into the destination (`embargo`)
repo under the **same collection name**.

## File locations

Hard links are made under `/sdf/data/rubin/templates/` so they share a device
with the source files in `/sdf/data/rubin/repo/main_20210215/`; a plain copy to
the separate `/sdf/data/rubin/shared/` quota is not possible. `shared/templates`
is a symlink to `templates`, and the ingested Butler paths use the stable
`shared/templates` form so the datastore survives a later move of the folder.

Templates are staged in `main` first, with their RUN or TAGGED collection added to
`<instrument>/templates_prep` (`LSSTCam/templates_prep`, `DECam/templates_prep`).

## Usage

Set up the LSST Science Pipelines environment and run as `rubinpp`.

```bash
python scripts/template_curation/link_templates.py embargo LSSTCam/templates/DM-nnnnn/release_0n/run --records records_DM-nnnnn.ecsv (--dry-run)
python scripts/template_curation/link_templates.py embargo DECam/templates/DM-nnnnn/release_0n  --instrument DECam --dataset-type template_coadd_decam  --records records_DM-nnnnn.ecsv (--dry-run)
```

Verify the new collection and datasets, then deploy by prepending the RUN or TAGGED
collection to the `<instrument>/templates` chain in **both** `embargo` and `main`.
For example:

```bash
butler collection-chain embargo --mode prepend LSSTCam/templates LSSTCam/templates/DM-nnnnn/release_0n/run
butler collection-chain main   --mode prepend LSSTCam/templates LSSTCam/templates/DM-nnnnn/release_0n/run
```

Finish with template-curation documentation and the deployment announcement.

Creating the hard links requires write permission on the source template files.
Use `--dry-run` first to log what would be linked and ingested without writing;
see `--help` for the full set of options.
