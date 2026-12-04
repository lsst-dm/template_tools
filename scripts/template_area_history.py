"""
Reconstruct the growth of templated sky area over time from the embargo
Butler and write it as a CSV, one row per (source, band, template release).

Each curated template release is a single RUN collection in the
``LSSTCam/templates`` or ``DECam/templates`` chain, and every dataset in a
release shares one ``ingest_date``, so the ingest date of a run is the date
the release was deployed. Seven 2025 LSSTCam releases were re-ingested on
2025-11-14 when the files moved off embargo storage (DM-53107) and later
dropped from the chain; their ingest dates are meaningless, so their
deployment dates come from `RUN_DATE_OVERRIDES` (taken from Erin Howard's
deployment announcements in Slack) and they are included by default so the
history starts in July 2025 rather than January 2026.

The area at each release is the *cumulative union* of every patch deployed
in that (source, band) up to and including that release, computed by
sub-sampling patch polygons on a HEALPix grid. Patches removed from the chain
are therefore still counted after their removal date; the chain keeps no
record of removals.
"""

import argparse
import csv
import datetime
from collections import defaultdict
from pathlib import Path

import hpgeom as hpg
import numpy as np

import lsst.daf.butler as dafButler
from lsst.geom import SpherePoint

from query_embargo_templates import TEMPLATE_SOURCES

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = REPO_ROOT / "web" / "template_area_history.csv"

CSV_COLUMNS = [
    "source", "band", "date", "run", "date_source",
    "n_patches", "n_patches_cumulative", "area_sqdeg",
]

# Deployment dates for runs whose ingest_date does not reflect deployment.
# These LSSTCam runs were re-ingested on 2025-11-14 (DM-53107 file move) and
# are no longer in the chain; dates are from the #lsstcam-prompt-processing
# announcements and the dates embedded in the run names.
RUN_DATE_OVERRIDES = {
    "LSSTCam/templates/DM-51716/SV_225/run/DM-53107": datetime.date(2025, 7, 3),
    "LSSTCam/templates/DM-51798/w26_drp_COSMOS/accepted/run/DM-53107": datetime.date(2025, 7, 15),
    "LSSTCam/templates/DM-51653/w26_drp_M49/accepted/run/DM-53107": datetime.date(2025, 7, 22),
    "LSSTCam/templates/DM-52160/2025-08-26/run/DM-53107": datetime.date(2025, 8, 26),
    "LSSTCam/templates/DM-52160/2025-08-28/run/DM-53107": datetime.date(2025, 8, 28),
    "LSSTCam/templates/DM-51652/2025-09-08/run/DM-53107": datetime.date(2025, 9, 8),
    "LSSTCam/templates/DM-52372/2025-09-15/run/DM-53107": datetime.date(2025, 9, 15),
}


def release_date(run, ingest_dates):
    """Return the deployment date of a release run and where it came from.

    Parameters
    ----------
    run : `str`
        RUN collection name.
    ingest_dates : iterable of `datetime.datetime`
        Ingest dates of the datasets in the run (timezone-aware UTC).

    Returns
    -------
    date : `datetime.date`
        Deployment date (UTC).
    date_source : `str`
        ``"announced"`` if taken from `RUN_DATE_OVERRIDES`, else
        ``"ingest_date"``.
    """
    if run in RUN_DATE_OVERRIDES:
        return RUN_DATE_OVERRIDES[run], "announced"
    ingest_dates = list(ingest_dates)
    if not ingest_dates:
        raise ValueError(f"No ingest dates for run {run} and no date override")
    return min(ingest_dates).date(), "ingest_date"


def list_release_runs(butler, collection, include_removed=True):
    """List the RUN collections holding template releases for a chain.

    Parameters
    ----------
    butler : `lsst.daf.butler.Butler`
    collection : `str`
        Chained collection, e.g. ``LSSTCam/templates``.
    include_removed : `bool`, optional
        Also return RUN collections named ``<collection>/...`` that are no
        longer in the chain.

    Returns
    -------
    runs : `list` [`str`]
        Run names, chain members first.
    """
    in_chain = list(butler.collections.query(collection, flatten_chains=True))
    runs = list(in_chain)
    if include_removed:
        for name in sorted(butler.collections.query(f"{collection}/*", flatten_chains=False)):
            if name in in_chain:
                continue
            if butler.collections.get_info(name).type is dafButler.CollectionType.RUN:
                runs.append(name)
    return runs


def query_run_deployments(butler, run, dataset_type):
    """Return one record per template dataset in ``run``.

    Each record has ``run``, ``band``, ``tract``, ``patch``, ``skymap`` and
    ``ingest_date`` (timezone-aware UTC `datetime.datetime`).
    """
    with butler.query() as q:
        q = q.join_dataset_search(dataset_type, collections=run)
        rows = list(q.general(
            ["tract", "patch", "band", "skymap"],
            dataset_fields={dataset_type: {"ingest_date"}},
            find_first=False,
        ))
    records = []
    for r in rows:
        ingest = r[f"{dataset_type}.ingest_date"]
        if ingest is not None:
            ingest = ingest.utc.to_datetime(timezone=datetime.timezone.utc)
        records.append({
            "run": run,
            "band": r["band"],
            "tract": r["tract"],
            "patch": r["patch"],
            "skymap": r["skymap"],
            "ingest_date": ingest,
        })
    return records


def group_by_band_and_run(deployments):
    """Group deployment records as ``{band: {run: [records]}}``."""
    grouped = defaultdict(lambda: defaultdict(list))
    for rec in deployments:
        grouped[rec["band"]][rec["run"]].append(rec)
    return grouped


def patch_polygon(skymap, tract, patch):
    """Return the (ra, dec) vertex arrays, in degrees, of a patch."""
    vertices = skymap[tract][patch].inner_sky_polygon.getVertices()
    ra = np.empty(len(vertices))
    dec = np.empty(len(vertices))
    for i, v in enumerate(vertices):
        point = SpherePoint(v)
        ra[i] = point.getRa().asDegrees()
        dec[i] = point.getDec().asDegrees()
    return ra, dec


def covered_subpixels(polygons, nside):
    """Return the set of NESTED HEALPix pixels whose centers lie in any polygon."""
    covered = set()
    for ra, dec in polygons:
        covered.update(hpg.query_polygon(nside, ra, dec, inclusive=False, nest=True).tolist())
    return covered


def area_history(source, band, releases, pixel_area_sqdeg):
    """Compute the cumulative templated area after each release.

    Parameters
    ----------
    source, band : `str`
    releases : `list` [`dict`]
        One entry per release with ``run``, ``date`` (`datetime.date`),
        ``date_source``, ``n_patches`` and ``pixels`` (a set of HEALPix
        pixel indices covered by the release's patches). Any order.
    pixel_area_sqdeg : `float`
        Area of one HEALPix pixel in square degrees.

    Returns
    -------
    rows : `list` [`dict`]
        CSV rows (see `CSV_COLUMNS`) in date order with the cumulative union
        area in ``area_sqdeg``.
    """
    rows = []
    cumulative = set()
    n_cum = 0
    for rel in sorted(releases, key=lambda r: (r["date"], r["run"])):
        cumulative |= rel["pixels"]
        n_cum += rel["n_patches"]
        rows.append({
            "source": source,
            "band": band,
            "date": rel["date"].isoformat(),
            "run": rel["run"],
            "date_source": rel["date_source"],
            "n_patches": rel["n_patches"],
            "n_patches_cumulative": n_cum,
            "area_sqdeg": len(cumulative)*pixel_area_sqdeg,
        })
    return rows


def write_csv(rows, path):
    """Write history rows to ``path`` with `CSV_COLUMNS` as the header."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            out = dict(row)
            out["area_sqdeg"] = f"{row['area_sqdeg']:.3f}"
            writer.writerow(out)


def main():
    parser = argparse.ArgumentParser(
        description="Write the cumulative templated area per (source, band, release date) to CSV."
    )
    parser.add_argument("--repo", default="embargo",
                        help="Butler repo holding the deployed templates (default: embargo)")
    parser.add_argument("--nside", type=int, default=1024,
                        help="HEALPix NSIDE used to sub-sample patch polygons for area (default: 1024)")
    parser.add_argument("--chain-only", action="store_true",
                        help="Only use runs currently in the template chains; skip removed 2025 runs")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"Output CSV path (default: {DEFAULT_OUTPUT})")
    args = parser.parse_args()

    butler = dafButler.Butler(args.repo)
    pixel_area = hpg.nside_to_pixel_area(args.nside, degrees=True)
    skymaps = {}

    def get_skymap(name):
        if name not in skymaps:
            print(f"  loading skymap {name}")
            skymaps[name] = butler.get("skyMap", skymap=name, collections="skymaps")
        return skymaps[name]

    all_rows = []
    for source, spec in TEMPLATE_SOURCES.items():
        collection, dataset_type = spec["collection"], spec["dataset_type"]
        try:
            runs = list_release_runs(butler, collection, include_removed=not args.chain_only)
        except dafButler.MissingCollectionError:
            print(f"WARNING: collection {collection} not found; skipping {source}")
            continue
        print(f"{source}: {len(runs)} release runs")

        deployments = []
        for run in runs:
            recs = query_run_deployments(butler, run, dataset_type)
            print(f"  {run}: {len(recs)} templates")
            deployments.extend(recs)

        for band, by_run in sorted(group_by_band_and_run(deployments).items()):
            releases = []
            for run, recs in by_run.items():
                date, date_source = release_date(run, (r["ingest_date"] for r in recs if r["ingest_date"]))
                polygons = [patch_polygon(get_skymap(r["skymap"]), r["tract"], r["patch"]) for r in recs]
                releases.append({
                    "run": run,
                    "date": date,
                    "date_source": date_source,
                    "n_patches": len(recs),
                    "pixels": covered_subpixels(polygons, args.nside),
                })
            rows = area_history(source, band, releases, pixel_area)
            all_rows.extend(rows)
            print(f"  {band}: {len(rows)} releases, {rows[-1]['area_sqdeg']:.1f} deg² as of {rows[-1]['date']}")

    write_csv(all_rows, args.output)
    print(f"Wrote {len(all_rows)} rows to {args.output}")


if __name__ == "__main__":
    main()
